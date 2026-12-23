"""
模擬交易所：收資料源的交易狀態與成交、收券商的委託，發行情與回報。不知道是誰的單，只認帳戶與單號。

- 開盤、收盤照交易狀態：收到開盤到收盤之間才收新單；收盤時這個合約掛著的單全部失效（只有 ROD）。
- 撮合只用送到之後的成交：委託是匯流排的訊息，同一時刻排在資料前面，所以 T 送到的單撮得到 T 的下一筆。
- 同一筆成交先發成交回報、再發行情：策略看到這個價格時，帳戶已經反映成交。
- 收盤先發失效、再發交易狀態。
"""

from datetime import datetime

from common.products import ProductCatalog, TickTable
from engine.clock import Clock
from engine.exchange.book import Book, Resting
from engine.exchange.matching import fill_price
from engine.messages.market import Status, StatusKind, Trade
from engine.messages.order import ExchangeOrder, OrderType, TimeInForce
from engine.messages.report import (
    OrderAccepted,
    OrderCanceled,
    OrderCancelRejected,
    OrderExpired,
    OrderFilled,
    OrderRejected,
    OrderReplaced,
    OrderReplaceRejected,
    Report,
)
from engine.messages.request import CancelOrder, NewOrder, ReplaceOrder, Request
from engine.transport import EXCHANGE, Bus, report_topic, status_topic, trade_topic


class Exchange:
    def __init__(
        self,
        clock: Clock,
        bus: Bus,
        catalog: ProductCatalog,
        slippage_ticks: int,
        max_qty: int | None,
    ) -> None:
        """`slippage_ticks` 是市價單往不利方向滑幾跳；`max_qty` 是單筆口數上限，None 是不限。"""
        if slippage_ticks < 0:
            raise ValueError(f"滑價不能是負的：{slippage_ticks}")
        if max_qty is not None and max_qty <= 0:
            raise ValueError(f"單筆口數上限要為正：{max_qty}")
        self._clock = clock
        self._bus = bus
        self._catalog = catalog
        self._slippage_ticks = slippage_ticks
        self._max_qty = max_qty
        self._book = Book()
        self._open: dict[str, str] = {}  # 合約 -> 現在開著的那一節
        self._used: set[tuple[str, str]] = set()  # 用過的（帳戶, 單號）
        self._ticks: dict[str, TickTable] = {}
        bus.register(EXCHANGE, self._on_request)

    # ---- 資料源 ----

    def on_data(self, item: Status | Trade) -> None:
        if isinstance(item, Trade):
            self._match(item)
            self._bus.publish(trade_topic(item.symbol), item)
        elif isinstance(item, Status):
            if item.kind is StatusKind.OPEN:
                self._open[item.symbol] = item.section
            elif item.kind is StatusKind.CLOSE:
                self._open.pop(item.symbol, None)
                self._expire(item.symbol)
            self._bus.publish(status_topic(item.symbol), item)
        else:
            raise TypeError(f"交易所不認得這種資料：{item!r}")

    def _match(self, trade: Trade) -> None:
        ticks = self._ticks_of(trade.symbol)
        for r in self._book.on(trade.symbol):
            price = fill_price(r.order, trade.price, ticks, self._slippage_ticks)
            if price is None:
                continue
            self._book.remove(r.key)
            self._report(
                OrderFilled(
                    self._now(), r.order_id, r.account, r.symbol,
                    side=r.order.side, price=price, qty=r.order.qty, leaves_qty=0,
                )
            )  # fmt: skip

    def _expire(self, symbol: str) -> None:
        for r in self._book.on(symbol):
            self._book.remove(r.key)
            self._report(OrderExpired(self._now(), r.order_id, r.account, r.symbol))

    # ---- 委託 ----

    def _on_request(self, req: Request) -> None:
        if isinstance(req, NewOrder):
            self._new(req)
        elif isinstance(req, ReplaceOrder):
            self._replace(req)
        elif isinstance(req, CancelOrder):
            self._cancel(req)
        else:
            raise TypeError(f"交易所不認得這種委託：{req!r}")

    def _new(self, req: NewOrder) -> None:
        order = _exchange_order(req)
        key = (req.account, req.order_id)
        if key in self._used:
            reason = "單號重複"
        elif req.symbol not in self._open:
            reason = "非交易時段"
        else:
            reason = self._check(req.symbol, order)
        self._used.add(key)
        now, oid, acct, sym = self._now(), req.order_id, req.account, req.symbol
        if reason:
            self._report(OrderRejected(now, oid, acct, sym, reason=reason))
            return
        self._book.add(Resting(acct, oid, sym, order))
        self._report(OrderAccepted(now, oid, acct, sym))

    def _replace(self, req: ReplaceOrder) -> None:
        order = _exchange_order(req)
        key = (req.account, req.order_id)
        now, oid, acct, sym = self._now(), req.order_id, req.account, req.symbol
        resting = self._book.get(key)
        if resting is None:
            reason = "單已不在簿上"
        elif resting.symbol != req.symbol:
            reason = f"合約不符：簿上是 {resting.symbol}"
        else:
            reason = self._check(req.symbol, order)
        if reason:
            self._report(OrderReplaceRejected(now, oid, acct, sym, reason=reason))
            return
        self._book.replace(key, order)
        self._report(OrderReplaced(now, oid, acct, sym))

    def _cancel(self, req: CancelOrder) -> None:
        key = (req.account, req.order_id)
        now, oid, acct, sym = self._now(), req.order_id, req.account, req.symbol
        resting = self._book.get(key)
        if resting is None:
            reason = "單已不在簿上"
        elif resting.symbol != req.symbol:
            reason = f"合約不符：簿上是 {resting.symbol}"
        else:
            self._book.remove(key)
            self._report(OrderCanceled(now, oid, acct, sym))
            return
        self._report(OrderCancelRejected(now, oid, acct, sym, reason=reason))

    def _check(self, symbol: str, order: ExchangeOrder) -> str:
        """新單與改單共用的規則。回傳拒單理由，空字串是通過。"""
        if order.tif is not TimeInForce.ROD:
            return f"只收 ROD：{order.tif.name}"
        if self._max_qty is not None and order.qty > self._max_qty:
            return f"單筆 {order.qty} 口超過上限 {self._max_qty}"
        if order.type is OrderType.LIMIT:
            ticks = self._ticks_of(symbol)
            if ticks.snap(order.price, up=True) != ticks.snap(order.price, up=False):
                return f"限價 {order.price} 不在跳動網格上"
        return ""

    # ---- 其他 ----

    def _report(self, report: Report) -> None:
        self._bus.publish(report_topic(report.account), report)

    def _now(self) -> datetime:
        return self._clock.now()

    def _ticks_of(self, symbol: str) -> TickTable:
        ticks = self._ticks.get(symbol)
        if ticks is None:
            exchg, product, *_ = symbol.split(".")
            ticks = self._catalog.ticks_of(self._catalog.get(exchg, product))
            self._ticks[symbol] = ticks
        return ticks


def _exchange_order(req: NewOrder | ReplaceOrder) -> ExchangeOrder:
    """條件單是券商的服務，轉到交易所就是券商寫錯了。"""
    if not isinstance(req.order, ExchangeOrder):
        raise TypeError(f"交易所不收條件單：{req.order!r}")
    return req.order
