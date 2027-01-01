"""一筆成交屬於哪一根時間 K，從幾點到幾點。"""

from datetime import date, datetime

import pytest

from engine.data_series.bars.period import Period
from tests.engine.samples import TX

SECTIONS = TX.sections_on(date(2026, 7, 7))
EXPIRY_SECTIONS = TX.sections_on(date(2026, 8, 19))  # 日盤 13:30 收


def at(text: str) -> datetime:
    return datetime.strptime(f"2026-{text}", "%Y-%m-%d %H:%M:%S")


@pytest.mark.parametrize(
    "period, dt, start, end",
    [
        ("m5", "07-07 08:45:00", "07-07 08:45:00", "07-07 08:50:00"),
        ("m5", "07-07 08:49:59", "07-07 08:45:00", "07-07 08:50:00"),
        ("m5", "07-07 08:50:00", "07-07 08:50:00", "07-07 08:55:00"),
        ("m5", "07-06 23:59:59", "07-06 23:55:00", "07-07 00:00:00"),
        ("m5", "07-07 13:45:00", "07-07 13:40:00", "07-07 13:45:00"),  # 收盤那一刻
        ("m60", "07-07 09:00:00", "07-07 08:45:00", "07-07 09:45:00"),  # 從開盤起算
        ("m7", "07-07 13:44:00", "07-07 13:39:00", "07-07 13:45:00"),  # 截在收盤
        ("day", "07-06 15:00:00", "07-06 15:00:00", "07-07 13:45:00"),
        ("day", "07-07 13:45:00", "07-06 15:00:00", "07-07 13:45:00"),
    ],
)
def test_window(period, dt, start, end):
    assert Period.parse(period).window(at(dt), SECTIONS) == (at(start), at(end))


def test_last_window_follows_the_early_close_on_expiry():
    window = Period.parse("m60").window(at("08-19 13:30:00"), EXPIRY_SECTIONS)
    assert window == (at("08-19 12:45:00"), at("08-19 13:30:00"))


@pytest.mark.parametrize("period", ["m5", "day"])
def test_time_between_sections_raises(period):
    with pytest.raises(ValueError, match="not in any section"):
        Period.parse(period).window(at("07-07 06:00:00"), SECTIONS)


@pytest.mark.parametrize("text", ["m0", "m", "h1", "5", "week", "month"])
def test_unknown_period_raises(text):
    with pytest.raises(ValueError, match="period"):
        Period.parse(text)
