"""事件佇列：同一時刻誰先、計時器、時間只往前走。"""

from datetime import UTC, datetime, timedelta

import pytest

from engine.runtime.clock import SimulatedClock

T0 = datetime(2026, 7, 7, 9)
T1 = T0 + timedelta(seconds=1)


def test_earliest_first_then_message_timer_data():
    clock, ran = SimulatedClock(), []
    clock.post_data(T1, lambda: ran.append("later"))
    clock.post_data(T0, lambda: ran.append("data 1"))
    clock.post_data(T0, lambda: ran.append("data 2"))
    clock.set_timer(T0, lambda: ran.append("timer"))
    clock.post_message(T0, lambda: ran.append("message"))
    clock.run()
    assert ran == ["message", "timer", "data 1", "data 2", "later"]


def test_events_posted_while_running_take_their_place():
    """資料處理中發的訊息，排在同一時刻下一筆資料之前。"""
    clock, ran = SimulatedClock(), []

    def first() -> None:
        ran.append("data 1")
        clock.post_message(clock.now(), lambda: ran.append("message"))

    clock.post_data(T0, first)
    clock.post_data(T0, lambda: ran.append("data 2"))
    clock.run()
    assert ran == ["data 1", "message", "data 2"]


def test_now_is_the_time_of_the_event():
    clock, seen = SimulatedClock(), []
    for dt in (T1, T0):
        clock.post_data(dt, lambda: seen.append(clock.now()))
    with pytest.raises(RuntimeError, match="not started"):
        clock.now()
    clock.run()
    assert seen == [T0, T1]


def test_canceled_timer_does_not_fire():
    clock, ran = SimulatedClock(), []
    clock.set_timer(T0, lambda: ran.append("canceled")).cancel()
    clock.set_timer(T0, lambda: ran.append("kept"))
    clock.run()
    assert ran == ["kept"]


def test_cannot_post_into_the_past():
    clock = SimulatedClock()
    clock.post_data(T1, lambda: clock.set_timer(T0, lambda: None))
    with pytest.raises(ValueError, match="earlier than now"):
        clock.run()


def test_time_zones_are_rejected():
    with pytest.raises(ValueError, match="time zone"):
        SimulatedClock().post_data(T0.replace(tzinfo=UTC), lambda: None)
