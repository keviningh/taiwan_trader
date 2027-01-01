"""進 git 的那幾份 `storage/reference/` 讀得進來、彼此對得上。這裡是唯一讀真的檔案的測試。"""

from datetime import date
from pathlib import Path

from common.calendar import TradingCalendar
from common.contracts import ContractRules
from common.products import ProductCatalog
from common.rollover import parse_rollovers, read_rollovers
from engine.reference.fees import FeePlans

REFERENCE = Path(__file__).resolve().parents[2] / "storage" / "reference"
CATALOG = ProductCatalog.load(REFERENCE)


def test_every_product_has_a_calendar_and_fees():
    plans = FeePlans.load(REFERENCE)
    for spec in CATALOG.all():
        TradingCalendar.load(REFERENCE, spec.calendar_name)
        plans.fees("TW_RETAIL", spec)


def test_rollovers_follow_the_expiry_rule():
    """換月日是到期後的第一個交易日，一個合約接一個。"""
    for key, raw in read_rollovers(REFERENCE).items():
        spec = CATALOG.get(*key.split("."))
        calendar = TradingCalendar.load(REFERENCE, spec.calendar_name)
        rules = ContractRules(spec, calendar)
        rollovers = parse_rollovers(key, raw)
        for r in rollovers:
            expiry: date = rules.expiry_date(r.from_symbol.future_month)
            assert r.date == calendar.next_trading_day(expiry)
        for before, after in zip(rollovers, rollovers[1:]):
            assert before.to_symbol == after.from_symbol
