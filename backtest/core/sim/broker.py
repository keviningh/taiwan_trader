"""
券商：請求往返。上實盤時換成真實券商 API 的 adapter。

引擎只跟券商說話，交易所是它裡面的零件 —— 實盤時交易所藏在券商後面，客戶端看不到。
一般單轉送交易所；條件單（`Order.is_conditional`）由券商自己的簿扣著，條件成立才把子單
交給交易所（`Order.release`）。撤單、改單看單在誰手上就由誰處理（決策 #31、#38）。
"""

from collections import deque
from datetime import datetime, timedelta

from core.execution.messages import Report, ReportType, Request, RequestType
from core.instrument import Section
from core.sim.book import SimBook
from core.sim.exchange import SimExchange
from model.market import Bar, Tick, tick_as_bar
from model.order import Order

# 子單不在交易所上了
_CHILD_DONE = frozenset({ReportType.FILLED, ReportType.CANCELED, ReportType.EXPIRED})


class SimBroker:
    def __init__(
        self, exchange: SimExchange, *, latency: timedelta = timedelta(0)
    ) -> None:
        if latency < timedelta(0):
            raise ValueError(f"latency 不能是負的：{latency}")
        self.exchange = exchange
        # 請求從客戶端送到這裡要多久。用時間而不是根數表達，換 base 週期語意才不變
        # （決策 #28）。到交易所那一段是交易所自己的 `latency`；回報目前是即時的（TODO [L.4]）。
        self.latency = latency
        # (送達時間, 請求)。延遲固定，所以送達順序就是送出順序
        self._in_flight: deque[tuple[datetime, Request]] = deque()
        self._book = SimBook(check=self.check)  # 扣著的條件單
        # 已觸發的條件單 -> 它在交易所的子單號。子單目前沿用單號，對照表讓兩者可以不同
        self._children: dict[int, int] = {}

    def submit(self, requests: list[Request]) -> None:
        """送出請求。送達時間在這裡就定下來 —— `Request.dt` 是客戶端的，不改它。"""
        for r in requests:
            self._in_flight.append((r.dt + self.latency, r))

    def step(self, item: Bar | Tick) -> list[Report]:
        """
        這一根（或這一筆 tick）開頭該發生的事：收到期的請求、扣著的單失效、觸發的送出子單，
        交易所跑它自己的一步（收請求、失效、撮合）。送達排在撮合之前 —— 上一根送出的請求先
        處理，新單這一根才撮得到。
        """
        reports = self._deliver(item.dt)
        reports += self._book.expire(item.dt)
        bar = item if isinstance(item, Bar) else tick_as_bar(item)
        if bar.dt < bar.end_dt:
            # 有長度（bar）：觸發在這一根裡面，子單這一根就撮得到
            self._release(bar)
            reports += self._relay(self.exchange.step(item))
        else:
            # 沒有長度（tick）：觸發的那一筆已經成交完了，子單下一筆才撮
            reports += self._relay(self.exchange.step(item))
            self._release(bar)
        return reports

    def _release(self, bar: Bar) -> None:
        """
        扣著的單問一遍這一根要送什麼（`Order.release`），送出的子單沿用單號，帶著觸發時
        看到的價格交給交易所。tick 由呼叫端轉成退化的 bar。
        """
        for r in list(self._book):
            if (released := r.order.release(bar)) is None:
                continue

            self._book.remove(r.id)
            child_id = r.id  # 子單沿用單號
            self._children[r.id] = child_id
            self.exchange.submit_released(
                Request(RequestType.NEW, child_id, released.order, bar.dt),
                arrival_price=released.price,
            )

    def _relay(self, reports: list[Report]) -> list[Report]:
        """
        交易所的回報帶回客戶端。子單是券商的事：接單不轉（客戶端那張早就由券商接了），被拒
        就是條件單失效。子單不在了（成交、撤單、失效），條件單也跟著結束。
        """
        parent_of = {child: parent for parent, child in self._children.items()}
        out = []
        for r in reports:
            if (parent := parent_of.get(r.order_id)) is not None:
                if r.kind is ReportType.ACCEPTED:
                    continue

                r = r._replace(order_id=parent)
                if r.kind is ReportType.REJECTED:
                    r = r._replace(kind=ReportType.EXPIRED)
                if r.kind in _CHILD_DONE:
                    del self._children[parent]
            out.append(r)
        return out

    def _deliver(self, now: datetime) -> list[Report]:
        """送達時間已到的請求依序處理，回傳券商自己的答覆（轉給交易所的由交易所回）。"""
        reports = []
        while self._in_flight and self._in_flight[0][0] <= now:
            arrival, r = self._in_flight.popleft()
            reports += self.receive(r, arrival)
        return reports

    # ---------------------------------------------------------------- 接單

    def receive(self, request: Request, arrival: datetime) -> list[Report]:
        """處理一個送達的請求：新單看是不是條件單，撤改看單在誰手上。"""
        if request.kind is RequestType.NEW:
            return self._receive_new(request, arrival)
        return self._amend(request, arrival)

    def _receive_new(self, request: Request, arrival: datetime) -> list[Report]:
        """新單：條件單由券商審查、扣著；一般單轉送交易所。"""
        if not request.order.is_conditional:
            return self._forward(request, arrival)

        section = self.exchange.section_for(arrival)
        if reason := self.validate(request.order, arrival, section):
            return [
                Report(ReportType.REJECTED, request.order_id, arrival, reason=reason)
            ]
        return [
            self._book.new(request.order_id, request.order, arrival, section=section)
        ]

    def _amend(self, request: Request, arrival: datetime) -> list[Report]:
        """撤單、改單：還扣著的券商自己處理；條件單觸發後只能撤；其他轉送交易所。"""
        if request.order_id in self._book:
            return self._book.amend(request, arrival)

        if request.kind is RequestType.REPLACE and request.order.is_conditional:
            # 條件單已經不在券商手上：觸發後只能撤（撤的是子單），不能改；交易所也不收條件單
            reason = (
                "條件單已觸發" if request.order_id in self._children else "單已不在簿上"
            )
            kind = ReportType.REPLACE_REJECTED
            return [Report(kind, request.order_id, arrival, reason=reason)]
        return self._forward(request, arrival)

    def _forward(self, request: Request, arrival: datetime) -> list[Report]:
        """
        轉送交易所，回報由交易所回。這一段是券商收到時送出，`dt` 換成送達時間；已觸發的
        條件單，撤單對著它的子單。
        """
        order_id = self._children.get(request.order_id, request.order_id)
        self.exchange.submit([request._replace(order_id=order_id, dt=arrival)])
        return []

    def validate(self, order: Order, arrival: datetime, section: Section | None) -> str:
        """
        券商收不收這張條件單，回傳拒單理由（空字串表示通過）。目前就是交易所的規則 —— 它可能
        送出的每一張（`Order.may_send`）都要過。

        預約單相反：盤中不收；盤外不看盤別，只看口數 —— 下一節開盤才送，送出時才屬於那一節。
        """
        if order.is_reserved:
            return (
                "預約單只在盤外收"
                if self.exchange.is_open(arrival)
                else self.check(order)
            )

        for o in order.may_send:
            if reason := self.exchange.validate(o, section):
                return reason
        return ""

    def check(self, order: Order) -> str:
        """條件單的口數規則（改單也用），回傳拒單理由。可能送出的每一張都要過交易所的規則。"""
        for o in order.may_send:
            if reason := self.exchange.check(o):
                return reason
        return ""
