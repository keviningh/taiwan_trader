"""
期貨合約怎麼到期（`common/contracts.py`）：每個月第 n 個星期幾、遇休市順延、某天的近月。
"""

from datetime import date

import pytest
from common.calendar import TradingCalendar, parse_calendar
from common.contracts import ContractRules, add_months
from common.products import ProductCatalog
from common.symbol import Symbol

CAL = TradingCalendar(
    "TAIWAN",
    parse_calendar(
        {
            "weekdays": ["monday", "tuesday", "wednesday", "thursday", "friday"],
            "start": "20260101",
            "scheduled_through": "20261231",
            "holidays": {"20260916": "假的休市日"},  # 9 月的第三個星期三
            "closures": {},
        }
    ),
    confirmed_through=date(2026, 12, 31),
)
CATALOG = ProductCatalog(
    {
        "tick_sizes": {"T": [{"price_from": 0, "tick": 1}]},
        "sessions": {
            "S": {"sections": [{"name": "day", "open": "08:45", "close": "13:45"}]}
        },
        "tax_rates": {"X": {"buy": 0, "sell": 0}},
        "expiry_rules": {"MONTHLY": {"weekday": "wednesday", "nth_in_month": 3}},
        "exchanges": {
            "TAIFEX": {
                "timezone": "Asia/Taipei",
                "currency": "TWD",
                "calendar": "TAIWAN",
                "products": {
                    "TX": {
                        "name": "臺股期貨",
                        "security_type": "future",
                        "multiplier": 200,
                        "tick_sizes": "T",
                        "session": "S",
                        "tax_rates": "X",
                        "expiry_rule": "MONTHLY",
                        "initial_margin": 1,
                    },
                    "SPOT": {
                        "name": "不會到期的",
                        "security_type": "stock",
                        "multiplier": 1,
                        "tick_sizes": "T",
                        "session": "S",
                        "tax_rates": "X",
                    },
                },
            }
        },
    }
)
TX = CATALOG.get("TAIFEX", "TX")
RULES = ContractRules(TX, CAL)


@pytest.mark.parametrize(
    "month, expiry",
    [
        (date(2026, 7, 1), date(2026, 7, 15)),
        (date(2026, 8, 1), date(2026, 8, 19)),
        (
            date(2026, 4, 1),
            date(2026, 4, 15),
        ),  # 1 號就是星期三：第三個是 15 號，不是 22 號
        (date(2026, 9, 1), date(2026, 9, 17)),  # 第三個星期三休市：順延到下一個交易日
    ],
)
def test_expiry_is_the_nth_weekday_rolled_forward(month, expiry):
    assert RULES.expiry_date(month) == expiry


@pytest.mark.parametrize(
    "day, front",
    [
        (date(2026, 8, 19), date(2026, 8, 1)),  # 到期日當天還是這個月
        (date(2026, 8, 20), date(2026, 9, 1)),
        (date(2026, 9, 17), date(2026, 9, 1)),  # 順延過的到期日
        (date(2026, 9, 18), date(2026, 10, 1)),
    ],
)
def test_front_month_is_the_earliest_not_yet_expired(day, front):
    assert RULES.front_month(day) == front


def test_symbol_and_month_arithmetic():
    assert RULES.symbol(date(2026, 11, 1)) == Symbol("TAIFEX", "TX", "202611")
    assert add_months(date(2026, 12, 1), 1) == date(2027, 1, 1)
    assert add_months(date(2026, 1, 1), -1) == date(2025, 12, 1)


def test_rules_check_they_belong_to_the_product():
    with pytest.raises(ValueError, match="CRYPTO"):
        ContractRules(
            TX,
            TradingCalendar(
                "CRYPTO", parse_calendar(dict(_raw())), confirmed_through=None
            ),
        )
    with pytest.raises(ValueError, match="has no expiry rule"):
        ContractRules(CATALOG.get("TAIFEX", "SPOT"), CAL)


def _raw():
    return {
        "weekdays": ["monday"],
        "start": "20260101",
        "scheduled_through": "20261231",
        "holidays": {},
        "closures": {},
    }
