"""
R-Breaker：用**前一個交易日**的高、低、收算出六個價位，盤中照價格碰到哪一個進出場。日內策略。兩支：

    RBreaker          經典版：從中心點推，倍數固定，沒有參數
    RBreakerScaled    參數版：倍數換成係數 a、b、c

    突破買入 bbreak   空手時漲破就做多（順勢）
    觀察賣出 ssetup   當天最高價碰過這裡，之後跌破反轉賣出價就反手做空
    反轉賣出 senter
    反轉買入 benter
    觀察買入 bsetup   當天最低價碰過這裡，之後漲破反轉買入價就反手做多
    突破賣出 sbreak   空手時跌破就做空（順勢）

`RBreakerScaled` 繼承 `RBreaker`，只換價位的算法（`_bounds`）：進出場規則只有一份，兩支並排跑，差異只能來自價位。
收盤前平倉寫成設定（`flat_before_close`），由風控執行，`decide` 不管。

「一天」是交易日：台指期的夜盤屬於隔天的交易日。前一天的高低收來自日線（已收完的那根），當天到目前的高低從 m1
裡挑出同一個交易日的 bar 算。
"""

from typing import NamedTuple

from datetime import timedelta

from engine.client.orders import market_order
from engine.client.risk import FlatBeforeClose
from engine.messages.market import Bar
from engine.messages.order import Order, Side

# 一個交易日最多幾根 m1：台指期夜盤 15:00–05:00（840 根）加日盤 08:45–13:45（300 根）
_DAY_MINUTES = 1140


class Bounds(NamedTuple):
    """六個價位，由高到低。"""

    bbreak: float  # 突破買入
    ssetup: float  # 觀察賣出
    senter: float  # 反轉賣出
    benter: float  # 反轉買入
    bsetup: float  # 觀察買入
    sbreak: float  # 突破賣出


class RBreaker:
    def __init__(self, qty: int) -> None:
        self._qty = qty  # 一次的口數
        # m1 是 main，要訂夠一整個交易日：反手要看當天到目前的最高、最低。日線只要已收完的前一天
        self.subscriptions = [("m1", _DAY_MINUTES), ("d", 1)]
        self.main = "m1"
        # 日內：每一節收盤前 15 分鐘只准減倉、5 分鐘平倉
        self.flat_before_close = FlatBeforeClose(
            None, timedelta(minutes=15), timedelta(minutes=5)
        )

    def decide(self, market, account) -> list[Order]:
        # 當天的日線還沒收完、看不到，所以最後一根就是前一個交易日：價位一整天固定
        levels = self._bounds(market.bars("d")[-1])
        m1 = market.bars("m1")
        price = m1[-1].close
        position = account.position

        if position == 0:
            if price >= levels.bbreak:
                return [market_order(Side.BUY, self._qty)]
            if price <= levels.sbreak:
                return [market_order(Side.SELL, self._qty)]
            return []

        # 反手：當天先碰過觀察價，之後回到反轉價。口數是平掉現有的、再開反向的 qty
        today = [b for b in m1 if b.trading_date == m1[-1].trading_date]
        if position > 0:
            if max(b.high for b in today) >= levels.ssetup and price <= levels.senter:
                return [market_order(Side.SELL, position + self._qty)]
        else:
            if min(b.low for b in today) <= levels.bsetup and price >= levels.benter:
                return [market_order(Side.BUY, -position + self._qty)]
        return []

    def _bounds(self, day: Bar) -> Bounds:
        """
        經典版：以中心點 P 往上下推, 倍數固定。P 含收盤價，所以六個價位都跟著收盤價移動。
        P = (H+L+C)/3 是中心點 (H/L/C 是前一天的高、低、收)
        M = (H+L)/2 是高低中點
        R = H - L 是前一天的振幅。

            bbreak  H + 2(P - L)   = ssetup + (P - L)
            ssetup  P + R
            senter  2P - L         = P + (P - L)
            benter  2P - H         = P - (H - P)
            bsetup  P - R
            sbreak  L - 2(H - P)   = bsetup - (H - P)
        """
        high, low, close = day.high, day.low, day.close
        pivot = (high + low + close) / 3
        return Bounds(
            bbreak=high + 2 * (pivot - low),
            ssetup=pivot + (high - low),
            senter=2 * pivot - low,
            benter=2 * pivot - high,
            bsetup=pivot - (high - low),
            sbreak=low - 2 * (high - pivot),
        )


class RBreakerScaled(RBreaker):
    """
    參數版：從前一天的高低推，倍數換成係數。
        a  觀察價離前一天高低點多遠（收盤離低點、高點的幾倍）
        b  反轉價離高低中點多遠
        c  突破價比觀察價再往外推多少（觀察賣出與觀察買入距離的幾倍）

    出處：R-Breaker 是 Richard Saidenberg 的商業系統，原版公式沒有公開，這是中文量化社群流傳的參數版，常見係數
    a = 0.35、b = 0.07、c = 0.25。對照過的：
      - 公式：freqtrade 移植版，結構相同（它的 enter_coef1 = 1 + b、enter_coef2 = b）
        https://raw.githubusercontent.com/ccpbenz/strategy/c853a2d1544aade1d700f28f42f61c6ba73718a1/RBreaker.py
      - 交易規則（價位由大到小、先碰觀察價才反手、收盤前平倉）：國泰君安〈R-Breaker 模型後續測試及優化〉2012-06-26，
        沒有列公式  https://github.com/hansihuang2016/uupp/files/1845853/_20120626_.R-Breaker.pdf
      - WT 的 StraRBreaker 不一樣：突破價落在兩個觀察價之間
    """

    def __init__(self, a: float, b: float, c: float, qty: int) -> None:
        super().__init__(qty=qty)
        self._a = a
        self._b = b
        self._c = c

    def _bounds(self, day: Bar) -> Bounds:
        """
        參數版：反轉價以高低中點 M 為中心，不含收盤價；收盤價只透過 a 影響觀察價。
        中心跟經典版不同, 怎麼調係數都變不回經典版。
        M = (H+L)/2 是高低中點
        R = H - L 是前一天的振幅。
        S = ssetup - bsetup。

            bbreak  ssetup + c·S
            ssetup  H + a(C - L)
            senter  M + b·R/2      = (1 + b)/2·(H + L) - b·L
            benter  M - b·R/2      = (1 + b)/2·(H + L) - b·H
            bsetup  L - a(H - C)
            sbreak  bsetup - c·S
        """
        high, low, close = day.high, day.low, day.close
        ssetup = high + self._a * (close - low)
        bsetup = low - self._a * (high - close)
        middle = (high + low) / 2
        half_range = (high - low) / 2
        spread = ssetup - bsetup
        return Bounds(
            bbreak=ssetup + self._c * spread,
            ssetup=ssetup,
            senter=middle + self._b * half_range,
            benter=middle - self._b * half_range,
            bsetup=bsetup,
            sbreak=bsetup - self._c * spread,
        )
