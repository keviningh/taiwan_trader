"""
交易日曆：哪天開市、某個時間點屬於哪個交易日（夜盤、週末、連假、臨時停市）、超出範圍就報錯。
"""

import json
from datetime import date, datetime, time

import pytest
from common.calendar import TradingCalendar, dump_calendar, parse_calendar

RAW = {
    "weekdays": ["monday", "tuesday", "wednesday", "thursday", "friday"],
    "start": "20260701",
    "scheduled_through": "20261231",
    "holidays": {"20261009": "國慶日"},  # 週五
    "closures": {"20260710": "臨時停市"},  # 週五，颱風
}
CAL = TradingCalendar(
    "TAIWAN", parse_calendar(RAW), confirmed_through=date(2026, 10, 9)
)

FUTURES_DAY_BOUNDARY = time(15, 0)  # 期貨：夜盤開盤之後算隔天
STOCK_DAY_BOUNDARY = time(0)  # 股票：交易日就是日曆日


# ---------------------------------------------------------------- 哪天開市


def test_weekends_holidays_and_closures_are_closed():
    assert CAL.is_trading_day(date(2026, 7, 6))  # 週一
    assert not CAL.is_trading_day(date(2026, 7, 11))  # 週六
    assert not CAL.is_trading_day(date(2026, 10, 9))  # 國慶日
    assert not CAL.is_trading_day(date(2026, 7, 10))  # 颱風
    assert CAL.closed_days == {date(2026, 10, 9), date(2026, 7, 10)}  # 週末不在這裡


def test_next_and_previous_trading_day_skip_closed_days():
    assert CAL.next_trading_day(date(2026, 7, 9)) == date(
        2026, 7, 13
    )  # 週四 -> 跳過颱風、週末
    assert CAL.previous_trading_day(date(2026, 10, 12)) == date(
        2026, 10, 8
    )  # 週一 -> 跳過週末、國慶日


@pytest.mark.parametrize("d", [date(2026, 6, 30), date(2027, 1, 1)])
def test_dates_outside_the_calendar_raise(d):
    """日曆涵蓋的範圍之外不知道有沒有開市：報錯，不猜。"""
    with pytest.raises(ValueError, match="is outside the calendar"):
        CAL.is_trading_day(d)


# ---------------------------------------------------------------- 時間點屬於哪個交易日


@pytest.mark.parametrize(
    "dt, expected",
    [
        (datetime(2026, 7, 6, 9, 0), date(2026, 7, 6)),  # 日盤：當天
        (datetime(2026, 7, 6, 14, 59), date(2026, 7, 6)),  # 分界之前：當天
        (datetime(2026, 7, 6, 15, 0), date(2026, 7, 7)),  # 剛好在分界（含）：隔天
        (datetime(2026, 7, 7, 3, 0), date(2026, 7, 7)),  # 夜盤過午夜：日期已經是隔天
        (datetime(2026, 7, 7, 5, 0), date(2026, 7, 7)),  # 夜盤收盤那一刻
    ],
)
def test_night_session_belongs_to_the_next_trading_day(dt, expected):
    assert CAL.trading_date(dt, FUTURES_DAY_BOUNDARY) == expected


@pytest.mark.parametrize(
    "dt, expected",
    [
        (datetime(2026, 7, 3, 15, 0), date(2026, 7, 6)),  # 週五夜盤 -> 週六 -> 下週一
        (
            datetime(2026, 7, 4, 3, 0),
            date(2026, 7, 6),
        ),  # 週六凌晨（週五夜盤的後半）-> 下週一
        (
            datetime(2026, 10, 8, 15, 0),
            date(2026, 10, 12),
        ),  # 國慶日前的夜盤 -> 連假後第一天
        (datetime(2026, 10, 9, 3, 0), date(2026, 10, 12)),
        (datetime(2026, 7, 9, 15, 0), date(2026, 7, 13)),  # 颱風停市前的夜盤 -> 下週一
    ],
)
def test_night_session_before_closed_days_rolls_forward(dt, expected):
    assert CAL.trading_date(dt, FUTURES_DAY_BOUNDARY) == expected


def test_same_day_session_uses_the_calendar_day():
    """分界 00:00（股票）：交易日就是日曆日，15:00 也不會算到隔天。"""
    assert CAL.trading_date(datetime(2026, 7, 6, 15, 0), STOCK_DAY_BOUNDARY) == date(
        2026, 7, 6
    )


def test_trading_date_outside_the_calendar_raises():
    """日曆不夠長時報錯，不把休市日表以外的日子當成交易日往後推。"""
    with pytest.raises(ValueError, match="is outside the calendar"):
        CAL.trading_date(
            datetime(2026, 12, 31, 15, 0), FUTURES_DAY_BOUNDARY
        )  # 隔天 2027-01-01 超出


# ---------------------------------------------------------------- 格式


def test_parse_and_dump_round_trip():
    assert dump_calendar(parse_calendar(RAW)) == RAW


def test_weekdays_are_names():
    """讀進來是 date.weekday()（週一 = 0），寫回去是名稱；不認得的名稱讀檔就擋。"""
    assert CAL.weekdays == frozenset({0, 1, 2, 3, 4})
    with pytest.raises(ValueError, match="unknown weekday 1"):
        parse_calendar({**RAW, "weekdays": [1, 2, 3, 4, 5]})


def test_seven_day_calendar_trades_on_weekends():
    """7×24 的市場：七天都寫上，週末就是交易日。"""
    every_day = [
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
    ]
    cal = TradingCalendar(
        "CRYPTO", parse_calendar({**RAW, "weekdays": every_day}), confirmed_through=None
    )
    assert cal.is_trading_day(date(2026, 7, 11))  # 週六
    assert cal.next_trading_day(date(2026, 7, 10)) == date(2026, 7, 11)


def test_load_picks_the_market(tmp_path):
    (tmp_path / "calendar.json").write_text(
        json.dumps({"TAIWAN": RAW}), encoding="utf-8"
    )
    (tmp_path / "calendar_confirmed.json").write_text(
        '{"TAIWAN": "20261009"}', encoding="utf-8"
    )
    cal = TradingCalendar.load(tmp_path, "TAIWAN")
    assert (cal.name, cal.confirmed_through) == ("TAIWAN", date(2026, 10, 9))
    with pytest.raises(KeyError, match="calendar.json has no CRYPTO"):
        TradingCalendar.load(tmp_path, "CRYPTO")
