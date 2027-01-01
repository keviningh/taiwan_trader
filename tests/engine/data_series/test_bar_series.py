"""成交合成 K：什麼時候收、沒有成交補什麼、時間不對的成交怎麼辦。"""

from datetime import date, datetime, timedelta
from functools import partial

import pytest

from engine.data_series.bars.bar_series import BarSeries
from engine.data_series.inputs import Bars, TimeBars, VolumeBars
from engine.messages.market import Bar, Status, StatusKind, Trade
from engine.reference.instrument import Instrument
from engine.runtime.clock import SimulatedClock
from tests.engine.samples import STOCK, TX

DAY = date(2026, 7, 7)
NIGHT_OPEN = datetime(2026, 7, 6, 15)


def at(hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(2026, 7, 7, hour, minute, second)


def trade(dt: datetime, price: float, volume: float = 1) -> Trade:
    return Trade(dt, TX.symbol, DAY, price, volume)


class Play:
    """播一個交易日。`late` 的每一筆是（幾點才到, 成交），其他的準時到。"""

    def __init__(
        self,
        instrument: Instrument,
        kind: Bars,
        trades: list[Trade],
        late: list[tuple[datetime, Trade]],
    ) -> None:
        self.clock = clock = SimulatedClock()
        self.notified: list[tuple[datetime, bool]] = []  # 幾點通知、是不是新的一根
        self.issues: list[str] = []
        self.series = BarSeries(
            clock,
            instrument,
            kind,
            on_bar=lambda is_new: self.notified.append((clock.now(), is_new)),
        )
        sections = instrument.sections_on(DAY)
        for s in sections:
            status = Status(
                s.opens_at,
                instrument.symbol,
                DAY,
                StatusKind.OPEN,
                s.name,
                s.closes_at,
            )
            clock.post_data(s.opens_at, partial(self.series.on_status, status))
        for arrives_at, t in [*((t.dt, t) for t in trades), *late]:
            clock.post_data(arrives_at, partial(self._on_trade, t))
        for s in sections:
            status = Status(
                s.closes_at, instrument.symbol, DAY, StatusKind.CLOSE, s.name, None
            )
            clock.post_data(s.closes_at, partial(self.series.on_status, status))
        clock.run()

    def _on_trade(self, t: Trade) -> None:
        if issue := self.series.on_trade(t):
            self.issues.append(issue)

    @property
    def traded_bars(self) -> list[Bar]:
        """有成交的那幾根，不看補的平盤。"""
        return [b for b in self.series.bars if b.volume]


# ---- 時間 K ----


def test_trades_go_into_the_bar_they_belong_to():
    played = Play(
        TX,
        TimeBars("m5", count=400),
        trades=[
            trade(at(8, 45), 100, volume=2),
            trade(at(8, 46), 103, volume=3),
            trade(at(8, 47), 99, volume=4),
            trade(at(8, 49, 59), 101, volume=5),
            trade(at(8, 50), 102, volume=6),
        ],
        late=[],
    )
    assert played.traded_bars == [
        Bar(at(8, 50), DAY, open=100, high=103, low=99, close=101, volume=14),
        Bar(at(8, 55), DAY, open=102, high=102, low=102, close=102, volume=6),
    ]
    assert played.issues == []


def test_bars_close_on_time_without_trades_and_are_filled_flat():
    played = Play(
        TX, TimeBars("m60", count=400), trades=[trade(at(8, 45), 100)], late=[]
    )
    bars = list(played.series.bars)
    assert [b.dt for b in bars] == [at(9 + i, 45) for i in range(5)]
    assert [b.volume for b in bars] == [1, 0, 0, 0, 0]
    assert all(b.open == b.high == b.low == b.close == 100 for b in bars)
    assert played.notified == [(b.dt, True) for b in bars]


def test_nothing_to_fill_from_before_the_first_trade():
    played = Play(
        TX, TimeBars("m60", count=400), trades=[trade(at(13, 0), 100)], late=[]
    )
    assert [b.dt for b in played.series.bars] == [at(13, 45)]


def test_trade_at_the_closing_instant_joins_the_last_bar():
    played = Play(
        TX,
        TimeBars("m5", count=400),
        trades=[trade(at(13, 44), 100), trade(at(13, 45), 105)],
        late=[],
    )
    assert played.traded_bars == [Bar(at(13, 45), DAY, 100, 105, 100, 105, volume=2)]


def test_daily_bar_covers_the_night_and_is_never_filled_flat():
    trades = [
        trade(NIGHT_OPEN, 100),
        trade(at(4, 59), 90),
        trade(at(8, 45), 110),
        trade(at(13, 45), 105),
    ]
    played = Play(TX, TimeBars("day", count=5), trades=trades, late=[])
    assert list(played.series.bars) == [
        Bar(at(13, 45), DAY, 100, 110, 90, 105, volume=4)
    ]
    assert played.notified == [(at(13, 45), True)]
    assert not Play(TX, TimeBars("day", count=5), trades=[], late=[]).series.bars


def test_stock_daily_bar_closes_at_its_own_close():
    bars = Play(
        STOCK, TimeBars("day", count=5), trades=[trade(at(9, 0), 500)], late=[]
    ).series.bars
    assert [b.dt for b in bars] == [at(13, 30)]


def test_only_the_last_bars_are_kept():
    played = Play(TX, TimeBars("m60", count=2), trades=[trade(at(8, 45), 100)], late=[])
    assert [b.dt for b in played.series.bars] == [at(12, 45), at(13, 45)]


# ---- 時間跟時鐘對不上的成交 ----


def test_trade_of_the_next_bar_closes_this_one_early():
    played = Play(
        TX,
        TimeBars("m5", count=400),
        trades=[trade(at(8, 45), 100)],
        late=[(at(8, 49, 59), trade(at(8, 50), 105))],
    )
    assert [(b.dt, b.close) for b in played.traded_bars] == [
        (at(8, 50), 100),
        (at(8, 55), 105),
    ]
    assert played.notified[0] == (at(8, 49, 59), True)
    assert [dt for dt, _ in played.notified].count(at(8, 50)) == 0  # 沒有再收一次


def test_trade_more_than_one_bar_ahead_is_dropped():
    played = Play(
        TX,
        TimeBars("m5", count=400),
        trades=[trade(at(8, 45), 100)],
        late=[(at(8, 46), trade(at(8, 55), 105))],
    )
    assert [b.dt for b in played.traded_bars] == [at(8, 50)]
    assert played.issues == ["more than one bar ahead, dropped"]


def test_late_trade_is_merged_into_the_bar_just_closed():
    played = Play(
        TX,
        TimeBars("m5", count=400),
        trades=[trade(at(8, 45), 100)],
        late=[(at(8, 50, 1), trade(at(8, 49, 58), 95, volume=3))],
    )
    assert played.traded_bars == [Bar(at(8, 50), DAY, 100, 100, 95, 95, volume=4)]
    assert played.notified[:2] == [(at(8, 50), True), (at(8, 50, 1), False)]
    assert played.issues == [f"late, merged into bar {at(8, 50)}"]


def test_late_trade_replaces_a_flat_bar():
    played = Play(
        TX,
        TimeBars("m5", count=400),
        trades=[trade(at(8, 45), 100)],
        late=[(at(8, 55, 1), trade(at(8, 54), 95))],
    )
    assert played.traded_bars[1] == Bar(at(8, 55), DAY, 95, 95, 95, 95, volume=1)


def test_late_trade_after_the_close_joins_the_last_bar():
    played = Play(
        TX,
        TimeBars("m5", count=400),
        trades=[trade(at(13, 44), 100)],
        late=[(at(13, 45) + timedelta(seconds=2), trade(at(13, 45), 101))],
    )
    assert played.traded_bars == [Bar(at(13, 45), DAY, 100, 101, 100, 101, volume=2)]


def test_trade_too_late_to_correct_is_dropped():
    played = Play(
        TX,
        TimeBars("m5", count=400),
        trades=[trade(at(8, 45), 100)],
        late=[(at(8, 56), trade(at(8, 46), 95))],
    )
    assert played.traded_bars == [Bar(at(8, 50), DAY, 100, 100, 100, 100, volume=1)]
    assert "no longer the last one, dropped" in played.issues[0]


# ---- 量 K ----


def test_volume_bar_closes_once_it_is_full():
    """跨過去的那一筆整筆算進去，時間是最後一筆的。"""
    trades = [
        trade(at(9, 0), 100, volume=6),
        trade(at(9, 1), 102, volume=6),
        trade(at(9, 2), 101, volume=10),
    ]
    played = Play(TX, VolumeBars(size=10, count=9), trades=trades, late=[])
    assert list(played.series.bars) == [
        Bar(at(9, 1), DAY, 100, 102, 100, 102, volume=12),
        Bar(at(9, 2), DAY, 101, 101, 101, 101, volume=10),
    ]


def test_unfilled_volume_bar_closes_with_the_trading_day():
    """夜盤收盤時不收，接到日盤；當天最後收盤才收。"""
    trades = [trade(NIGHT_OPEN, 100, volume=3), trade(at(9, 0), 110, volume=3)]
    played = Play(TX, VolumeBars(size=10, count=9), trades=trades, late=[])
    assert list(played.series.bars) == [
        Bar(at(13, 45), DAY, 100, 110, 100, 110, volume=6)
    ]


# ---- 放進開始之前的 K ----


def test_append_rejects_bars_out_of_order():
    def series(kind: Bars) -> BarSeries:
        return BarSeries(SimulatedClock(), TX, kind, on_bar=lambda is_new: None)

    first, second = (Bar(at(9, m), DAY, 1, 1, 1, 1, volume=1) for m in (0, 5))
    time_bars = series(TimeBars("m5", count=9))
    time_bars.append(second)
    for bar in (first, second):
        with pytest.raises(ValueError, match="came after"):
            time_bars.append(bar)

    volume_bars = series(VolumeBars(size=1, count=9))
    volume_bars.append(second)
    volume_bars.append(second)  # 同一秒可以收好幾根
    with pytest.raises(ValueError, match="came after"):
        volume_bars.append(first)
