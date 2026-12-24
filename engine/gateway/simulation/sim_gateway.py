"""
模擬 Gateway：收委託、檢查、撮合、發回報，並記一份實際帳戶。回測和沙盤共用，差別只在行情和時鐘。

- 只認得帳戶、單號、合約，不知道策略。只收市價、限價；條件單扣在策略端，送到這裡是程式寫錯。
- 行情先進這裡（`on_data`），再給策略端：策略端看到這個價格時，這一筆造成的成交已經發生。
- 只撮送到之後的成交：T 送到的單，撮得到 T 的下一筆。
- 開盤（含）到收盤（不含）才收單、才撮合。
- 規則跟真的券商一樣嚴，回測放水的話，實盤就會被拒。
- 還沒做：部分成交（一律全部成交）、保證金不夠就拒單、開盤前收單（`PRE_OPEN`）。
"""

from datetime import date
from typing import NamedTuple

from engine.gateway.simulation.sim_account import SimAccount
from engine.messages.market import Status, StatusKind, Trade
from engine.messages.exchange_order import ExchangeOrder, OrderType, Side, TimeInForce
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
from engine.messages.request import (
    AccountQuery,
    CancelOrder,
    NewOrder,
    ReplaceOrder,
    Request,
)
from engine.reference.instrument import Instrument
from engine.runtime.clock import Clock
from engine.runtime.transport import GATEWAY, Bus, account_topic, report_topic

_Key = tuple[str, str]  # (帳戶, 單號)


class _Resting(NamedTuple):
    """掛著的單。"""

    account: str
    order_id: str
    symbol: str
    order: ExchangeOrder


class SimGateway:
    def __init__(
        self,
        clock: Clock,
        bus: Bus,
        instruments: list[Instrument],
        accounts: list[SimAccount],
        slippage_ticks: int,
    ) -> None:
        """`slippage_ticks`：市價單往不利的方向滑幾跳。"""
        if slippage_ticks < 0:
            raise ValueError(f"滑價不能是負的：{slippage_ticks}")
        self._clock = clock
        self._bus = bus
        self._specs = {i.symbol: i.spec for i in instruments}
        self._accounts = {a.name: a for a in accounts}
        self._slippage_ticks = slippage_ticks
        self._book: dict[_Key, _Resting] = {}  # 照接單先後
        self._used: set[_Key] = set()  # 用過的單號，被拒的也算
        self._open: dict[str, Status] = {}  # 合約 -> 現在這一節的開盤狀態
        self._last_prices: dict[str, float] = {}  # 合約 -> 最新成交價
        bus.register(GATEWAY, self._on_request)

    # ---- 行情 ----

    def on_data(self, item: Status | Trade) -> None:
        if isinstance(item, Trade):
            self._last_prices[item.symbol] = item.price
            if self._is_open(item.symbol):
                self._match(item)
        elif item.kind is StatusKind.OPEN:
            self._open[item.symbol] = item
        elif item.kind is StatusKind.CLOSE:
            del self._open[item.symbol]
            self._expire(item.symbol)
            for account in self._accounts.values():
                self._publish_snapshot(account)

    def _match(self, trade: Trade) -> None:
        """一筆成交撮這個合約掛著的單，照接單先後。先發回報，再發帳戶快照。"""
        for r in self._resting_on(trade.symbol):
            price = self._fill_price(r.order, trade)
            if price is not None:
                self._fill(r, price, trade.trading_date)

    def _fill_price(self, order: ExchangeOrder, trade: Trade) -> float | None:
        """這張單遇到這一筆，成交在什麼價；不成交回 None。"""
        if order.type is OrderType.MARKET:
            ticks = self._specs[trade.symbol].tick_sizes
            return ticks.step(trade.price, order.side * self._slippage_ticks)
        if order.side is Side.BUY:
            return trade.price if trade.price <= order.price else None
        return trade.price if trade.price >= order.price else None

    def _fill(self, r: _Resting, price: float, trading_date: date) -> None:
        del self._book[r.account, r.order_id]
        fill = OrderFilled(
            self._clock.now(),
            r.order_id,
            r.account,
            r.symbol,
            side=r.order.side,
            price=price,
            qty=r.order.qty,
            leaves_qty=0,
        )
        account = self._accounts[r.account]
        account.apply_fill(fill, trading_date)
        self._publish_report(fill)
        self._publish_snapshot(account)

    def _expire(self, symbol: str) -> None:
        """收盤：還掛著的全部失效。"""
        for r in self._resting_on(symbol):
            del self._book[r.account, r.order_id]
            self._publish_report(
                OrderExpired(self._clock.now(), r.order_id, r.account, r.symbol)
            )

    def _resting_on(self, symbol: str) -> list[_Resting]:
        return [r for r in self._book.values() if r.symbol == symbol]

    # ---- 委託 ----

    def _on_request(self, request: Request | AccountQuery) -> None:
        match request:
            case NewOrder():
                self._new(request)
            case ReplaceOrder():
                self._replace(request)
            case CancelOrder():
                self._cancel(request)
            case AccountQuery():
                self._publish_snapshot(self._accounts[request.account])
            case _:
                raise TypeError(f"Gateway 不認得的請求：{request!r}")

    def _new(self, request: NewOrder) -> None:
        key = request.account, request.order_id
        if key in self._used:
            reason = "單號重複"
        else:
            reason = self._refuse(request.symbol, request.order)
        self._used.add(key)
        if reason:
            self._answer(OrderRejected, request, reason=reason)
            return
        self._book[key] = _Resting(
            request.account, request.order_id, request.symbol, request.order
        )
        self._answer(OrderAccepted, request)

    def _replace(self, request: ReplaceOrder) -> None:
        key = request.account, request.order_id
        resting = self._book.get(key)
        if resting is None:
            reason = "單已不在簿上"
        else:
            reason = self._refuse(request.symbol, request.order)
            if not reason and not self._only_price_differs(
                resting.order, request.order
            ):
                reason = "改單只能改價"
        if reason:
            self._answer(OrderReplaceRejected, request, reason=reason)
            return
        self._book[key] = resting._replace(order=request.order)  # 先後不變
        self._answer(OrderReplaced, request)

    def _cancel(self, request: CancelOrder) -> None:
        key = request.account, request.order_id
        if key not in self._book:
            reason = "單已不在簿上"
        elif not self._is_open(request.symbol):
            reason = "非交易時段"
        else:
            del self._book[key]
            self._answer(OrderCanceled, request)
            return
        self._answer(OrderCancelRejected, request, reason=reason)

    def _refuse(self, symbol: str, order: ExchangeOrder) -> str:
        """新單與改單共用的檢查。回傳拒絕的理由，空字串是通過。"""
        if not isinstance(order, ExchangeOrder):
            raise TypeError(f"Gateway 不收條件單：{order!r}")
        if not self._is_open(symbol):
            return "非交易時段"
        is_market = order.type is OrderType.MARKET
        if is_market and order.tif is not TimeInForce.IOC:
            return f"市價單只收 IOC，不收 {order.tif.name}"
        if not is_market and order.tif is not TimeInForce.ROD:
            return f"限價單只收 ROD，不收 {order.tif.name}"
        spec = self._specs[symbol]
        if spec.max_order_qty is not None:
            limits = spec.max_order_qty[self._open[symbol].section]
            max_qty = limits.market if is_market else limits.limit
            if order.qty > max_qty:
                return f"一張單 {order.qty} 超過上限 {max_qty}"
        if not is_market:
            ticks = spec.tick_sizes
            if ticks.snap(order.price, up=True) != ticks.snap(order.price, up=False):
                return f"限價 {order.price} 不在跳動網格上"
        return ""

    def _is_open(self, symbol: str) -> bool:
        """現在收不收委託、撮不撮合。收盤那一刻就都停了。"""
        status = self._open.get(symbol)
        return status is not None and self._clock.now() < status.closes_at

    @staticmethod
    def _only_price_differs(old: ExchangeOrder, new: ExchangeOrder) -> bool:
        return (old.type, old.side, old.qty) == (new.type, new.side, new.qty)

    # ---- 發出去 ----

    def _answer(self, kind: type[Report], request: Request, **fields) -> None:
        self._publish_report(
            kind(
                self._clock.now(),
                request.order_id,
                request.account,
                request.symbol,
                **fields,
            )
        )

    def _publish_report(self, report: Report) -> None:
        self._bus.publish(report_topic(report.account), report)

    def _publish_snapshot(self, account: SimAccount) -> None:
        snapshot = account.snapshot(self._clock.now(), self._last_prices)
        self._bus.publish(account_topic(account.name), snapshot)
