"""
市場資料的詞彙：`Bar` / `Tick`、風控看的價格 `PriceRange`，與取樣方式 `Period` / `VolumeSpec`。

策略與平台共用 —— 只有型別，沒有讀檔或彙總的邏輯（那在 `core/market/`）。
"""

import re
from datetime import date, datetime
from typing import NamedTuple


class Bar(NamedTuple):
    """
    一根 K 線。而且不可變——歷史 bar 不該被策略改到。
    """

    trading_date: date  # 所屬交易日（夜盤歸到隔一個開盤日）
    dt: datetime  # bar 的時間點（實際掛鐘時間，夜盤的 bar 會落在前一個日曆日）
    end_dt: datetime  # 收完、看得到它的時刻。由產生 bar 的地方填
    open: float
    high: float
    low: float
    close: float
    volume: float


class Tick(NamedTuple):
    """
    一筆成交。**價格是 RAW（未復權）**

    只留撮合用得到的欄位。原始 dsb 有 62 欄，其中十檔報價**全部是 0**（資料來源沒給），
    所以價差不可觀測 —— 滑價仍然只能是假設，見 Design 決策 #17。

    `trading_date` 一開始沒有，因為唯一的消費者是 `ticks_in(bar)` —— 呼叫端手上就有
    bar，帶著它是冗餘。走訪 tick 當基礎序列（彙總、實盤 feed）時手上沒有 bar，
    那個冗餘就消失了。
    """

    trading_date: date  # 夜盤歸到隔一個開盤日，跟 Bar 同一套規則
    dt: datetime
    price: float
    volume: float


# 顆粒度由細到粗。只有同一類之間才需要再比長度（分鐘級的整數倍）。
# 未來若加週線就是 {"week": 3}，不必動 can_aggregate_to。
_COARSENESS = {"tick": 0, "minute": 1, "day": 2}


class PriceRange(NamedTuple):
    """
    上一筆已經處理完的資料走過的價格：bar 是它的低、高、收，tick 三個都是成交價。還沒處理的那一筆不算 ——
    看了就是偷看未來。引擎組出來交給 OMS，OMS 轉給風控；看權益的規則（保證金）從這裡挑要用的價格。
    """

    low: float
    high: float
    last: float  # 最近一次的成交價：算「現在」的權益


class Period(NamedTuple):
    """
    一個 bar 序列的週期。分三類，由 `kind` 明講：

        tick       逐筆      顆粒度序列的最細一點，沒有長度可言
        m1 / m5 …  固定長度  -> BarBuilder.resample，按固定根數在每個交易日內切塊
        d          日曆      -> BarBuilder.collapse_to_daily，按交易日合併

    日線**不是「1440 分鐘」** —— 台指期一個交易日是 15:00-05:00 加 08:45-13:45，
    共 19 小時而且跨日曆日。把它當成固定長度會錯得很安靜。
    """

    label: str
    kind: str  # "tick" | "minute" | "day"
    minutes: int | None  # 只有 minute 有值 —— None 就是「沒有固定長度」

    @classmethod
    def parse(cls, text: str) -> "Period":
        if text == "tick":
            return cls(text, "tick", None)
        if text == "d":
            return cls(text, "day", None)
        if re.fullmatch(r"m\d+", text) and int(text[1:]) > 0:
            return cls(text, "minute", int(text[1:]))
        raise ValueError(f"看不懂的週期 {text!r}（支援 tick、mN 與 d）")

    def can_aggregate_to(self, target: "Period") -> bool:
        """
        能不能從這個週期彙總出 `target`。**彙總只能往粗走**。

            tick -> m1  ✓   tick 是最細的，往上都到得了
            m1 -> m5    ✓   5 是 1 的整數倍
            m5 -> m15   ✓   15 是 5 的整數倍
            m5 -> m7    ✗   切不出完整的塊
            m5 -> d     ✓   任何分鐘級都能按交易日合併
            d  -> m1    ✗   細的資料已經沒了，永遠不行
            m1 -> tick  ✗   **沒有東西彙總得出 tick**，成交明細不能從 bar 還原
        """
        if self == target:
            return True
        if target.kind == "tick":
            return False
        if self.kind != target.kind:
            return _COARSENESS[self.kind] < _COARSENESS[target.kind]
        return target.minutes % self.minutes == 0  # 同類走到這裡只可能是 minute


class VolumeSpec(NamedTuple):
    """
    量別取樣：每累積 `threshold` 口收一根。`Period` 的姊妹型別。

    兩者都有 `label`，所以「取樣方式」可以用 `Period | VolumeSpec` 一個欄位承載
    （見 `core.market.data.Subscription`）。但**不能合成一種** —— 成交量門檻沒有長度、
    不能排序、也不能比整數倍，`can_aggregate_to` 那套在它身上沒有意義。

    ⚠️ **只能從 tick 聚**，餵比 tick 粗的底料會靜默退化（決策 #22）。
    """

    threshold: float

    @property
    def label(self) -> str:
        return f"v{self.threshold:g}"


def tick_as_bar(tick: Tick) -> Bar:
    """
    一筆成交當成退化的 Bar（OHLC 都是成交價）—— 彙總與撮合都用它。

    **只吃 Tick**，餵 Bar 進來會在 `.price` 當場炸 —— 那是刻意的：量別彙總餵比 tick
    粗的底料會靜默退化（見 `VolumeAggregator`），寧可大聲失敗。
    """
    return Bar(
        trading_date=tick.trading_date,
        dt=tick.dt,
        end_dt=tick.dt,
        open=tick.price,
        high=tick.price,
        low=tick.price,
        close=tick.price,
        volume=tick.volume,
    )
