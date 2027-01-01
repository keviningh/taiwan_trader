"""換月表：換月日照到期規則，還沒核對的不記，記過的不動。"""

from datetime import date
from pathlib import Path

from reference.rollover import Rollovers

from common.calendar import TradingCalendar
from common.rollover import RolloverSchedule
from tests.samples import CALENDAR_ENTRY, CATALOG

START = date(2026, 7, 1)
AUG_EXPIRY = date(2026, 8, 19)
JUL_ROLL = (date(2026, 7, 16), "TX202607", "TX202608")
AUG_ROLL = (date(2026, 8, 20), "TX202608", "TX202609")


def update(folder: Path, through: date | None) -> bool:
    calendar = TradingCalendar("TAIWAN", CALENDAR_ENTRY, confirmed_through=through)
    return Rollovers.load(folder).update(CATALOG, calendar, ["TX"], START)


def rollovers(folder: Path) -> list[tuple]:
    """從檔案重讀：（換月日, 舊合約, 新合約）。"""
    schedule = RolloverSchedule.load(folder, "TAIFEX", "TX")
    return [
        (r.date, r.from_symbol.future_code, r.to_symbol.future_code)
        for r in schedule.rollovers
    ]


def test_contract_changes_the_day_after_expiry(tmp_path):
    assert update(tmp_path, through=date(2026, 8, 20)) is True
    assert rollovers(tmp_path) == [JUL_ROLL, AUG_ROLL]
    assert update(tmp_path, through=date(2026, 8, 20)) is False  # 都有了


def test_unconfirmed_days_are_not_recorded(tmp_path):
    """到期日可能因為臨時停市往後延，核對過才記。"""
    assert update(tmp_path, through=None) is False
    assert rollovers(tmp_path) == []
    assert update(tmp_path, through=AUG_EXPIRY) is True
    assert rollovers(tmp_path) == [JUL_ROLL]


def test_new_rollovers_are_added_to_the_file(tmp_path):
    update(tmp_path, through=AUG_EXPIRY)
    assert update(tmp_path, through=date(2026, 8, 20)) is True
    assert rollovers(tmp_path) == [JUL_ROLL, AUG_ROLL]
