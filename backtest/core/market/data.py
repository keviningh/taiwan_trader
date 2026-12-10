"""
策略看到的**市場資料視圖** —— 多個週期，每個只到「現在已收完」為止。

跟 `MarketHistory` 是**視圖 vs 來源**（決策 #23）：

    MarketHistory   離線資料來源。全部歷史、可隨機存取。實盤整個換掉
    MarketData      策略看到的視圖。只到現在、有界。**實盤一個字都不用改**

分類照資料的性質切，而這個分類本身就是文件：market data（價格、量、五檔、交易所
公布的統計）在這裡；reference data（商品規格、合約、日曆）在 `Instrument`；
transaction data（委託、成交、部位）在 `Account`。下單動作不在任何 port 裡 ——
它是 `decide` 的回傳值，那讓策略沒有副作用。

**引擎持有並驅動它**（`push` 每根都要餵），策略只讀。同步餵的性質來自引擎的迴圈，
不是來自擁有權 —— 那也是無前視的來源：進行中那根沒有存取管道。

⚠️ **`main` 不一定等於 `base`。** 引擎主迴圈跑 base（例如 m1），但 main 可以是 m5 ——
意思是「每根 m1 都餵彙總器，只在 m5 收完時呼叫策略」。兩個概念要分開。

⚠️ **鍵是名字而不是週期**，為的是讓量別彙總接得進來 —— 成交量門檻不是週期
（決策 #22），所以 `bars(Period)` 那種簽名容納不了它。量別訂閱會是 `Subscription`
的姊妹型別（`name` / `threshold` / `count`），`bars(name)` 一個字都不用改。

代價是自由字串：`bars("m5")` 打錯要到第一次呼叫策略時才 `KeyError`。可接受 ——
那是**吵鬧的錯**（帶著有效名稱清單的例外），不是靜默的錯數字。
"""

from collections.abc import Callable
from datetime import date, datetime
from typing import NamedTuple

from core.instrument import Section
from core.market.aggregator import TimeAggregator, VolumeAggregator
from model.market import Bar, Period, Tick, VolumeSpec


class Subscription(NamedTuple):
    """
    策略要哪個週期、幾根、以及誰驅動。

    `name` 不給就用週期的標籤（`Subscription(M5, 12)` -> `"m5"`）。要同一個週期取兩種
    長度、或之後加量別訂閱時才需要明確命名。

    `count` **沒有預設值**：無界的視窗是我們量過的 787 MB 問題（決策 #24），
    而「無界」不該是忘記傳參數的後果。它同時就是暖身門檻。

    ⚠️ `count` 必須 >= 策略自己切的量。`dual_thrust` 宣告 30、用 `[-30:-1]` = 29 根；
    宣告 29 卻切 `[-30:-1]` 會拿到 28 根而**不報錯**。
    """

    spec: Period | VolumeSpec  # 取樣方式：時間週期，或量別門檻
    count: int
    main: bool = False
    name: str = ""  # 空的就用 period.label

    @property
    def key(self) -> str:
        return self.name or self.spec.label


class MarketData:
    """
        market = MarketData(history.period)
        market.add([Subscription(Period.parse("m1"), 30), Subscription(Period.parse("d"), 20)])
        market.seal()

        for item in history.stream():     # 引擎的迴圈
            if market.push(item) is not None and market.warm:
                orders = strategy.decide(market, account)

    **開始 `push` 之後不能再加訂閱。** 這不是風格而是正確性要求（決策 #23）：中途訂閱時引擎
    只有兩條路 —— 從歷史回填新彙總器（表示它手上有全部歷史，預先計算的前視風險就回來
    了），或從空的開始（策略跑到一半遇到暖身空洞）。

    單一訂閱的錯在 `add` 時就炸；看整組的兩個（一個都沒訂、沒有標 main）在 `seal` 時炸。
    引擎在 `set_strategy` 呼叫它，所以錯都在接線時就出現。
    """

    def __init__(
        self,
        base: Period,
        *,
        section_at: Callable[[datetime], Section | None],
        day_end: Callable[[date], datetime],
    ) -> None:
        self.base = base
        # 給時間彙總器：收盤那一刻併進前一分鐘、視窗截在收盤、日線收在哪（見 TimeAggregator）
        self._section_at = section_at
        self._day_end = day_end
        self._aggs: dict[str, TimeAggregator | VolumeAggregator] = {}
        self._specs: dict[str, Period | VolumeSpec] = {}
        self._main: str | None = None
        self._latest: Bar | Tick | None = None

    def add(self, subscriptions: list[Subscription]) -> None:
        """加一組訂閱。每個訂閱各自的錯在這裡就炸。"""
        for sub in subscriptions:
            self._add(sub)

    def seal(self) -> None:
        """訂閱加完了：檢查整組。開始 `push` 之後才不能再 `add`。"""
        if not self._aggs:
            raise ValueError("至少要訂閱一個週期")
        if self._main is None:
            raise ValueError(
                f"沒有標 main —— 在 {list(self._aggs)} 其中一個訂閱上標 main=True"
            )

    def _add(self, sub: Subscription) -> None:
        if self._latest is not None:
            raise ValueError(f"運行中無法添加新的訂閱 {sub.key!r}")
        if sub.key in self._aggs:
            raise ValueError(f"名稱重複：{sub.key!r}")
        if isinstance(sub.spec, Period) and sub.spec in self._specs.values():
            raise ValueError(f"同一個週期訂了兩次：{sub.spec.label}")

        # 量別只能從 tick 聚
        if isinstance(sub.spec, VolumeSpec) and self.base.kind != "tick":
            raise ValueError(f"量別訂閱 {sub.spec.label} 需要 base 是 tick")

        # 先建彙總器 —— 彙總方向與 count 的檢查由 `TimeAggregator`
        agg = (
            VolumeAggregator(sub.spec.threshold, sub.count)
            if isinstance(sub.spec, VolumeSpec)
            else TimeAggregator(
                self.base,
                sub.spec,
                sub.count,
                section_at=self._section_at,
                day_end=self._day_end,
            )
        )
        if sub.main and self._main is not None:
            raise ValueError(
                f"main 只能有一個，已經是 {self._main!r}，又收到 {sub.key!r}"
            )

        self._aggs[sub.key] = agg
        self._specs[sub.key] = sub.spec
        if sub.main:
            self._main = sub.key

    @property
    def main(self) -> str | None:
        """
        決定何時呼叫策略的那個訂閱的鍵。
        """
        return self._main

    def __repr__(self) -> str:
        subs = " ".join(f"{k}x{a.count}" for k, a in self._aggs.items())
        return f"MarketData(base={self.base.label} main={self._main} [{subs}])"

    # ---------------------------------------------------------------- 引擎那面

    def push(self, item: Bar | Tick) -> Bar | None:
        """
        餵一筆基礎週期的資料。引擎每根都要呼叫，不論策略這根會不會被叫到。
        回傳 main 這次收掉的那根，沒收就是 None —— 其他週期收根**不算**，否則 main = m5 的
        策略會被每根 m1 叫到。
        """
        self._latest = item
        closed = None
        for key, agg in self._aggs.items():
            if agg.push(item) and key == self._main:
                closed = agg.completed[-1]
        return closed

    @property
    def next_deadline(self) -> datetime | None:
        """最早到期的進行中 bar 的終點；全部都沒有進行中的是 None。"""
        return min(
            (a.deadline for a in self._aggs.values() if a.deadline is not None),
            default=None,
        )

    def advance(self, now: datetime) -> Bar | None:
        """
        時間走到 `now`、沒有新資料：讓到期的 bar 收掉。引擎在下一筆資料之前呼叫。
        回傳值同 `push`。
        """
        closed = None
        for key, agg in self._aggs.items():
            if agg.advance(now) and key == self._main:
                closed = agg.completed[-1]
        return closed

    @property
    def warm(self) -> bool:
        """
        每個訂閱都湊滿宣告的根數了沒。引擎要等**全部**暖好才第一次呼叫策略
        """
        return all(a.full for a in self._aggs.values())

    # ---------------------------------------------------------------- 策略那面

    @property
    def latest(self) -> Bar | Tick | None:
        """最近一筆 push 進來的基礎週期資料（還沒 push 過是 None）。"""
        return self._latest

    def bars(self, name: str) -> list[Bar]:
        """
        某個訂閱過的序列，已經收完的 bar —— 時間遞增、最多宣告的根數。
        `name` 就是 `Subscription.key`（沒明確命名時是週期標籤，例如 `"m5"`）。

        ⚠️ **回傳的是彙總器內部的 list，約定唯讀**（決策 #24）。就地修改會改到彙總器
        狀態，而且症狀離原因很遠。要改就先 `list(...)` 複製一份。
        """
        try:
            return self._aggs[name].completed
        except KeyError:
            raise KeyError(
                f"沒有訂閱 {name!r}，已訂閱的是 {list(self._aggs)} —— 訂閱不能中途追加"
            ) from None
