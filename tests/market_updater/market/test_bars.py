"""逐筆合成 1 分 K：標籤、開高低收、不在時段裡的報錯。"""

from datetime import date, datetime, timedelta

import pytest
from market.bars import ticks_to_bars
from storage.records import Bar, Tick

from engine.data_series.bars.period import Period
from tests.engine.samples import TX

DAY = date(2026, 7, 7)
SECTIONS = TX.sections_on(DAY)


def tick(text: str, price: float = 100, volume: float = 1) -> Tick:
    dt = datetime.strptime(f"2026-{text}", "%Y-%m-%d %H:%M:%S")
    return Tick(dt.date(), dt.time(), price, volume)


def label(bar: Bar) -> str:
    return f"{datetime.combine(bar.date, bar.time):%m-%d %H:%M:%S}"


@pytest.mark.parametrize(
    "traded, closes",
    [
        ("07-07 08:45:00", "07-07 08:46:00"),
        ("07-07 08:45:59", "07-07 08:46:00"),
        ("07-07 08:46:00", "07-07 08:47:00"),
        ("07-06 23:59:30", "07-07 00:00:00"),
        ("07-07 05:00:00", "07-07 05:00:00"),  # 收盤那一刻併進最後一根
        ("07-07 13:45:00", "07-07 13:45:00"),
    ],
)
def test_label_is_the_closing_time(traded, closes):
    [bar] = ticks_to_bars([tick(traded)], DAY, 60, SECTIONS)
    assert label(bar) == closes
    assert bar.trading_date == DAY


def test_labels_follow_the_same_rule_as_the_engine():
    """檔案裡的 1 分 K 和引擎自己合的，同一筆成交要在同一根。"""
    m1 = Period.parse("m1")
    for section in SECTIONS:
        dt = section.opens_at
        while dt <= section.closes_at:
            [bar] = ticks_to_bars([Tick(dt.date(), dt.time(), 1, 1)], DAY, 60, SECTIONS)
            _, end = m1.window(dt, SECTIONS)
            assert datetime.combine(bar.date, bar.time) == end
            dt += timedelta(seconds=97)


def test_open_high_low_close_volume():
    ticks = [
        tick("07-07 09:00:00", 100, 2),
        tick("07-07 09:00:10", 103, 1),
        tick("07-07 09:00:20", 98, 3),
        tick("07-07 09:00:59", 101, 4),
        tick("07-07 09:02:00", 105, 5),  # 09:01 那一分鐘沒有成交，就沒有那一根
    ]
    first, second = ticks_to_bars(ticks, DAY, 60, SECTIONS)
    assert first[2:7] == (100, 103, 98, 101, 10)
    assert second[2:7] == (105, 105, 105, 105, 5)
    assert label(second) == "07-07 09:03:00"


@pytest.mark.parametrize("traded", ["07-07 08:44:59", "07-07 13:45:01"])
def test_trade_outside_the_sections_raises(traded):
    with pytest.raises(ValueError, match="not in any section of 2026-07-07"):
        ticks_to_bars([tick(traded)], DAY, 60, SECTIONS)


@pytest.mark.parametrize("seconds", [0, -60, 45, 120])
def test_seconds_must_divide_a_minute(seconds):
    with pytest.raises(ValueError, match="divide 60"):
        ticks_to_bars([], DAY, seconds, SECTIONS)
