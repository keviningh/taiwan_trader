"""標的代號：拆成三段、換成期交所自己的寫法。"""

from datetime import date

import pytest

from common.symbol import Symbol


def test_parse_and_back():
    symbol = Symbol.parse("TAIFEX.TX.202608")
    assert symbol == Symbol(exchange="TAIFEX", product="TX", code="202608")
    assert str(symbol) == "TAIFEX.TX.202608"
    assert symbol.product_key == "TAIFEX.TX"


@pytest.mark.parametrize("text", ["2330", "TWSE.2330", "TWSE.STK.", "A.B.C.D", ""])
def test_bad_format_raises(text):
    with pytest.raises(ValueError, match="EXCHANGE.PRODUCT.CODE"):
        Symbol.parse(text)


def test_future_month_and_code():
    symbol = Symbol.parse("TAIFEX.TX.202608")
    assert symbol.future_month == date(2026, 8, 1)
    assert symbol.future_code == "TX202608"


@pytest.mark.parametrize("text", ["TWSE.STK.2330", "TWSE.ETF.00631L"])
def test_only_a_specific_month_has_a_future_month(text):
    with pytest.raises(ValueError, match="not a future of a specific month"):
        _ = Symbol.parse(text).future_month
