"""換月排程：換月日照到期規則，還沒核對的不記；結算價抓不到先空著。"""

from datetime import date
from pathlib import Path

from reference.rollover import Rollovers

from common.calendar import TradingCalendar
from common.rollover import RolloverSchedule
from tests.samples import CALENDAR_ENTRY, CATALOG

START = date(2026, 7, 1)
JUL, AUG, SEP = (date(2026, m, 1) for m in (7, 8, 9))
JUL_EXPIRY, AUG_EXPIRY = date(2026, 7, 15), date(2026, 8, 19)
JUL_ROLL, AUG_ROLL = date(2026, 7, 16), date(2026, 8, 20)


class FakeServer:
    """到期合約當天的每日結算價是 0，要用最後結算價。"""

    def __init__(self, is_up: bool) -> None:
        self.is_up = is_up
        self.final_days = {JUL: JUL_EXPIRY, AUG: AUG_EXPIRY}

    def fetch_futures_settlements(self, product: str, day: date) -> dict:
        if not self.is_up:
            raise ConnectionError("no answer")
        return {
            JUL_EXPIRY: {JUL: 0.0, AUG: 110.0},
            AUG_EXPIRY: {AUG: 0.0, SEP: 180.0},
        }[day]

    def fetch_final_settlements(self, product: str, year: int) -> dict:
        prices = {JUL: 100.0, AUG: 200.0}
        return {m: (day, prices[m]) for m, day in self.final_days.items()}


def update(folder: Path, server: FakeServer, through: date | None) -> bool:
    calendar = TradingCalendar("TAIWAN", CALENDAR_ENTRY, confirmed_through=through)
    return Rollovers.load(folder).update(server, CATALOG, calendar, ["TX"], START)


def rollovers(folder: Path) -> list[tuple]:
    """從檔案重讀：（換月日, 舊合約, 新合約, 兩個結算價）。"""
    schedule = RolloverSchedule.load(folder, "TAIFEX", "TX", through=AUG_ROLL)
    return [
        (
            r.date,
            r.from_symbol.future_code,
            r.to_symbol.future_code,
            r.old_settle,
            r.new_settle,
        )
        for r in schedule.rollovers
    ]


JUL_DONE = (JUL_ROLL, "TX202607", "TX202608", 100.0, 110.0)
AUG_DONE = (AUG_ROLL, "TX202608", "TX202609", 200.0, 180.0)


def test_contract_changes_the_day_after_expiry(tmp_path):
    assert update(tmp_path, FakeServer(is_up=True), AUG_ROLL) is True
    assert rollovers(tmp_path) == [JUL_DONE, AUG_DONE]
    assert update(tmp_path, FakeServer(is_up=False), AUG_ROLL) is False  # 都齊了


def test_unconfirmed_days_are_not_recorded(tmp_path):
    """到期日可能因為臨時停市往後延，核對過才記。"""
    assert update(tmp_path, FakeServer(is_up=True), None) is False
    update(tmp_path, FakeServer(is_up=True), AUG_EXPIRY)
    assert rollovers(tmp_path) == [JUL_DONE]


def test_missing_prices_are_filled_later(tmp_path):
    assert update(tmp_path, FakeServer(is_up=False), JUL_ROLL) is True
    assert rollovers(tmp_path) == [(JUL_ROLL, "TX202607", "TX202608", None, None)]
    assert update(tmp_path, FakeServer(is_up=True), JUL_ROLL) is True
    assert rollovers(tmp_path) == [JUL_DONE]


def test_final_price_of_another_day_is_not_used(tmp_path):
    server = FakeServer(is_up=True)
    server.final_days[JUL] = date(2026, 7, 14)
    update(tmp_path, server, JUL_ROLL)
    assert rollovers(tmp_path) == [(JUL_ROLL, "TX202607", "TX202608", None, None)]
