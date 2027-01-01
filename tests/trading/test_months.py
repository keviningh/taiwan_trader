"""一段期間切成每個合約各跑哪幾天。"""

from datetime import date, timedelta

import pytest
from runners.months import split_months

from common.rollover import Rollover, RolloverSchedule
from common.symbol import Symbol
from tests.samples import CALENDAR

JUL, AUG, SEP = (Symbol("TAIFEX", "TX", m) for m in ("202607", "202608", "202609"))
SCHEDULE = RolloverSchedule(
    [
        Rollover(date(2026, 7, 16), JUL, AUG, date(2026, 7, 15), None, None),
        Rollover(date(2026, 8, 20), AUG, SEP, date(2026, 8, 19), None, None),
    ],
    through=date(2026, 9, 30),
)


class FakeReader:
    def __init__(self, days: dict[Symbol, list[date]]) -> None:
        self._days = {str(symbol): days for symbol, days in days.items()}

    def days(self, symbol: str) -> list[date]:
        return self._days.get(symbol, [])


def trading_days(first: date, last: date) -> list[date]:
    return CALENDAR.trading_days(first, last)


# 每個合約的檔案都比它當主要合約的期間長，像真的資料那樣
READER = FakeReader(
    {
        JUL: trading_days(date(2026, 7, 1), date(2026, 7, 15)),
        AUG: trading_days(date(2026, 7, 1), date(2026, 8, 19)),
        SEP: trading_days(date(2026, 7, 20), date(2026, 8, 25)),
    }
)


def split(first_day: date | None, last_day: date | None) -> dict:
    return split_months(SCHEDULE, CALENDAR, READER, first_day, last_day)


def test_each_contract_runs_while_it_is_the_main_one():
    everything = split(None, None)
    assert everything == {
        "TAIFEX.TX.202607": (date(2026, 7, 1), date(2026, 7, 15)),
        "TAIFEX.TX.202608": (date(2026, 7, 16), date(2026, 8, 19)),
        "TAIFEX.TX.202609": (date(2026, 8, 20), date(2026, 8, 25)),
    }
    assert list(everything) == sorted(everything)


def test_days_in_between():
    """07-10 停市，11、12 是週末：從下一個交易日開始。"""
    assert split(date(2026, 7, 10), date(2026, 7, 16)) == {
        "TAIFEX.TX.202607": (date(2026, 7, 13), date(2026, 7, 15)),
        "TAIFEX.TX.202608": (date(2026, 7, 16), date(2026, 7, 16)),
    }


def test_days_beyond_the_data_are_cut_with_a_notice(capsys):
    parts = split(date(2026, 8, 24), date(2026, 9, 1))
    assert parts == {"TAIFEX.TX.202609": (date(2026, 8, 24), date(2026, 8, 25))}
    assert "data covers 2026-07-01 to 2026-08-25" in capsys.readouterr().out


def test_missing_day_in_the_middle_raises():
    """07-20 只有 9 月合約有資料，那時候主要合約是 8 月的。"""
    hole = date(2026, 7, 20)
    days = READER.days(str(AUG))
    reader = FakeReader({AUG: [d for d in days if d != hole], SEP: [hole]})
    first, last = hole - timedelta(days=3), hole + timedelta(days=3)
    with pytest.raises(ValueError, match="no data for 1 trading days, from 2026-07-20"):
        split_months(SCHEDULE, CALENDAR, reader, first, last)


def test_nothing_to_run_raises():
    with pytest.raises(ValueError, match="no data for TAIFEX.TX.202607 or any later"):
        split_months(SCHEDULE, CALENDAR, FakeReader({}), None, None)
    with pytest.raises(ValueError, match="no trading day with data"):
        split(date(2026, 9, 1), date(2026, 9, 2))
