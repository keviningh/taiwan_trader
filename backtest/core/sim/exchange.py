"""
交易所：接單規則、盤別、撮合。上實盤時整個由真的交易所取代。

只改自己簿上的單，對外只發回報（決策 #31）—— 客戶端那份委託由 `OrderManager` 照回報更新。
不碰帳戶：成交回報由引擎套用到 `Account`。

跟券商一樣是 `submit` + `step`：請求送進來時就定好送達時間（`latency` 是從券商到這裡要多久），
`step` 自己決定這一根的順序 —— 收到期的請求、收盤的單失效、撮合。
"""

from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import NamedTuple

from core.execution.messages import Report, ReportType, Request, RequestType
from core.instrument import Instrument, Section
from core.sim.book import SimBook
from model.market import Bar, Tick, tick_as_bar
from model.order import LimitOrder, MarketOrder, Order


class _Triggered(NamedTuple):
    """這一根被觸發、還沒決定先後的一張單。"""

    id: int
    order: Order
    price: float
    arrival_price: float | None  # 子單：券商觸發時看到的價格（`Resting.arrival_price`）


def _first_touch(
    t: _Triggered, ticks: list[Tick], factor: float, open_: float
) -> int | None:
    """第幾筆 tick 第一次碰到這張單的價位；都沒碰到回 None。tick 是 RAW，委託價除回去比。"""
    order = t.order
    if t.arrival_price is not None:  # 這一根送到的子單（市價或限價）：成交在到達價
        if t.arrival_price == open_:  # 子單在開盤送出（跳空越過觸發價）就是第一筆。
            return 0

        # 子單在 bar 中間送出：從開盤走到到達價，往上還是往下由兩者的位置決定
        touch_price, rising = t.arrival_price, t.arrival_price > open_
    elif isinstance(order, LimitOrder):
        # 限價賣：價格往上碰到；限價買：往下碰到
        touch_price, rising = order.price, not order.is_buy
    else:  # 市價一送到就成交
        return 0
    touch_price /= factor
    eps = 1e-6  # 對齊網格後除回 RAW 的浮點殘差
    for i, tick in enumerate(ticks):
        if (
            (tick.price >= touch_price - eps)
            if rising
            else (tick.price <= touch_price + eps)
        ):
            return i
    return None


class SimExchange:
    def __init__(
        self,
        instrument: Instrument,
        *,
        slippage_ticks: int = 0,
        section_bound: bool = True,
        max_order_qty: int | None = None,
        ticks_in: Callable[[Bar], list[Tick] | None] | None = None,
        latency: timedelta = timedelta(0),
    ) -> None:
        if max_order_qty is not None and max_order_qty <= 0:
            raise ValueError(f"max_order_qty 必須為正：{max_order_qty}")
        if latency < timedelta(0):
            raise ValueError(f"latency 不能是負的：{latency}")

        self._instrument = instrument
        # 只有回頭復權的 HOT 需要換算座標系；個股、特定月份、RAW 的價格本來就是真實價。
        self._adjusted = instrument.is_adjusted
        self.slippage_ticks = slippage_ticks  # 整數跳，見決策 #17
        # 委託只在送達時所在的那一盤有效，盤外送達拒單（決策 #29）
        self.section_bound = section_bound
        self.max_order_qty = max_order_qty
        self._ticks_in = ticks_in  # 一根 bar 涵蓋的 tick（RAW 價） 只在同一根觸發多張時用來判斷誰先。
        self._book = SimBook(check=self.check)  # 掛著的單
        # 請求從券商送到這裡要多久（通常同機房，近 0）
        self.latency = latency
        # (送達時間, 請求, 到達價)。延遲固定，所以送達順序就是送出順序；一般單的到達價是 None
        self._inbox: deque[tuple[datetime, Request, float | None]] = deque()

    # ---------------------------------------------------------------- 一根 bar

    def submit(self, requests: list[Request]) -> None:
        """券商送出請求。送達時間在這裡就定下來：`Request.dt` 是券商送出的時間。"""
        for r in requests:
            self._inbox.append((r.dt + self.latency, r, None))

    def submit_released(self, request: Request, *, arrival_price: float) -> None:
        """
        券商觸發條件單、送出的子單。跟一般單走同一個收件匣（延遲與先後一致）、照一般新單
        審查 —— 收盤那一刻才送到就是盤外，跟實盤一樣；只多帶券商觸發時看到的價格。
        """
        self._inbox.append((request.dt + self.latency, request, arrival_price))

    def step(self, item: Bar | Tick) -> list[Report]:
        """
        這一根（或這一筆 tick）交易所該做的事：收到期的請求、收盤的單失效、撮合。
        收請求排在撮合之前 —— 先到的單這一根就撮得到。
        """
        reports = self.deliver(item.dt)
        reports += self.expire(item.dt)
        reports += self.match(item)
        return reports

    def deliver(self, now: datetime) -> list[Report]:
        """送達時間已到的請求依序處理，回傳答覆。"""
        reports = []
        while self._inbox and self._inbox[0][0] <= now:
            arrival, r, arrival_price = self._inbox.popleft()
            reports += self.receive(r, arrival, arrival_price)
        return reports

    # ---------------------------------------------------------------- 接單

    def receive(
        self, request: Request, arrival: datetime, arrival_price: float | None = None
    ) -> list[Report]:
        """處理一個送達的請求。`arrival` 是送達時刻；子單多帶 `arrival_price`。"""
        if request.order is not None and request.order.is_conditional:
            # 期交所不收條件單，那是券商的服務 —— 轉過來就是券商的 bug
            raise TypeError(f"交易所不收條件單：{request.order}")
        if request.kind is RequestType.NEW:
            return [self._receive_new(request, arrival, arrival_price)]
        return self._book.amend(request, arrival)

    def _receive_new(
        self, request: Request, arrival: datetime, arrival_price: float | None
    ) -> Report:
        order_id = request.order_id
        section = self.section_for(arrival)
        if reason := self.validate(request.order, section):
            return Report(ReportType.REJECTED, order_id, arrival, reason=reason)

        return self._book.new(
            order_id,
            request.order,
            arrival,
            section=section,
            arrival_price=arrival_price,
        )

    def validate(self, order: Order, section: Section | None) -> str:
        """
        新單的審查，回傳拒單理由（空字串表示通過）。`section` 是它送達時所在的那一節
        （`section_for`）：盤別規則開著卻不屬於任何一節就是盤外 —— 預約單是券商的服務。
        """
        if self.section_bound and section is None:
            return "非交易時段"
        return self.check(order)

    def section_for(self, arrival: datetime) -> Section | None:
        """
        這一刻送達的單屬於哪一節；那一節不收請求（收盤那一刻）就是盤外，回 None。不受盤別限制時是 None
        （一直有效）。
        """
        if not self.section_bound:
            return None
        section = self._instrument.section_at(arrival)
        return section if section is not None and section.accepts(arrival) else None

    def is_open(self, dt: datetime) -> bool:
        """`dt` 收不收請求（`Section.accepts`：開盤含、收盤那一刻不收）。跟盤別規則開不開無關。"""
        section = self._instrument.section_at(dt)
        return section is not None and section.accepts(dt)

    def check(self, order: Order) -> str:
        """口數規則（改單也用）。回傳拒單理由，空字串表示通過。"""
        cap = self.max_order_qty
        if cap is not None and order.qty > cap:
            return f"單筆 {order.qty} 口超過上限 {cap}"
        return ""

    def expire(self, now: datetime) -> list[Report]:
        """所屬那一節過了，還掛著的單失效（`SimBook.expire`）。"""
        return self._book.expire(now)

    # ---------------------------------------------------------------- 撮合

    def match(self, item: Bar | Tick) -> list[Report]:
        """用這一根（或這一筆 tick）撮簿上的單，成交的移出簿並回報。"""
        # tick 當成 OHLC 都是成交價的退化 bar —— 撮合規則剛好都對
        bar = item if isinstance(item, Bar) else tick_as_bar(item)
        # 用**這一根**（撮合的那根）的交易日查係數，不是下單那根——13:45 下的單
        # 會在 15:00 撮，而換月點正好落在 15:00，兩根的係數可能不同。
        factor = (
            self._instrument.factor_for(bar.trading_date) if self._adjusted else 1.0
        )
        triggered = []
        for r in self._book:  # 委託價在客戶端就對齊網格了（`Order.aligned`）
            # 子單在這一根裡面送到，才以觸發時的價格為準。之後才到的（有延遲、或 tick 的下一筆）
            # 照一般單撮 —— tick 沒有長度，沒有「裡面」
            inside = bar.dt <= r.accepted_dt < bar.end_dt
            arrival = r.arrival_price if inside else None
            price = self._try_fill(r.order, bar, factor, arrival)
            if price is not None:
                triggered.append(_Triggered(r.id, r.order, price, arrival))

        reports = []
        for t in self._prioritize(
            triggered, bar, factor, intrabar=isinstance(item, Bar)
        ):
            self._book.remove(t.id)
            # 成交價留在 HOT 座標系（損益要跨換月連續），但費用按真實合約金額課。
            reports.append(
                Report(
                    ReportType.FILLED,
                    t.id,
                    bar.dt,  # bar 內的成交時刻無從得知，用起點
                    order=t.order,
                    price=t.price,
                    notional_price=t.price / factor,
                )
            )
        return reports

    def _prioritize(
        self, triggered: list[_Triggered], bar: Bar, factor: float, *, intrabar: bool
    ) -> list[_Triggered]:
        """
        同一根觸發多張時誰先成交。有這根的 tick 就照真實走勢：誰的觸發價先被碰到誰先；
        同一筆同時碰到、或沒有 tick 時，取最悲觀的：成交價到收盤虧最多的先（決策 #26）。
        tick 只決定順序，成交價仍照 bar 規則。
        """

        def pessimistic(t: _Triggered) -> tuple[float, int]:
            # 同分依單號：子單觸發後才上簿，簿的順序不是接單順序
            return t.order.side * (bar.close - t.price), t.id

        # 只有 bar 才有「bar 內的走勢」可查；tick 只有一個價格，同時觸發就是同一刻
        lookup = intrabar and self._ticks_in and len(triggered) > 1
        ticks = self._ticks_in(bar) if lookup else None
        if not ticks:  # 沒有函式、沒有那天的封存、這根沒有成交、或本來就是 tick
            return sorted(triggered, key=pessimistic)

        first = {t.id: _first_touch(t, ticks, factor, bar.open) for t in triggered}
        if None in first.values():  # bar 說觸發了、tick 卻沒碰到：兩者不同源，不信 tick
            return sorted(triggered, key=pessimistic)
        return sorted(triggered, key=lambda t: (first[t.id], pessimistic(t)))

    def _try_fill(
        self,
        order: Order,
        bar: Bar,
        factor: float = 1.0,
        arrival_price: float | None = None,
    ) -> float | None:
        """
        這根 bar 能不能成交？回傳成交價；不成交回傳 None。

        滑價是成交價的**最後調整**，不影響成不成交（決策 #18）。
        代價是成交價可能跑出 `[low, high]`：bar 記的是**成交**，而買賣價差在它的外圍，
        所以吃到範圍外的價格在現實中是會發生的。見決策 #17 對那條不變式的重述。

        LIMIT **不套滑價**：限價成交就是拿到自己的價或更好，不會滑。它的悲觀在
        「成交率」而不是「成交價」，那是 [1.4] 要處理的。

        滑價在 RAW 空間沿著網格走：HOT 上一跳是 tick × factor。
        不乘的話成交價會落在網格外，把 [1.8] 做的事抵消掉。
        """
        if isinstance(order, MarketOrder):
            # 一般單在 bar 開頭送到；bar 中間觸發送出的子單，用券商看到的價格當基準
            fill = bar.open if arrival_price is None else arrival_price
        else:  # 限價。
            # 子單在盤中才送到：這根的高低點可能在它出現之前，不能拿來判斷。確定在它之後的只有
            # 送到那一刻（到達價）與收盤。兩者都說不出有沒有碰到限價，就掛著，下一根起照一般限價
            if arrival_price is not None and arrival_price != bar.open:
                if order.is_buy:
                    if arrival_price <= order.price:  # 送到時就能成交
                        return arrival_price
                    elif bar.close <= order.price:  # 從到達價一路到收盤，一定經過限價
                        return order.price
                else:
                    if arrival_price >= order.price:
                        return arrival_price
                    elif bar.close >= order.price:
                        return order.price
                return None

            # 從開盤就在（一般限價，或開盤就觸發的子單）：整根都在它之後，照一般限價規則
            if order.is_buy and bar.low <= order.price:
                return min(order.price, bar.open)
            elif not order.is_buy and order.price <= bar.high:
                return max(order.price, bar.open)
            return None

        if not self.slippage_ticks:
            return fill
        # 只加「沿著網格走幾跳」的距離，不動成交價本身：在 RAW 空間從最近的網格點走（分級跳動可能跨過
        # 級距），距離再換回 HOT。固定跳動時就是 跳數 × tick × factor
        n = self.slippage_ticks if order.is_buy else -self.slippage_ticks
        table, start = self._instrument.ticks, fill / factor
        return fill + (table.step(start, n) - table.step(start, 0)) * factor
