"""
模擬 Gateway：一個合約、一個帳戶。收委託、檢查、撮合、發回報，並記一份實際帳戶。回測和沙盤共用，差別只在行情和時鐘。

- 只認得單號、合約，不知道策略。只收市價、限價；條件單扣在策略端，送到這裡是程式寫錯。
- 行情先進這裡（`on_data`），再給策略端：策略端看到這個價格時，這一筆造成的成交已經發生。
- 只撮送到之後的成交：T 送到的單，撮得到 T 的下一筆。例外是 K 棒裡觸發的條件單，見 `_fill_inside_bar`。
- 開盤（含）到收盤（不含）才收單、才撮合。
- 到期那一刻收盤時，剩下的部位用最後成交價結算。
- 規則跟真的券商一樣嚴，回測放水的話，實盤就會被拒。
- 還沒做：部分成交（一律全部成交）、保證金不夠就拒單、開盤前收單（`PRE_OPEN`）。
"""

from dataclasses import replace
from datetime import date

from engine.account import Account
from engine.messages.account import (
    AccountQuery,
    AccountSnapshot,
    Position,
    PositionSettled,
)
from engine.messages.market import Status, StatusKind, Trade
from engine.messages.order.order import Order, OrderType, Side, TimeInForce
from engine.messages.order.report import (
    OrderAccepted,
    OrderCanceled,
    OrderCancelRejected,
    OrderExpired,
    OrderFilled,
    OrderRejected,
    OrderReplaced,
    OrderReplaceRejected,
    OrderReport,
)
from engine.messages.order.request import (
    CancelOrder,
    NewOrder,
    OrderRequest,
    ReplaceOrder,
)
from engine.reference.instrument import Instrument
from engine.runtime.clock import Clock
from engine.runtime.transport import ACCOUNT, GATEWAY, REPORT, Bus


class SimGateway:
    def __init__(
        self,
        clock: Clock,
        bus: Bus,
        instrument: Instrument,
        account: Account,
        slippage_ticks: int,
        trades_from_bars: bool,
    ) -> None:
        """
        `slippage_ticks`：市價單往不利的方向滑幾跳。`trades_from_bars`：成交是 K 棒拆出來的，不是真的逐筆。
        """
        if slippage_ticks < 0:
            raise ValueError(f"slippage_ticks cannot be negative: {slippage_ticks}")
        self._clock = clock
        self._bus = bus
        self._symbol = instrument.symbol
        self._spec = instrument.spec
        self._expires_at = instrument.expires_at  # 不會到期的是 None
        self._account = account
        self._slippage_ticks = slippage_ticks
        self._trades_from_bars = trades_from_bars
        self._book: dict[str, Order] = {}  # 單號 -> 掛著的單，照接單先後
        self._used: set[str] = set()  # 用過的單號，被拒的也算
        self._open: Status | None = None  # 現在這一節的開盤狀態；收著是 None
        self._last_trade: Trade | None = None  # 最後一筆成交
        self._previous_trade: Trade | None = None  # 再上一筆
        bus.register(GATEWAY, self._on_request)

    # ---- 行情 ----

    def on_data(self, item: Status | Trade) -> None:
        if isinstance(item, Trade):
            last = self._previous_trade = self._last_trade
            self._last_trade = item
            if self._is_open():
                # 上一節的不算：現在掛著的單，都是這一節開盤後才送到的
                is_first = last is None or last.dt < self._open.dt
                self._match(item, None if is_first else last.price)
        elif item.kind is StatusKind.OPEN:
            self._open = item
        elif item.kind is StatusKind.CLOSE:
            self._open = None
            self._expire()
            if item.dt == self._expires_at and self._account.position:
                self._settle(item.trading_date)
            self._publish_snapshot()

    def _match(self, trade: Trade, previous: float | None) -> None:
        """一筆成交撮掛著的單，照接單先後。先發回報，再發帳戶快照。`previous` 是這一節上一筆的價格。"""
        for order_id, order in list(self._book.items()):
            price = self._fill_price(order, trade, previous)
            if price is not None:
                self._fill(order_id, order, price, trade.trading_date)

    def _fill_price(
        self, order: Order, trade: Trade, previous: float | None
    ) -> float | None:
        """
        這張單遇到這一筆，成交在什麼價；不成交回 None。
        限價單：上一筆就碰到限價，表示是之後才送到、馬上能成交的，成交在這一筆的價格；不然是掛著等的，成交在限價。
        這一節的第一筆沒有上一筆，一律當成馬上能成交的。
        """
        if order.type is OrderType.MARKET:
            ticks = self._spec.tick_sizes
            return ticks.step(trade.price, order.side * self._slippage_ticks)
        if not self._reaches(order, trade.price):
            return None
        if previous is None or self._reaches(order, previous):
            return trade.price
        return order.price

    def _fill_inside_bar(self, request: NewOrder) -> None:
        """
        K 棒裡觸發的單，當成馬上遇到一筆觸發時的價格。等下一筆的話，那已經是這根 K 的另一端。
        觸發時的價格：這一筆是從同一根的上一筆連續走過來的，中間經過觸發價就是觸發價；開盤就越過的是開盤價。
        """
        before, last = self._previous_trade, self._last_trade
        price = last.price
        if before is not None and before.dt == last.dt:  # 同一根拆出來的時間都一樣
            low, high = sorted((before.price, last.price))
            if low < request.trigger_price < high:
                price = request.trigger_price
        trade = replace(last, price=price)
        fill_price = self._fill_price(request.order, trade, previous=None)
        if fill_price is not None:  # 限價碰不到就繼續掛著
            self._fill(request.order_id, request.order, fill_price, last.trading_date)

    @staticmethod
    def _reaches(order: Order, price: float) -> bool:
        """這個價格有沒有碰到限價。"""
        if order.side is Side.BUY:
            return price <= order.price
        return price >= order.price

    def _fill(
        self, order_id: str, order: Order, price: float, trading_date: date
    ) -> None:
        del self._book[order_id]
        fill = OrderFilled(
            self._clock.now(),
            order_id,
            self._symbol,
            side=order.side,
            price=price,
            qty=order.qty,
            leaves_qty=0,
        )
        self._account.apply_fill(fill, trading_date, tag="")
        self._publish_report(fill)
        self._publish_snapshot()

    def _expire(self) -> None:
        """收盤：還掛著的全部失效。"""
        for order_id in self._book:
            self._publish_report(
                OrderExpired(self._clock.now(), order_id, self._symbol)
            )
        self._book.clear()

    def _settle(self, trading_date: date) -> None:
        """到期結算。官方是指數最後一段時間的平均，這裡用最後成交價代替。"""
        settled = PositionSettled(
            self._clock.now(), self._symbol, self._last_trade.price
        )
        self._account.settle(settled.dt, settled.price, trading_date)
        self._bus.publish(ACCOUNT, settled)

    # ---- 委託 ----

    def _on_request(self, request: OrderRequest | AccountQuery) -> None:
        match request:
            case NewOrder():
                self._new(request)
            case ReplaceOrder():
                self._replace(request)
            case CancelOrder():
                self._cancel(request)
            case AccountQuery():
                self._publish_snapshot()
            case _:
                raise TypeError(f"unknown request: {request!r}")

    def _new(self, request: NewOrder) -> None:
        if request.order_id in self._used:
            reason = "duplicate order id"
        else:
            reason = self._refuse(request.symbol, request.order)
        self._used.add(request.order_id)
        if reason:
            self._answer(OrderRejected, request, reason=reason)
            return
        self._book[request.order_id] = request.order
        self._answer(OrderAccepted, request)
        if self._trades_from_bars and request.trigger_price is not None:
            self._fill_inside_bar(request)

    def _replace(self, request: ReplaceOrder) -> None:
        resting = self._book.get(request.order_id)
        if resting is None:
            reason = "order is no longer in the book"
        else:
            reason = self._refuse(request.symbol, request.order)
            if not reason and not self._only_price_differs(resting, request.order):
                reason = "only the price can be changed"
        if reason:
            self._answer(OrderReplaceRejected, request, reason=reason)
            return
        self._book[request.order_id] = request.order  # 先後不變
        self._answer(OrderReplaced, request)

    def _cancel(self, request: CancelOrder) -> None:
        if request.order_id not in self._book:
            reason = "order is no longer in the book"
        elif not self._is_open():
            reason = "market is closed"
        else:
            del self._book[request.order_id]
            self._answer(OrderCanceled, request)
            return
        self._answer(OrderCancelRejected, request, reason=reason)

    def _refuse(self, symbol: str, order: Order) -> str:
        """新單與改單共用的檢查。回傳拒絕的理由，空字串是通過。"""
        if not isinstance(order, Order):
            raise TypeError(f"conditional orders are not accepted: {order!r}")
        if symbol != self._symbol:
            return f"unknown contract: {symbol}"
        if not self._is_open():
            return "market is closed"
        is_market = order.type is OrderType.MARKET
        if is_market and order.tif is not TimeInForce.IOC:
            return f"market orders must be IOC, got {order.tif.name}"
        if not is_market and order.tif is not TimeInForce.ROD:
            return f"limit orders must be ROD, got {order.tif.name}"
        spec = self._spec
        if spec.max_order_qty is not None:
            limits = spec.max_order_qty[self._open.section]
            max_qty = limits.market if is_market else limits.limit
            if order.qty > max_qty:
                return f"order qty {order.qty} exceeds the limit {max_qty}"
        if not is_market:
            ticks = spec.tick_sizes
            if ticks.snap(order.price, up=True) != ticks.snap(order.price, up=False):
                return f"limit price {order.price} is off the tick grid"
        return ""

    def _is_open(self) -> bool:
        """現在收不收委託、撮不撮合。收盤那一刻就都停了。"""
        return self._open is not None and self._clock.now() < self._open.closes_at

    @staticmethod
    def _only_price_differs(old: Order, new: Order) -> bool:
        return (old.type, old.side, old.qty) == (new.type, new.side, new.qty)

    # ---- 發出去 ----

    def _answer(self, kind: type[OrderReport], request: OrderRequest, **fields) -> None:
        self._publish_report(
            kind(
                self._clock.now(),
                request.order_id,
                request.symbol,
                **fields,
            )
        )

    def _publish_report(self, report: OrderReport) -> None:
        self._bus.publish(REPORT, report)

    def _publish_snapshot(self) -> None:
        """券商給的帳戶快照。已用保證金 = 口數 × 原始保證金，股票沒有。"""
        account, last = self._account, self._last_trade
        position = account.position
        equity = account.cash if last is None else account.equity(last.price)
        margin_used = float(abs(position) * (self._spec.initial_margin or 0))
        snapshot = AccountSnapshot(
            dt=self._clock.now(),
            positions=(Position(self._symbol, position),) if position else (),
            cash=account.cash,
            equity=equity,
            margin_used=margin_used,
            margin_available=equity - margin_used,
        )
        self._bus.publish(ACCOUNT, snapshot)
