"""某一檔在某個交易日，每一節實際幾點開、幾點收。"""

from datetime import date, datetime

import pytest

from common.calendar import TradingCalendar, parse_calendar
from common.sessions import DatedSection, ProductSessions
from common.symbol import Symbol
from tests.samples import CALENDAR, CATALOG

TX = CATALOG.get("TAIFEX", "TX")
AUG, SEP = Symbol("TAIFEX", "TX", "202608"), Symbol("TAIFEX", "TX", "202609")
TSMC = Symbol("TWSE", "STK", "2330")
FUTURES = ProductSessions(TX, CALENDAR)
STOCKS = ProductSessions(CATALOG.get("TWSE", "STK"), CALENDAR)


def test_night_section_opens_on_the_previous_trading_day():
    assert FUTURES.sections_on(AUG, date(2026, 7, 7)) == [
        DatedSection("night", datetime(2026, 7, 6, 15), datetime(2026, 7, 7, 5)),
        DatedSection("day", datetime(2026, 7, 7, 8, 45), datetime(2026, 7, 7, 13, 45)),
    ]


@pytest.mark.parametrize(
    "day, opens_at, closes_at",
    [
        # 週一的夜盤是週五晚上，收在週六凌晨
        (date(2026, 7, 6), datetime(2026, 7, 3, 15), datetime(2026, 7, 4, 5)),
        # 週五臨時停市：週一的夜盤是週四晚上
        (date(2026, 7, 13), datetime(2026, 7, 9, 15), datetime(2026, 7, 10, 5)),
    ],
)
def test_night_section_before_closed_days(day, opens_at, closes_at):
    assert FUTURES.sections_on(AUG, day)[0] == DatedSection(
        "night", opens_at, closes_at
    )


def test_only_the_expiring_contract_closes_early():
    expiry = date(2026, 8, 19)
    night, day = FUTURES.sections_on(AUG, expiry)
    assert day.closes_at == datetime(2026, 8, 19, 13, 30)
    assert night.closes_at == datetime(2026, 8, 19, 5)
    _, next_month = FUTURES.sections_on(SEP, expiry)
    assert next_month.closes_at == datetime(2026, 8, 19, 13, 45)


def test_expiry_close():
    assert FUTURES.expiry_close(AUG) == datetime(2026, 8, 19, 13, 30)
    assert STOCKS.expiry_close(TSMC) is None


def test_stock_has_one_section_on_the_day_itself():
    assert STOCKS.sections_on(TSMC, date(2026, 7, 7)) == [
        DatedSection("day", datetime(2026, 7, 7, 9), datetime(2026, 7, 7, 13, 30))
    ]


@pytest.mark.parametrize(
    "symbol, day, match",
    [
        (AUG, date(2026, 7, 10), "not a trading day"),
        (AUG, date(2026, 8, 20), "expired on 2026-08-19"),
        (TSMC, date(2026, 7, 7), "does not belong to TAIFEX.TX"),
    ],
)
def test_days_without_a_session_raise(symbol, day, match):
    with pytest.raises(ValueError, match=match):
        FUTURES.sections_on(symbol, day)


def test_calendar_must_be_the_one_of_the_product():
    entry = parse_calendar(
        {
            "weekdays": ["monday"],
            "start": "20260101",
            "scheduled_through": "20261231",
            "holidays": {},
            "closures": {},
        }
    )
    with pytest.raises(ValueError, match="uses calendar TAIWAN, got OTHER"):
        ProductSessions(TX, TradingCalendar("OTHER", entry, confirmed_through=None))
