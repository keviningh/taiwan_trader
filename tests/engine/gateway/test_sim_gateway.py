"""模擬交易所：什麼單收、什麼時候成交、成交在什麼價。"""

from datetime import date, datetime, timedelta
from functools import partial

import pytest

from engine.account import Account
from engine.gateway.sim_gateway import SimGateway
from engine.messages.account import AccountQuery, AccountSnapshot, PositionSettled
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
)
from engine.messages.order.request import CancelOrder, NewOrder, ReplaceOrder
from engine.reference.fees import Commission, Fees
from engine.reference.instrument import Instrument
from engine.runtime.clock import SimulatedClock
from engine.runtime.transport import ACCOUNT, GATEWAY, REPORT, Bus
from tests.engine.samples import STOCK, TX

BUY, SELL = Side.BUY, Side.SELL
DAY = date(2026, 7, 7)
NO_LATENCY = timedelta(0)


def at(hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(2026, 7, 7, hour, minute, second)


OPEN, CLOSE = at(8, 45), at(13, 45)


def market(side: Side, qty: int) -> Order:
    return Order(OrderType.MARKET, side, qty, price=None, tif=TimeInForce.IOC)


def limit(side: Side, qty: int, price: float) -> Order:
    return Order(OrderType.LIMIT, side, qty, price, TimeInForce.ROD)


def new(
    dt: datetime, order_id: str, order: Order, trigger_price: float | None = None
) -> NewOrder:
    return NewOrder(dt, order_id, TX.symbol, order, trigger_price)


def trade(dt: datetime, price: float, volume: float = 1) -> Trade:
    return Trade(dt, TX.symbol, DAY, price, volume)


def status(
    dt: datetime, kind: StatusKind, closes_at: datetime | None, section: str = "day"
) -> Status:
    return Status(dt, TX.symbol, DAY, kind, section, closes_at)


OPENING = status(OPEN, StatusKind.OPEN, closes_at=CLOSE)
CLOSING = status(CLOSE, StatusKind.CLOSE, closes_at=None)


def run(
    events: list,
    instrument: Instrument,
    slippage_ticks: int,
    trades_from_bars: bool,
    latency: timedelta,
) -> list[tuple[datetime, object]]:
    """行情和請求照 `dt` 送進去，回傳策略端收到的每一則，和收到的時刻。"""
    clock = SimulatedClock()
    bus = Bus(clock, latency)
    fees = Fees(Commission(0, by_volume=True), instrument.spec)
    gateway = SimGateway(
        clock,
        bus,
        instrument,
        Account(1_000_000, instrument, fees),
        slippage_ticks,
        trades_from_bars,
    )
    received = []
    for topic in (REPORT, ACCOUNT):
        bus.subscribe(topic, lambda msg: received.append((clock.now(), msg)))
    for event in events:
        if isinstance(event, Status | Trade):
            clock.post_data(event.dt, partial(gateway.on_data, event))
        else:
            clock.post_data(event.dt, partial(bus.send, GATEWAY, event))
    clock.run()
    return received


def run_ticks(events: list, slippage_ticks: int) -> list:
    """最常用的那種：台指期、逐筆、沒有延遲。只回傳收到的內容。"""
    received = run(
        events, TX, slippage_ticks, trades_from_bars=False, latency=NO_LATENCY
    )
    return [msg for _, msg in received]


def fills(messages: list) -> list[tuple[str, float]]:
    return [(m.order_id, m.price) for m in messages if isinstance(m, OrderFilled)]


def kinds(messages: list) -> list[type]:
    return [type(m) for m in messages]


# ---- 成交價 ----


@pytest.mark.parametrize("side, price", [(BUY, 20_012), (SELL, 20_008)])
def test_market_order_fills_on_the_next_trade_with_slippage(side, price):
    events = [
        OPENING,
        trade(at(9, 0), 20_000),
        new(at(9, 1), "1", market(side, 1)),
        trade(at(9, 2), 20_010),
        trade(at(9, 3), 20_020),
    ]
    assert fills(run_ticks(events, slippage_ticks=2)) == [("1", price)]


def test_slippage_walks_across_tick_levels():
    """999 往上滑兩跳是 1000、1005。"""
    events = [
        OPENING,
        NewOrder(at(9, 1), "1", STOCK.symbol, market(BUY, 1000), trigger_price=None),
        trade(at(9, 2), 999),
    ]
    received = run(
        events, STOCK, slippage_ticks=2, trades_from_bars=False, latency=NO_LATENCY
    )
    assert fills([msg for _, msg in received]) == [("1", 1005)]


@pytest.mark.parametrize(
    "side, price, before, after, filled_at",
    [
        (BUY, 19_990, 20_000, 19_985, 19_990),  # 掛著等到的：成交在限價
        (BUY, 19_990, 20_000, 19_990, 19_990),  # 剛好碰到就成交
        (BUY, 19_990, 20_000, 19_991, None),
        (BUY, 20_010, 20_000, 20_005, 20_005),  # 一送到就能成交：成交在那一筆
        (SELL, 20_010, 20_000, 20_015, 20_010),
        (SELL, 20_010, 20_000, 20_010, 20_010),
        (SELL, 20_010, 20_000, 20_009, None),
        (SELL, 19_990, 20_000, 19_995, 19_995),
    ],
)
def test_limit_order_price(side, price, before, after, filled_at):
    events = [
        OPENING,
        trade(at(9, 0), before),
        new(at(9, 1), "1", limit(side, 1, price)),
        trade(at(9, 2), after),
    ]
    expected = [] if filled_at is None else [("1", filled_at)]
    assert fills(run_ticks(events, slippage_ticks=5)) == expected  # 限價單不滑價


def test_first_trade_of_the_section_fills_a_limit_at_the_trade_price():
    """開盤就越過限價，成交在開盤價；夜盤最後一筆沒碰到限價不算。"""
    night_open, night_close = datetime(2026, 7, 6, 15), at(5, 0)
    events = [
        status(night_open, StatusKind.OPEN, closes_at=night_close, section="night"),
        trade(at(4, 59), 20_000),
        status(night_close, StatusKind.CLOSE, closes_at=None, section="night"),
        OPENING,
        new(OPEN, "1", limit(BUY, 1, 19_990)),
        trade(at(8, 46), 19_950),
    ]
    assert fills(run_ticks(events, slippage_ticks=0)) == [("1", 19_950)]


def test_trade_at_the_opening_instant_already_belongs_to_the_section():
    """08:45:00 那一筆沒碰到限價，所以後面是掛著等到的。"""
    events = [
        OPENING,
        trade(OPEN, 20_000),
        new(OPEN, "1", limit(BUY, 1, 19_990)),
        trade(at(8, 46), 19_950),
    ]
    assert fills(run_ticks(events, slippage_ticks=0)) == [("1", 19_990)]


def test_whole_order_fills_at_once():
    events = [
        OPENING,
        new(at(9, 1), "1", market(BUY, 5)),
        trade(at(9, 2), 20_000, volume=1),
    ]
    [filled] = [
        m for m in run_ticks(events, slippage_ticks=0) if isinstance(m, OrderFilled)
    ]
    assert (filled.side, filled.qty, filled.leaves_qty) == (BUY, 5, 0)


# ---- K 棒裡觸發的單 ----


@pytest.mark.parametrize(
    "order, slippage, filled",
    [
        (market(SELL, 1), 0, [("1", 19_950)]),  # 觸發價，不是下一筆的 19,900
        (market(SELL, 1), 2, [("1", 19_948)]),
        (limit(SELL, 1, 19_940), 0, [("1", 19_950)]),
        (limit(SELL, 1, 19_960), 0, [("1", 19_960)]),  # 碰不到就掛著，等後面那筆
    ],
)
def test_order_triggered_inside_a_bar_fills_at_the_trigger(order, slippage, filled):
    end = at(9, 0, 59)  # 同一根拆出來的時間都一樣
    events = [
        OPENING,
        trade(end, 20_000),
        trade(end, 19_900),
        new(end, "1", order, trigger_price=19_950),
        trade(end, 19_970),
    ]
    received = run(events, TX, slippage, trades_from_bars=True, latency=NO_LATENCY)
    assert fills([msg for _, msg in received]) == filled


def test_bar_that_opens_past_the_trigger_fills_at_the_open():
    events = [
        OPENING,
        trade(at(9, 0, 59), 20_000),
        trade(at(9, 1, 59), 19_900),
        new(at(9, 1, 59), "1", market(SELL, 1), trigger_price=19_950),
        trade(at(9, 1, 59), 19_970),
    ]
    received = run(
        events, TX, slippage_ticks=0, trades_from_bars=True, latency=NO_LATENCY
    )
    assert fills([msg for _, msg in received]) == [("1", 19_900)]


def test_triggered_order_waits_for_the_next_trade_when_reading_ticks():
    events = [
        OPENING,
        trade(at(9, 0), 20_000),
        trade(at(9, 1), 19_900),
        new(at(9, 1), "1", market(SELL, 1), trigger_price=19_950),
        trade(at(9, 2), 19_890),
    ]
    assert fills(run_ticks(events, slippage_ticks=0)) == [("1", 19_890)]


# ---- 開盤、收盤、到期 ----


def test_orders_are_only_taken_between_open_and_close():
    """開盤那一刻收，收盤那一刻不收、也不成交。"""
    events = [
        new(at(8, 44), "early", market(BUY, 1)),
        OPENING,
        new(OPEN, "1", limit(BUY, 1, 20_000)),
        trade(at(13, 44), 20_010),
        trade(CLOSE, 19_990),
        new(CLOSE, "late", market(BUY, 1)),
        CancelOrder(CLOSE, "1", TX.symbol),
        CLOSING,
    ]
    messages = run_ticks(events, slippage_ticks=0)
    assert kinds(messages) == [
        OrderRejected,
        OrderAccepted,
        OrderRejected,
        OrderCancelRejected,
        OrderExpired,
        AccountSnapshot,
    ]
    assert messages[0].reason == messages[2].reason == "market is closed"
    assert messages[4].order_id == "1"


def test_expired_order_does_not_fill_in_the_next_section():
    night = datetime(2026, 7, 7, 15)
    closes_at = datetime(2026, 7, 8, 5)
    events = [
        OPENING,
        new(at(9, 0), "1", limit(BUY, 1, 20_000)),
        CLOSING,
        status(night, StatusKind.OPEN, closes_at=closes_at, section="night"),
        trade(night, 19_000),
    ]
    assert fills(run_ticks(events, slippage_ticks=0)) == []


def test_position_is_kept_over_a_normal_close():
    events = [
        OPENING,
        new(at(9, 0), "1", market(BUY, 1)),
        trade(at(9, 1), 20_000),
        CLOSING,
    ]
    messages = run_ticks(events, slippage_ticks=0)
    assert PositionSettled not in kinds(messages)
    assert [p.qty for p in messages[-1].positions] == [1]


def test_position_is_settled_at_the_last_price_on_expiry():
    def on_expiry(hour: int, minute: int) -> datetime:
        return datetime(2026, 8, 19, hour, minute)

    def event(dt: datetime, kind: StatusKind, closes_at: datetime | None) -> Status:
        return Status(dt, TX.symbol, dt.date(), kind, "day", closes_at)

    close = on_expiry(13, 30)
    events = [
        event(on_expiry(8, 45), StatusKind.OPEN, close),
        new(on_expiry(9, 0), "1", market(BUY, 1)),
        trade(on_expiry(9, 1), 20_000),
        trade(on_expiry(13, 29), 20_030),
        event(close, StatusKind.CLOSE, None),
    ]
    *_, settled, snapshot = run_ticks(events, slippage_ticks=0)
    assert settled == PositionSettled(close, TX.symbol, 20_030)
    tax = (20_000 + 20_030) * 200 * 0.00002
    assert (snapshot.positions, snapshot.margin_used) == ((), 0)
    assert snapshot.cash == pytest.approx(1_000_000 + 30 * 200 - tax)


# ---- 拒單、改單、撤單 ----


@pytest.mark.parametrize(
    "order, reason",
    [
        (market(BUY, 11), "order qty 11 exceeds the limit 10"),
        (limit(BUY, 101, 20_000), "order qty 101 exceeds the limit 100"),
        (limit(BUY, 1, 20_000.5), "limit price 20000.5 is off the tick grid"),
        (
            Order(OrderType.MARKET, BUY, 1, None, TimeInForce.ROD),
            "market orders must be IOC, got ROD",
        ),
        (
            Order(OrderType.LIMIT, BUY, 1, 20_000, TimeInForce.FOK),
            "limit orders must be ROD, got FOK",
        ),
    ],
)
def test_orders_the_exchange_refuses(order, reason):
    events = [OPENING, new(at(9, 0), "1", order), trade(at(9, 1), 19_000)]
    [rejected] = run_ticks(events, slippage_ticks=0)
    assert (type(rejected), rejected.reason) == (OrderRejected, reason)


@pytest.mark.parametrize("order", [market(BUY, 10), limit(BUY, 100, 20_000)])
def test_order_right_at_the_size_limit_is_accepted(order):
    events = [OPENING, new(at(9, 0), "1", order)]
    assert kinds(run_ticks(events, slippage_ticks=0)) == [OrderAccepted]


def test_qty_limit_is_the_one_of_the_open_section():
    night_open = datetime(2026, 7, 6, 15)
    events = [
        status(night_open, StatusKind.OPEN, closes_at=at(5, 0), section="night"),
        new(night_open, "1", market(BUY, 6)),
    ]
    [rejected] = run_ticks(events, slippage_ticks=0)
    assert rejected.reason == "order qty 6 exceeds the limit 5"


def test_unknown_contract_and_reused_id_are_refused():
    other = NewOrder(at(9, 0), "1", "TAIFEX.TX.202609", market(BUY, 1), None)
    events = [
        OPENING,
        other,
        new(at(9, 1), "1", market(BUY, 1)),  # 被拒的單號也算用過
        new(at(9, 2), "2", market(BUY, 1)),
    ]
    first, second, third = run_ticks(events, slippage_ticks=0)
    assert first.reason == "unknown contract: TAIFEX.TX.202609"
    assert second.reason == "duplicate order id"
    assert isinstance(third, OrderAccepted)


def test_replace_changes_the_price_and_keeps_the_place_in_line():
    events = [
        OPENING,
        trade(at(8, 59), 20_000),
        new(at(9, 0), "1", limit(BUY, 1, 19_000)),
        new(at(9, 1), "2", limit(BUY, 1, 19_990)),
        ReplaceOrder(at(9, 2), "1", TX.symbol, limit(BUY, 1, 19_990)),
        trade(at(9, 3), 19_980),
    ]
    messages = run_ticks(events, slippage_ticks=0)
    assert OrderReplaced in kinds(messages)
    assert fills(messages) == [("1", 19_990), ("2", 19_990)]


@pytest.mark.parametrize(
    "order_id, order, reason",
    [
        ("1", limit(BUY, 2, 19_000), "only the price can be changed"),
        ("1", limit(SELL, 1, 19_000), "only the price can be changed"),
        ("1", limit(BUY, 1, 19_000.5), "limit price 19000.5 is off the tick grid"),
        ("9", limit(BUY, 1, 19_000), "order is no longer in the book"),
    ],
)
def test_refused_replace_leaves_the_order_as_it_was(order_id, order, reason):
    events = [
        OPENING,
        trade(at(8, 59), 20_000),
        new(at(9, 0), "1", limit(BUY, 1, 19_990)),
        ReplaceOrder(at(9, 1), order_id, TX.symbol, order),
        trade(at(9, 2), 19_980),
    ]
    messages = run_ticks(events, slippage_ticks=0)
    [refused] = [m for m in messages if isinstance(m, OrderReplaceRejected)]
    assert refused.reason == reason
    assert fills(messages) == [("1", 19_990)]


def test_canceled_order_does_not_fill_and_a_filled_one_cannot_be_canceled():
    events = [
        OPENING,
        new(at(9, 0), "1", market(BUY, 1)),
        CancelOrder(at(9, 1), "1", TX.symbol),
        new(at(9, 2), "2", market(BUY, 1)),
        trade(at(9, 3), 20_000),
        CancelOrder(at(9, 4), "2", TX.symbol),
    ]
    messages = run_ticks(events, slippage_ticks=0)
    assert fills(messages) == [("2", 20_000)]
    assert [m.order_id for m in messages if isinstance(m, OrderCanceled)] == ["1"]
    assert isinstance(messages[-1], OrderCancelRejected)


# ---- 發出去的 ----


def test_every_fill_is_followed_by_a_snapshot():
    """已用保證金是口數乘每口原始保證金 10 萬。"""
    events = [
        OPENING,
        new(at(9, 0), "1", market(SELL, 1)),
        new(at(9, 0), "2", market(SELL, 1)),
        trade(at(9, 1), 20_000),
        trade(at(9, 2), 19_990),
        AccountQuery(at(9, 3)),
    ]
    messages = run_ticks(events, slippage_ticks=0)
    assert kinds(messages) == [
        OrderAccepted,
        OrderAccepted,
        OrderFilled,
        AccountSnapshot,
        OrderFilled,
        AccountSnapshot,
        AccountSnapshot,
    ]
    last = messages[-1]
    assert [(p.symbol, p.qty) for p in last.positions] == [(TX.symbol, -2)]
    assert last.cash == pytest.approx(1_000_000 - 160)  # 稅
    assert last.equity == pytest.approx(last.cash + 10 * 2 * 200)
    assert last.margin_used == 200_000
    assert last.margin_available == pytest.approx(last.equity - 200_000)


def test_stock_uses_no_margin():
    order = NewOrder(at(9, 1), "1", STOCK.symbol, market(BUY, 1000), None)
    events = [OPENING, order, trade(at(9, 2), 500)]
    received = run(
        events, STOCK, slippage_ticks=0, trades_from_bars=False, latency=NO_LATENCY
    )
    _, snapshot = received[-1]
    assert (snapshot.cash, snapshot.equity) == (1_000_000, 1_000_000)
    assert (snapshot.margin_used, snapshot.margin_available) == (0, 1_000_000)


def test_latency_delays_both_the_order_and_the_report():
    """晚 1 秒送到，所以成交在 09:00:01 那一筆；回報再晚 1 秒。"""
    events = [
        OPENING,
        new(at(9, 0), "1", market(BUY, 1)),
        trade(at(9, 0), 20_000),
        trade(at(9, 0, 1), 20_010),
    ]
    received = run(
        events,
        TX,
        slippage_ticks=0,
        trades_from_bars=False,
        latency=timedelta(seconds=1),
    )
    [(arrived, filled)] = [x for x in received if isinstance(x[1], OrderFilled)]
    assert (filled.price, filled.dt, arrived) == (20_010, at(9, 0, 1), at(9, 0, 2))


def test_negative_slippage_is_rejected():
    with pytest.raises(ValueError, match="cannot be negative"):
        run([], TX, slippage_ticks=-1, trades_from_bars=False, latency=NO_LATENCY)
