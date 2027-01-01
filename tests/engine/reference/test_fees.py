"""一筆成交的手續費和稅。"""

import pytest

from engine.reference.fees import Commission, FeePlans, Fees
from tests.engine.samples import STOCK, TX


def test_commission_per_contract_ignores_the_price():
    fees = Fees(Commission(50, by_volume=True), TX.spec)
    assert fees.commission(price=20_000, qty=3) == 150
    assert fees.commission(price=40_000, qty=3) == 150


def test_commission_as_a_rate_of_the_turnover():
    fees = Fees(Commission(0.001, by_volume=False), TX.spec)
    assert fees.commission(price=20_000, qty=3) == pytest.approx(
        20_000 * 200 * 3 * 0.001
    )


@pytest.mark.parametrize(
    "signed_qty, daytrade, rate",
    [
        (1000, False, 0.0),
        (1000, True, 0.0),
        (-1000, False, 0.003),
        (-1000, True, 0.0015),
    ],
)
def test_stock_tax_depends_on_the_side_and_daytrade(signed_qty, daytrade, rate):
    fees = Fees(Commission(0, by_volume=True), STOCK.spec)
    assert fees.tax(500.0, signed_qty, daytrade) == pytest.approx(500 * 1000 * rate)


def test_futures_tax_is_the_same_both_ways():
    fees = Fees(Commission(0, by_volume=True), TX.spec)
    for signed_qty in (2, -2):
        for daytrade in (True, False):
            tax = fees.tax(20_000, signed_qty, daytrade)
            assert tax == pytest.approx(20_000 * 200 * 2 * 0.00002)


def test_unknown_plan_or_product_says_which():
    plans = FeePlans(
        {"RETAIL": {"TAIFEX.TX": {"commission": 50, "commission_by_volume": True}}}
    )
    assert plans.fees("RETAIL", TX.spec).commission(price=1, qty=1) == 50
    with pytest.raises(KeyError, match="no fee plan VIP"):
        plans.fees("VIP", TX.spec)
    with pytest.raises(KeyError, match="RETAIL has no TWSE.STK"):
        plans.fees("RETAIL", STOCK.spec)
