"""匯流排：送給誰、晚多久到。"""

from datetime import datetime, timedelta

import pytest

from engine.runtime.clock import SimulatedClock
from engine.runtime.transport import (
    ACCOUNT,
    GATEWAY,
    LOG,
    REPORT,
    STATUS,
    TRADE,
    Bus,
)

T0 = datetime(2026, 7, 7, 9)
LATENCY = timedelta(seconds=1)


def test_only_the_way_to_and_from_the_gateway_is_delayed():
    clock = SimulatedClock()
    bus = Bus(clock, LATENCY)
    arrived = {}
    for topic in (TRADE, STATUS, LOG, REPORT, ACCOUNT):
        bus.subscribe(
            topic, lambda _, topic=topic: arrived.update({topic: clock.now()})
        )
    bus.register(GATEWAY, lambda _: arrived.update({GATEWAY: clock.now()}))

    def send_all() -> None:
        for topic in (TRADE, STATUS, LOG, REPORT, ACCOUNT):
            bus.publish(topic, "hi")
        bus.send(GATEWAY, "hi")

    clock.post_data(T0, send_all)
    clock.run()
    late = T0 + LATENCY
    assert arrived == {
        TRADE: T0,
        STATUS: T0,
        LOG: T0,
        REPORT: late,
        ACCOUNT: late,
        GATEWAY: late,
    }


def test_zero_latency_still_goes_through_the_clock():
    """先做完手上的事，訊息才到。"""
    clock = SimulatedClock()
    bus = Bus(clock, latency=timedelta(0))
    ran = []
    bus.subscribe(TRADE, lambda msg: ran.append(f"1 got {msg}"))
    bus.subscribe(TRADE, lambda msg: ran.append(f"2 got {msg}"))

    def publish() -> None:
        bus.publish(TRADE, "trade")
        ran.append("published")

    clock.post_data(T0, publish)
    clock.run()
    assert ran == ["published", "1 got trade", "2 got trade"]


def test_endpoint_must_be_registered_exactly_once():
    clock = SimulatedClock()
    bus = Bus(clock, latency=timedelta(0))
    with pytest.raises(ValueError, match="not registered"):
        bus.send(GATEWAY, "hi")
    bus.register(GATEWAY, lambda _: None)
    with pytest.raises(ValueError, match="already registered"):
        bus.register(GATEWAY, lambda _: None)
