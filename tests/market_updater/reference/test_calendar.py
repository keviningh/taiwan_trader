"""日曆：休市日表、實際交易日，合起來才知道哪天是臨時停市、核對到哪天。"""

from datetime import date, timedelta
from pathlib import Path

import pytest
from reference import calendar
from reference.calendar import Calendars

from common.calendar import parse_calendar, read_calendars, read_confirmed

TODAY = date(2026, 7, 14)
TYPHOON = date(2026, 7, 10)
NEW_YEAR = date(2026, 1, 1)


class FakeServer:
    """`closed` 是沒有開市的平日（休市日表有沒有寫都算），`traded_through` 是最新的成交資訊。"""

    def __init__(
        self,
        holidays: dict[date, str],
        closed: set[date],
        traded_through: date,
    ) -> None:
        self.holidays = holidays
        self.closed = closed
        self.traded_through = traded_through
        self.extra: set[date] = set()  # 週末開市
        self.broken: set[date] = set()  # 這幾個月抓不到
        self.years: list[int] = []  # 抓過哪幾年的休市日表
        self.months: list[date] = []  # 抓過哪幾個月的成交資訊

    def fetch_holiday_schedule(self, year: int) -> dict[date, str]:
        self.years.append(year)
        if year == TODAY.year + 1:
            return {}  # 明年的還沒公布
        days = {d: name for d, name in self.holidays.items() if d.year == year}
        return days or {date(year, 1, 1): "元旦"}

    def fetch_trading_days(self, month: date) -> list[date]:
        self.months.append(month)
        if month in self.broken:
            raise ConnectionError("no answer")
        days = [month + timedelta(days=i) for i in range(31)]
        return [
            d
            for d in days
            if d.month == month.month
            and d <= self.traded_through
            and (d in self.extra or (d.weekday() < 5 and d not in self.closed))
        ]


def server() -> FakeServer:
    """元旦休市，07-10 颱風，資料到昨天。"""
    return FakeServer(
        holidays={NEW_YEAR: "元旦"},
        closed={NEW_YEAR, TYPHOON},
        traded_through=date(2026, 7, 13),
    )


@pytest.fixture
def folder(tmp_path: Path, set_today) -> Path:
    """已經核對到 2025 年底的日曆。"""
    set_today(calendar, TODAY)
    entry = {
        "weekdays": ["monday", "tuesday", "wednesday", "thursday", "friday"],
        "start": "20250101",
        "scheduled_through": "20251231",
        "holidays": {"20250101": "元旦"},
        "closures": {},
    }
    Calendars(tmp_path, {}, {})._write("calendar.json", {"TAIWAN": entry})
    Calendars(tmp_path, {}, {})._write(
        "calendar_confirmed.json", {"TAIWAN": "20251231"}
    )
    return tmp_path


def updated(folder: Path, fake: FakeServer) -> tuple[dict, date]:
    """更新一次，從檔案重讀：（日曆的內容, 核對到哪天）。"""
    Calendars.load(folder).update("TAIWAN", fake)
    entry = parse_calendar(read_calendars(folder)["TAIWAN"])
    return entry, read_confirmed(folder)["TAIWAN"]


def test_closed_weekday_not_in_the_schedule_is_a_closure(folder):
    fake = server()
    entry, confirmed = updated(folder, fake)
    assert fake.months[0] == date(2026, 1, 1)
    assert entry["closures"] == {TYPHOON: "臨時停市"}
    assert entry["holidays"][NEW_YEAR] == "元旦"
    assert entry["scheduled_through"] == date(2026, 12, 31)
    assert confirmed == date(2026, 7, 13)


def test_second_update_changes_nothing_and_fetches_this_month_only(folder):
    assert Calendars.load(folder).update("TAIWAN", server()) is True
    fake = server()
    assert Calendars.load(folder).update("TAIWAN", fake) is False
    assert fake.months == [date(2026, 7, 1)]
    assert fake.years == [2026, 2027]


def test_closure_on_the_last_day_of_a_month(folder):
    fake = server()
    last = date(2026, 3, 31)
    fake.closed.add(last)
    entry, _ = updated(folder, fake)
    assert set(entry["closures"]) == {last, TYPHOON}


def test_starts_from_scratch_without_any_file(tmp_path, set_today):
    set_today(calendar, TODAY)
    fake = server()
    fake.closed |= {date(y, 1, 1) for y in range(2021, 2026)}
    entry, _ = updated(tmp_path / "reference", fake)
    assert entry["start"] == fake.months[0] == date(2021, 1, 1)
    assert entry["closures"] == {TYPHOON: "臨時停市"}


def test_closure_announced_later_becomes_a_holiday(folder):
    updated(folder, server())
    fake = server()
    fake.holidays[TYPHOON] = "補公告"
    entry, _ = updated(folder, fake)
    assert entry["closures"] == {}
    assert entry["holidays"][TYPHOON] == "補公告"


@pytest.mark.parametrize(
    "day", [date(2026, 7, 13), date(2026, 7, 11)], ids=["it traded", "a weekend"]
)
def test_listed_holidays_that_are_not_kept(folder, day):
    fake = server()
    fake.holidays[day] = "不用記"
    entry, _ = updated(folder, fake)
    assert day not in entry["holidays"]


@pytest.mark.parametrize("problem", ["no answer", "empty past month", "open weekend"])
def test_confirmation_stops_at_a_month_with_a_problem(folder, problem):
    """三月有問題：前兩個月照記，之後等下次。"""
    fake = server()
    march = date(2026, 3, 1)
    if problem == "no answer":
        fake.broken = {march}
    elif problem == "empty past month":
        fake.closed |= {march + timedelta(days=i) for i in range(31)}
    else:
        fake.extra = {date(2026, 3, 7)}
    entry, confirmed = updated(folder, fake)
    assert confirmed == date(2026, 2, 28)
    assert entry["closures"] == {}
    assert updated(folder, server())[1] == date(2026, 7, 13)


def test_confirmed_day_never_goes_back(folder):
    updated(folder, server())
    fake = server()
    fake.traded_through = date(2026, 7, 9)
    assert updated(folder, fake)[1] == date(2026, 7, 13)


def test_get_gives_the_calendar_that_was_just_updated(folder):
    calendars = Calendars.load(folder)
    calendars.update("TAIWAN", server())
    assert not calendars.get("TAIWAN").is_trading_day(TYPHOON)
    with pytest.raises(KeyError, match="has no US"):
        calendars.get("US")
