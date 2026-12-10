"""
DualThrust 的多週期變體——**軌用日線算，觸發用 m1**。兩支：

    DualThrustDay       空手：這根收盤時偵測到突破，下一根開盤用市價進場
    DualThrustDayOCA    空手：上下軌各掛一腳觸價（OCA），價格碰到哪一軌就在那一刻進場、另一腳作廢

`DualThrustDayOCA` 繼承 `DualThrustDay` 的軌和訂閱，`decide` 各寫一份。持倉時兩支一樣：反向觸價停損（口數 = 部位，
出場後回到空手）。兩支並排跑，差異只能來自進場方式 —— 觸價在 bar 中間碰到軌就成交（成交在軌，或跳空的
開盤），偵測要等這根收完、下一根開盤才成交。OCA 的腳上軌（買）排第一，跟偵測的順序一樣：同一根兩軌都碰到時兩支
選同一邊。

跟基準版（dual_thrust.py）的差別**只有一個軸**：軌的資料來源。`DualThrustDay` 的執行方式刻意相同
（偵測到突破 → 市價單 → 下一根開盤成交），所以量出來的差異純粹來自「軌的週期」。
要同時換執行方式請再開一支——一次只動一個軸，否則分不出差異來自哪裡。

**為什麼不共用基準版的軌**（`DualThrust._dual_thrust_bounds`）：那是為「軌與觸發同一個週期」寫的，
兩個細節在這裡都不成立——

  - **它用 `history[-days:-1]` 排除最後一根。** m1 版必須排除，否則軌會參照到自己
    正在測的那根 bar 的高低（自我參照，訊號退化）。日線版的觸發來自 m1，不在日線
    視窗裡，**沒有自我參照問題**，排除最後一天只是白丟一天的資料。
  - **它用 `history[-1].open` 當 anchor。** m1 版那是「當前這根的開盤」；日線版
    `bars("d")[-1]` 是**已收完的昨天**，它的開盤是整整一個交易日之前。實測離「今天
    真正的起點（15:00 夜盤開盤）」中位數 485 點、最大 3,502 點；改用**昨日收盤**是
    76 點 / 270 點。TX 的夜盤緊接在日盤 13:45 收盤之後，所以昨收才是今天的起點。

⚠️ **`days` 是交易日數，量級跟基準版的 `days` 不同。** 基準版 30 是 30 根一分鐘 bar；
   這裡 30 是 30 個交易日，而 30 個交易日的幅度實測 4,108 點，`k1=0.5` 讓軌落在
   2,054 點外——單日 high-open 中位數只有 411 點，**永遠觸發不了**。用 2~5 這種量級。
"""

from core.market.data import Subscription
from model.market import Bar, Period
from model.order import Cross, MarketOrder, OCAOrder, Order, OrderSide, TouchOrder


class DualThrustDay:
    def __init__(self, days: int, k1: float, k2: float) -> None:
        self._k1 = k1
        self._k2 = k2

        # m1 是 main——它決定何時做決策，而觸發**只讀最新那根**，所以訂 1 根就夠。
        # 日線只是算軌的材料，不驅動呼叫。
        self.subscriptions = [
            Subscription(Period.parse("m1"), 1, main=True),
            Subscription(Period.parse("d"), days),
        ]

    def decide(self, market, account) -> list[Order]:
        # 軌從已收完的日線算，所以它在當天盤中是固定的，而且不含今天的未來資訊。
        upper_bound, lower_bound = self._day_bounds(market.bars("d"))
        position = account.position

        if position > 0:
            return [
                TouchOrder(
                    trigger=lower_bound,
                    cross=Cross.DOWN,
                    order=MarketOrder(side=OrderSide.SELL, qty=abs(position)),
                )
            ]
        if position < 0:
            return [
                TouchOrder(
                    trigger=upper_bound,
                    cross=Cross.UP,
                    order=MarketOrder(side=OrderSide.BUY, qty=abs(position)),
                )
            ]

        bar = market.bars("m1")[-1]
        if bar.high >= upper_bound:
            return [MarketOrder(side=OrderSide.BUY, qty=1)]
        if bar.low <= lower_bound:
            return [MarketOrder(side=OrderSide.SELL, qty=1)]
        return []

    def _day_bounds(self, days: list[Bar]) -> tuple[float, float]:
        """
        從**已收完**的日線算出上下軌，回傳 (upper_bound, lower_bound)。

        anchor 用最後一根的**收盤**（= 昨天 13:45），不是開盤——理由見模組 docstring。
        視窗含最後一根，不像 m1 版要排除。
        """
        hh = max(b.high for b in days)
        hc = max(b.close for b in days)
        ll = min(b.low for b in days)
        lc = min(b.close for b in days)

        anchor = days[-1].close
        range_ = max(hh - lc, hc - ll)
        return anchor + self._k1 * range_, anchor - self._k2 * range_


class DualThrustDayOCA(DualThrustDay):
    """只換空手時的進場：上下軌各掛一腳觸價（OCA），碰到哪一軌就在那一刻進場、另一腳作廢。"""

    def decide(self, market, account) -> list[Order]:
        # 軌從已收完的日線算，所以它在當天盤中是固定的，而且不含今天的未來資訊。
        upper_bound, lower_bound = self._day_bounds(market.bars("d"))
        position = account.position

        if position > 0:
            return [
                TouchOrder(
                    trigger=lower_bound,
                    cross=Cross.DOWN,
                    order=MarketOrder(side=OrderSide.SELL, qty=abs(position)),
                )
            ]
        if position < 0:
            return [
                TouchOrder(
                    trigger=upper_bound,
                    cross=Cross.UP,
                    order=MarketOrder(side=OrderSide.BUY, qty=abs(position)),
                )
            ]

        return [
            OCAOrder(
                legs=(
                    TouchOrder(
                        trigger=upper_bound,
                        cross=Cross.UP,
                        order=MarketOrder(side=OrderSide.BUY, qty=1),
                    ),
                    TouchOrder(
                        trigger=lower_bound,
                        cross=Cross.DOWN,
                        order=MarketOrder(side=OrderSide.SELL, qty=1),
                    ),
                )
            )
        ]
