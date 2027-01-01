"""策略端接在匯流排上：跟券商對帳、平倉沒成交就再送、有問題的事記下來。Gateway 是假的。"""

from datetime import datetime, timedelta

import pytest

from engine.client.client import AccountConfig, Client, TradeIssue
from engine.client.executor.executor import Stuck
from engine.client.rules.before_close import FlatBeforeClose
from engine.client.shared.order_intent import MarketOrder
from engine.client.strategy import Strategy
from engine.data_series.inputs import TimeBars
from engine.messages.account import AccountSnapshot, Position
from engine.messages.market import Status, StatusKind, Trade
from engine.messages.order.order import Side
from engine.messages.order.report import OrderAccepted, OrderCanceled, OrderFilled
from engine.messages.order.request import NewOrder
from engine.reference.fees import Commission, Fees
from engine.runtime.clock import SimulatedClock
from engine.runtime.transport import ACCOUNT, GATEWAY, LOG, REPORT, STATUS, TRADE, Bus
from tests.engine.client.samples import CLOSE, DAY, OPEN, at
from tests.engine.samples import TX


class BuyOnce(Strategy):
    """第一根 60 分 K 收完買 1 口。"""

    def __init__(self) -> None:
        self.inputs = {"m60": TimeBars("m60", count=1)}
        self.main = "m60"

    def decide(self, market, account):
        is_first = market.series("m60")[-1].dt == at(9, 45)
        return [MarketOrder(Side.BUY, 1)] if is_first else []


class NoBuyers:
    """接了就成交買單；賣單沒有對手，全部取消。"""

    def __init__(self, clock: SimulatedClock, bus: Bus) -> None:
        self._clock, self._bus = clock, bus
        self.sells: list[tuple[datetime, str]] = []
        bus.register(GATEWAY, self._on_request)

    def _on_request(self, request: NewOrder) -> None:
        head = self._clock.now(), request.order_id, request.symbol
        side, qty = request.order.side, request.order.qty
        self._bus.publish(REPORT, OrderAccepted(*head))
        if side is Side.BUY:
            filled = OrderFilled(*head, side, price=20_000, qty=qty, leaves_qty=0)
            self._bus.publish(REPORT, filled)
        else:
            self.sells.append(head[:2])
            self._bus.publish(REPORT, OrderCanceled(*head))


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock()


@pytest.fixture
def bus(clock: SimulatedClock) -> Bus:
    bus = Bus(clock, latency=timedelta(0))
    fees = Fees(Commission(50, by_volume=True), TX.spec)
    flat = FlatBeforeClose(
        no_new_within=timedelta(minutes=10),
        flatten_within=timedelta(seconds=5),
        sections=frozenset({"day"}),
    )
    Client(clock, bus, TX, AccountConfig(1_000_000, fees), BuyOnce(), [flat])
    opening = Status(OPEN, TX.symbol, DAY, StatusKind.OPEN, "day", CLOSE)
    closing = Status(CLOSE, TX.symbol, DAY, StatusKind.CLOSE, "day", None)
    clock.post_data(OPEN, lambda: bus.publish(STATUS, opening))
    clock.post_data(CLOSE, lambda: bus.publish(STATUS, closing))
    return bus


@pytest.mark.parametrize(
    "positions, cash, matches",
    [
        ((), 1_000_000, True),
        ((), 999_999, False),
        ((Position(TX.symbol, 1),), 1_000_000, False),
    ],
)
def test_broker_and_client_must_agree(clock, bus, positions, cash, matches):
    snapshot = AccountSnapshot(
        at(9, 0),
        positions,
        cash,
        equity=cash,
        margin_used=0,
        margin_available=cash,
    )
    clock.post_data(snapshot.dt, lambda: bus.publish(ACCOUNT, snapshot))
    if matches:
        clock.run()
    else:
        with pytest.raises(RuntimeError, match="mismatch"):
            clock.run()


def test_flatten_without_a_fill_is_sent_every_second_until_the_close(clock, bus):
    """13:44:55 開始平，每秒一張；連續 3 張沒成交通知一次，收盤就停。"""
    gateway, log = NoBuyers(clock, bus), []
    bus.subscribe(LOG, log.append)
    first = Trade(at(8, 46), TX.symbol, DAY, price=20_000, volume=1)
    clock.post_data(first.dt, lambda: bus.publish(TRADE, first))
    clock.run()
    assert gateway.sells == [(at(13, 44, 55 + i), f"2-{i + 1}") for i in range(5)]
    [stuck] = [x for x in log if isinstance(x, Stuck)]
    assert stuck.dt == at(13, 44, 57)


def test_late_trade_is_logged(clock, bus):
    log = []
    bus.subscribe(LOG, log.append)
    NoBuyers(clock, bus)
    late = Trade(at(9, 44, 59), TX.symbol, DAY, price=20_000, volume=1)
    clock.post_data(at(9, 45, 2), lambda: bus.publish(TRADE, late))
    clock.run()
    [issue] = [x for x in log if isinstance(x, TradeIssue)]
    assert issue.trade == late
    assert issue.reason.startswith("m60: ")
