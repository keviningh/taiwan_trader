"""歷史資料照什麼順序、在幾點放出來。"""

from datetime import date, datetime

import pytest

from engine.messages.market import Status, StatusKind, Trade
from engine.runtime.clock import SimulatedClock
from engine.source.replay.replay_source import ReplaySource
from tests.engine.samples import TX, GivenTrades

DAY = date(2026, 7, 7)


def trade(dt: datetime, price: float, trading_date: date = DAY) -> Trade:
    return Trade(dt, TX.symbol, trading_date, price, volume=1)


def replay(trades: list[Trade], first_day: date, last_day: date) -> list:
    """每一則放出來的時刻和內容。"""
    clock, out = SimulatedClock(), []
    source = ReplaySource(clock, TX, GivenTrades(trades), first_day, last_day)
    source.start(lambda item: out.append((clock.now(), item)))
    clock.run()
    return out


def test_order_within_a_trading_day():
    night_open, night_close = datetime(2026, 7, 6, 15), datetime(2026, 7, 7, 5)
    day_open, day_close = datetime(2026, 7, 7, 8, 45), datetime(2026, 7, 7, 13, 45)
    trades = [
        trade(night_open, 1),
        trade(night_close, 2),
        trade(day_open, 3),
        trade(day_open, 4),  # 同一秒照檔案的先後
        trade(day_close, 5),
    ]
    out = replay(trades, DAY, DAY)
    assert all(item.dt == now for now, item in out)
    seen = [x.price if isinstance(x, Trade) else (x.kind, x.section) for _, x in out]
    assert seen == [
        (StatusKind.DAY_CHANGE, None),
        (StatusKind.OPEN, "night"),
        1,
        2,
        (StatusKind.CLOSE, "night"),
        (StatusKind.OPEN, "day"),
        3,
        4,
        5,
        (StatusKind.CLOSE, "day"),
    ]
    [_, night, *_] = [item for _, item in out if isinstance(item, Status)]
    assert night.closes_at == night_close


def test_closed_days_are_skipped_and_days_without_trades_still_open():
    """07-10 臨時停市；其他天沒有成交也照樣開盤、收盤。"""
    out = replay([], date(2026, 7, 9), date(2026, 7, 13))
    days = [x.trading_date for _, x in out if x.kind is StatusKind.DAY_CHANGE]
    assert days == [date(2026, 7, 9), date(2026, 7, 13)]
    assert len([x for _, x in out if x.kind is StatusKind.CLOSE]) == 4


def test_stops_after_the_contract_expires():
    out = replay([], date(2026, 8, 18), date(2026, 8, 21))
    assert out[-1][0] == datetime(2026, 8, 19, 13, 30)


def test_trade_outside_the_sections_raises():
    with pytest.raises(ValueError, match="not in any section of 2026-07-07"):
        replay([trade(datetime(2026, 7, 7, 6), 1)], DAY, DAY)


def test_days_in_the_wrong_order_raise():
    with pytest.raises(ValueError, match="first_day is after last_day"):
        replay([], date(2026, 7, 8), DAY)
