"""
模擬券商：兩條匯流排的中間人。不知道策略，只認帳戶與單號。

- 行情：交易所那一側的行情全部轉發到客戶那一側；轉發前先做自己的事（觸價、預約單放出、條件單失效）。
- 委託：先用自己的規則檢查（包含交易所的規則），不過就拒。一般單換成券商的單號送給交易所；條件單扣著，
  條件到了才把那一腳的單（子單）送出。
- 回報：交易所的回報換回客戶的單號轉發。子單的接單不轉（母單早就接了），被拒當作母單失效。
- 觸價看的是交易所撮合完才發的成交，所以子單撮的是下一筆。
- 帳戶：成交先記進實際帳戶，再轉發回報，再發帳戶快照。每一節收盤後、收到查詢也發快照。
"""

from dataclasses import replace
from datetime import date, datetime
from functools import partial
from typing import NamedTuple

from engine.fees import FeePlans
from common.products import ProductCatalog, TickTable
from engine.broker.account import Account, AccountSpec, Terms
from engine.broker.conditions import is_reserved, shape_error, touched
from engine.clock import Clock
from engine.messages.market import Book, Status, StatusKind, Trade
from engine.messages.order import (
    ConditionalOrder,
    ExchangeOrder,
    Order,
    OrderType,
    TimeInForce,
)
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
from engine.transport import (
    BROKER,
    EXCHANGE,
    MARKET_DATA,
    Bus,
    account_topic,
    book_topic,
    report_topic,
    status_topic,
    trade_topic,
)

Key = tuple[str, str]  # (帳戶, 客戶的單號)

# 交易所回了這幾種，單就不在交易所上了；成交要看剩餘口數
_DONE = (OrderCanceled, OrderExpired, OrderRejected)


class _Held(NamedTuple):
    """券商扣著的條件單。"""

    account: str
    order_id: str
    symbol: str
    order: ConditionalOrder


class _Route(NamedTuple):
    """券商的單號對回客戶的單。"""

    account: str
    order_id: str
    symbol: str
    child: bool  # 條件單送出的子單


class Broker:
    def __init__(
        self,
        clock: Clock,
        exchange_bus: Bus,
        client_bus: Bus,
        catalog: ProductCatalog,
        fee_plans: FeePlans,
        accounts: list[AccountSpec],
        max_qty: int | None,
    ) -> None:
        """`max_qty` 是券商的單筆口數上限，None 是不限。"""
        if max_qty is not None and max_qty <= 0:
            raise ValueError(f"單筆口數上限要為正：{max_qty}")
        self._clock = clock
        self._exchange_bus = exchange_bus
        self._client_bus = client_bus
        self._catalog = catalog
        self._fee_plans = fee_plans
        self._accounts = {
            spec.name: Account(spec, partial(self._terms_of, spec.fee_plan))
            for spec in accounts
        }
        if len(self._accounts) != len(accounts):
            raise ValueError("帳戶名稱重複")
        self._terms: dict[tuple[str, str], Terms] = {}
        self._marks: dict[str, float] = {}  # 合約 -> 最後一筆成交價
        self._trading_date: dict[str, date] = {}  # 合約 -> 現在的交易日
        self._max_qty = max_qty
        self._open: dict[str, str] = {}  # 合約 -> 現在開著的那一節
        self._used: set[Key] = set()
        self._held: dict[Key, _Held] = {}  # 照接單先後
        self._at_exchange: dict[Key, str] = {}  # 在交易所上的單 -> 券商的單號
        # 券商的單號 -> 客戶的單；留著，晚到的回報也對得回去
        self._routes: dict[str, _Route] = {}
        self._next_id = 0
        self._ticks: dict[str, TickTable] = {}
        exchange_bus.subscribe_prefix(MARKET_DATA, self._on_market)
        for name in self._accounts:
            exchange_bus.subscribe(report_topic(name), self._on_exchange_report)
        client_bus.register(BROKER, self._on_request)

    # ---- 行情 ----

    def _on_market(self, msg: Status | Trade | Book) -> None:
        if isinstance(msg, Trade):
            self._marks[msg.symbol] = msg.price
            self._trigger(msg)
            topic = trade_topic(msg.symbol)
        elif isinstance(msg, Status):
            self._trading_date[msg.symbol] = msg.trading_date
            if msg.kind is StatusKind.OPEN:
                self._open[msg.symbol] = msg.section
                self._release_reserved(msg.symbol)
            elif msg.kind is StatusKind.CLOSE:
                self._open.pop(msg.symbol, None)
                self._expire_held(msg.symbol)
            topic = status_topic(msg.symbol)
        elif isinstance(msg, Book):
            topic = book_topic(msg.symbol)
        else:
            raise TypeError(f"券商不認得這種行情：{msg!r}")
        self._client_bus.publish(topic, msg)
        if isinstance(msg, Status) and msg.kind is StatusKind.CLOSE:
            for account in self._accounts.values():
                self._publish_snapshot(account)

    def _trigger(self, trade: Trade) -> None:
        for h in self._held_on(trade.symbol, reserved=False):
            if (leg := touched(h.order, trade.price)) is not None:
                del self._held[h.account, h.order_id]
                self._send_child(h, leg.order)

    def _release_reserved(self, symbol: str) -> None:
        for h in self._held_on(symbol, reserved=True):
            del self._held[h.account, h.order_id]
            self._send_child(h, h.order.legs[0].order)

    def _expire_held(self, symbol: str) -> None:
        """觸價、二擇一當節有效；預約單要等下一節，不失效。"""
        for h in self._held_on(symbol, reserved=False):
            del self._held[h.account, h.order_id]
            self._report(OrderExpired(self._now(), h.order_id, h.account, h.symbol))

    def _held_on(self, symbol: str, reserved: bool) -> list[_Held]:
        return [
            h
            for h in self._held.values()
            if h.symbol == symbol and is_reserved(h.order) == reserved
        ]

    def _send_child(self, h: _Held, order: ExchangeOrder) -> None:
        bid = self._route(h.account, h.order_id, h.symbol, child=True)
        self._exchange_bus.send(
            EXCHANGE, NewOrder(self._now(), bid, h.account, h.symbol, order)
        )

    # ---- 委託 ----

    def _on_request(self, req: Request | AccountQuery) -> None:
        if req.account not in self._accounts:
            raise ValueError(f"券商沒有這個帳戶：{req.account}")
        if isinstance(req, AccountQuery):
            self._publish_snapshot(self._accounts[req.account])
        elif isinstance(req, NewOrder):
            self._new(req)
        elif isinstance(req, ReplaceOrder):
            self._replace(req)
        elif isinstance(req, CancelOrder):
            self._cancel(req)
        else:
            raise TypeError(f"券商不認得這種委託：{req!r}")

    def _new(self, req: NewOrder) -> None:
        key = (req.account, req.order_id)
        reason = "單號重複" if key in self._used else self._check_new(req)
        self._used.add(key)
        now, oid, acct, sym = self._now(), req.order_id, req.account, req.symbol
        if reason:
            self._report(OrderRejected(now, oid, acct, sym, reason=reason))
        elif isinstance(req.order, ExchangeOrder):
            bid = self._route(acct, oid, sym, child=False)
            self._exchange_bus.send(EXCHANGE, NewOrder(now, bid, acct, sym, req.order))
        else:
            self._held[key] = _Held(acct, oid, sym, req.order)
            self._report(OrderAccepted(now, oid, acct, sym))

    def _check_new(self, req: NewOrder) -> str:
        order, symbol = req.order, req.symbol
        if isinstance(order, ExchangeOrder):
            if symbol not in self._open:
                return "非交易時段"
            return self._check(symbol, order)
        if reason := shape_error(order):
            return reason
        if is_reserved(order):
            if symbol in self._open:
                return "預約單只在盤外收"
        elif symbol not in self._open:
            return "非交易時段"
        return self._check_legs(symbol, order)

    def _replace(self, req: ReplaceOrder) -> None:
        key = (req.account, req.order_id)
        now, oid, acct, sym = self._now(), req.order_id, req.account, req.symbol
        held, bid = self._held.get(key), self._at_exchange.get(key)
        new = req.order
        if held is not None:
            if not (reason := _symbol_error(held.symbol, sym)):
                reason = self._check_held_replace(held, new)
            if not reason:
                self._held[key] = held._replace(order=new)
                self._report(OrderReplaced(now, oid, acct, sym))
                return
        elif bid is not None:
            route = self._routes[bid]
            if not (reason := _symbol_error(route.symbol, sym)):
                if isinstance(new, ConditionalOrder):
                    reason = "條件單已觸發" if route.child else "一般單不能改成條件單"
                else:
                    reason = self._check(sym, new)
            if not reason:
                self._exchange_bus.send(
                    EXCHANGE, ReplaceOrder(now, bid, acct, sym, new)
                )
                return
        else:
            reason = "單已不在簿上"
        self._report(OrderReplaceRejected(now, oid, acct, sym, reason=reason))

    def _check_held_replace(self, held: _Held, new: Order) -> str:
        if not isinstance(new, ConditionalOrder):
            return "條件單不能改成一般單"
        if reason := shape_error(new):
            return reason
        if is_reserved(new) != is_reserved(held.order):
            return "不能改條件的種類"
        return self._check_legs(held.symbol, new)

    def _cancel(self, req: CancelOrder) -> None:
        key = (req.account, req.order_id)
        now, oid, acct, sym = self._now(), req.order_id, req.account, req.symbol
        held, bid = self._held.get(key), self._at_exchange.get(key)
        if held is not None:
            if not (reason := _symbol_error(held.symbol, sym)):
                del self._held[key]
                self._report(OrderCanceled(now, oid, acct, sym))
                return
        elif bid is not None:
            if not (reason := _symbol_error(self._routes[bid].symbol, sym)):
                self._exchange_bus.send(EXCHANGE, CancelOrder(now, bid, acct, sym))
                return
        else:
            reason = "單已不在簿上"
        self._report(OrderCancelRejected(now, oid, acct, sym, reason=reason))

    def _check_legs(self, symbol: str, order: ConditionalOrder) -> str:
        for leg in order.legs:
            if reason := self._check(symbol, leg.order):
                return reason
        return ""

    def _check(self, symbol: str, order: ExchangeOrder) -> str:
        """一張原生單的規則（包含交易所的）。回傳拒單理由，空字串是通過。"""
        if order.tif is not TimeInForce.ROD:
            return f"只收 ROD：{order.tif.name}"
        if self._max_qty is not None and order.qty > self._max_qty:
            return f"單筆 {order.qty} 口超過上限 {self._max_qty}"
        if order.type is OrderType.LIMIT:
            ticks = self._ticks_of(symbol)
            if ticks.snap(order.price, up=True) != ticks.snap(order.price, up=False):
                return f"限價 {order.price} 不在跳動網格上"
        return ""

    # ---- 交易所的回報 ----

    def _on_exchange_report(self, r: Report) -> None:
        route = self._routes[r.order_id]
        account = self._accounts[route.account]
        if isinstance(r, OrderFilled):
            account.apply_fill(
                r.dt, r.symbol, route.order_id, r.side, r.price, r.qty,
                self._trading_date[r.symbol],
            )  # fmt: skip
        if isinstance(r, _DONE) or (isinstance(r, OrderFilled) and not r.leaves_qty):
            self._at_exchange.pop((route.account, route.order_id), None)
        if route.child:
            if isinstance(r, OrderAccepted):
                return
            if isinstance(r, OrderRejected):
                r = OrderExpired(r.dt, r.order_id, r.account, r.symbol)
        self._report(replace(r, order_id=route.order_id))
        if isinstance(r, OrderFilled):
            self._publish_snapshot(account)

    # ---- 其他 ----

    def _route(self, account: str, order_id: str, symbol: str, child: bool) -> str:
        """給一個券商的單號，記下它是客戶的哪張單、現在在交易所上。"""
        self._next_id += 1
        bid = f"B{self._next_id}"
        self._routes[bid] = _Route(account, order_id, symbol, child)
        self._at_exchange[account, order_id] = bid
        return bid

    def _publish_snapshot(self, account: Account) -> None:
        snapshot = account.snapshot(self._now(), self._marks)
        self._client_bus.publish(account_topic(account.spec.name), snapshot)

    def _terms_of(self, plan: str, symbol: str) -> Terms:
        terms = self._terms.get((plan, symbol))
        if terms is None:
            exchg, product, *_ = symbol.split(".")
            spec = self._catalog.get(exchg, product)
            fees = self._fee_plans.fees(plan, self._catalog, spec)
            terms = Terms(fees, spec.initial_margin or 0.0)
            self._terms[plan, symbol] = terms
        return terms

    def _report(self, report: Report) -> None:
        self._client_bus.publish(report_topic(report.account), report)

    def _now(self) -> datetime:
        return self._clock.now()

    def _ticks_of(self, symbol: str) -> TickTable:
        ticks = self._ticks.get(symbol)
        if ticks is None:
            exchg, product, *_ = symbol.split(".")
            ticks = self._catalog.ticks_of(self._catalog.get(exchg, product))
            self._ticks[symbol] = ticks
        return ticks


def _symbol_error(on_book: str, requested: str) -> str:
    return "" if on_book == requested else f"合約不符：簿上是 {on_book}"
