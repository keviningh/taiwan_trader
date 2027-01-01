"""
測試共用的日曆和商品。數字是測試自己的，不讀 `storage/`：保證金、跳動表改了，測試也不會壞。

2026-07-10（五）是臨時停市；202608 的到期日是 2026-08-19（三）。
"""

from datetime import date

from common.calendar import TradingCalendar, parse_calendar
from common.products import ProductCatalog

CALENDAR_ENTRY = parse_calendar(
    {
        "weekdays": ["monday", "tuesday", "wednesday", "thursday", "friday"],
        "start": "20260101",
        "scheduled_through": "20261231",
        "holidays": {},
        "closures": {"20260710": "臨時停市"},
    }
)
CALENDAR = TradingCalendar(
    "TAIWAN", CALENDAR_ENTRY, confirmed_through=date(2026, 12, 31)
)

CATALOG = ProductCatalog(
    {
        "tick_sizes": {
            "STOCK": [
                {"price_from": 0, "tick": 0.1},
                {"price_from": 100, "tick": 0.5},
                {"price_from": 500, "tick": 1},
                {"price_from": 1000, "tick": 5},
            ],
            "FUTURES": [{"price_from": 0, "tick": 1}],
        },
        "sessions": {
            "STOCK": {"sections": [{"name": "day", "open": "09:00", "close": "13:30"}]},
            "FUTURES": {
                "sections": [
                    {"name": "night", "open": "15:00", "close": "05:00"},
                    {"name": "day", "open": "08:45", "close": "13:45"},
                ]
            },
        },
        "expiry_rules": {
            "MONTHLY": {
                "weekday": "wednesday",
                "nth_in_month": 3,
                "last_trading_day_sections": {"day": {"close": "13:30"}},
            }
        },
        "tax_rates": {
            "STOCK": {"buy": 0.0, "sell": 0.003, "sell_daytrade": 0.0015},
            "FUTURES": {"buy": 0.00002, "sell": 0.00002},
        },
        "max_order_qty": {
            "STOCK": {"day": {"market": 499000, "limit": 499000}},
            "FUTURES": {
                "night": {"market": 5, "limit": 100},
                "day": {"market": 10, "limit": 100},
            },
        },
        "exchanges": {
            "TWSE": {
                "timezone": "Asia/Taipei",
                "currency": "TWD",
                "calendar": "TAIWAN",
                "products": {
                    "STK": {
                        "name": "股票",
                        "security_type": "stock",
                        "multiplier": 1,
                        "tick_sizes": "STOCK",
                        "session": "STOCK",
                        "tax_rates": "STOCK",
                        "max_order_qty": "STOCK",
                    }
                },
            },
            "TAIFEX": {
                "timezone": "Asia/Taipei",
                "currency": "TWD",
                "calendar": "TAIWAN",
                "products": {
                    "TX": {
                        "name": "臺股期貨",
                        "security_type": "future",
                        "multiplier": 200,
                        "tick_sizes": "FUTURES",
                        "session": "FUTURES",
                        "tax_rates": "FUTURES",
                        "expiry_rule": "MONTHLY",
                        "initial_margin": 100_000,
                        "max_order_qty": "FUTURES",
                    }
                },
            },
        },
    }
)
