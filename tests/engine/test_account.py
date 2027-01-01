"""帳戶：成交怎麼變成部位、損益、費用。"""

from datetime import date, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

from engine.account import Account
from engine.messages.order.order import Side
from engine.messages.order.report import OrderFilled
from engine.reference.fees import Commission, Fees
from tests.engine.samples import STOCK, TX

BUY, SELL = Side.BUY, Side.SELL
DT, DAY, NEXT_DAY = datetime(2026, 7, 7, 9), date(2026, 7, 7), date(2026, 7, 8)
CAPITAL = 1_000_000


def futures_account() -> Account:
    """一口 50 元，稅是成交金額的 0.00002：20,000 點一口 80 元。"""
    return Account(CAPITAL, TX, Fees(Commission(50, by_volume=True), TX.spec))


def fill(side: Side, qty: int, price: float, order_id: str = "1") -> OrderFilled:
    return OrderFilled(DT, order_id, "TAIFEX.TX.202608", side, price, qty, leaves_qty=0)


# ---- 一筆一筆 ----


@pytest.mark.parametrize("side", [BUY, SELL])
def test_open(side):
    account = futures_account()
    assert account.apply_fill(fill(side, 2, 20_000), DAY, tag="") == []
    assert account.position == side * 2
    assert (account.commission, account.tax) == (100, pytest.approx(160))
    assert account.cash == pytest.approx(CAPITAL - 260)
    assert account.unrealized(20_010) == side * 10 * 2 * 200
    assert account.equity(20_010) == pytest.approx(
        account.cash + account.unrealized(20_010)
    )


@pytest.mark.parametrize("side, pnl", [(BUY, 20_000), (SELL, -20_000)])
def test_close(side, pnl):
    account = futures_account()
    account.apply_fill(fill(side, 1, 20_000, order_id="1"), DAY, tag="in")
    [trip] = account.apply_fill(
        fill(Side(-side), 1, 20_100, order_id="2"), DAY, tag="out"
    )
    assert account.position == 0
    assert (trip.qty, trip.gross_pnl, account.realized) == (side, pnl, pnl)
    assert (trip.entry_price, trip.exit_price) == (20_000, 20_100)
    assert (trip.entry_tag, trip.exit_tag) == ("in", "out")
    assert (trip.entry_order_id, trip.exit_order_id) == ("1", "2")
    assert trip.commission == 100  # 開倉加平倉
    assert trip.tax == pytest.approx(80 + 80.4)


def test_oldest_lot_is_closed_first():
    account = futures_account()
    account.apply_fill(fill(BUY, 1, 20_000), DAY, tag="")
    account.apply_fill(fill(BUY, 1, 20_500), DAY, tag="")
    [trip] = account.apply_fill(fill(SELL, 1, 20_600), DAY, tag="")
    assert trip.entry_price == 20_000
    assert account.unrealized(20_600) == 100 * 200  # 留下的是 20,500 那口


def test_partial_close_takes_its_share_of_the_entry_fees():
    account = futures_account()
    account.apply_fill(fill(BUY, 4, 20_000), DAY, tag="in")
    [first] = account.apply_fill(fill(SELL, 1, 20_000), DAY, tag="")
    assert (first.commission, first.tax) == (50 + 50, pytest.approx(80 + 80))
    [rest] = account.apply_fill(fill(SELL, 3, 20_000), DAY, tag="")
    assert (rest.commission, rest.tax) == (150 + 150, pytest.approx(240 + 240))
    assert rest.entry_tag == "in"


def test_reversal_closes_then_opens_the_rest():
    account = futures_account()
    account.apply_fill(fill(BUY, 1, 20_000, order_id="1"), DAY, tag="")
    [trip] = account.apply_fill(fill(SELL, 3, 20_100, order_id="2"), DAY, tag="reverse")
    assert (trip.qty, account.position) == (1, -2)
    [second] = account.apply_fill(fill(BUY, 2, 20_100, order_id="3"), DAY, tag="")
    assert (second.qty, second.entry_order_id, second.entry_tag) == (-2, "2", "reverse")


@pytest.mark.parametrize(
    "exit_day, rate", [(DAY, 0.0015), (NEXT_DAY, 0.003)], ids=["daytrade", "overnight"]
)
def test_daytrade_tax_is_for_lots_of_the_same_trading_day(exit_day, rate):
    account = Account(CAPITAL, STOCK, Fees(Commission(0, by_volume=True), STOCK.spec))
    account.apply_fill(fill(BUY, 1000, 500), DAY, tag="")
    [trip] = account.apply_fill(fill(SELL, 1000, 500), exit_day, tag="")
    assert trip.tax == pytest.approx(500 * 1000 * rate)


def test_settle_closes_every_lot_and_charges_fees():
    account = futures_account()
    account.apply_fill(fill(SELL, 1, 20_000), DAY, tag="")
    account.apply_fill(fill(SELL, 2, 20_100), DAY, tag="")
    trips = account.settle(DT, 20_050, DAY)
    assert account.position == 0
    assert [(t.qty, t.exit_price) for t in trips] == [(-1, 20_050), (-2, 20_050)]
    assert account.realized == (-50 + 50 * 2) * 200
    assert {(t.exit_tag, t.exit_order_id) for t in trips} == {("settlement", "")}
    assert account.commission == 50 * 3 * 2
    assert account.settle(DT, 20_050, DAY) == []


# ---- 隨便怎麼成交都要成立 ----

fills = st.lists(
    st.tuples(
        st.sampled_from([BUY, SELL]), st.integers(1, 5), st.integers(19_000, 21_000)
    ),
    max_size=30,
)


@given(fills)
def test_position_cash_and_fees_add_up(sequence):
    account = futures_account()
    trips = []
    for side, qty, price in sequence:
        trips += account.apply_fill(fill(side, qty, price), DAY, tag="")
    assert account.position == sum(side * qty for side, qty, _ in sequence)
    assert account.realized == pytest.approx(sum(t.gross_pnl for t in trips))
    assert account.cash == pytest.approx(
        CAPITAL + account.realized - account.commission - account.tax
    )
    # 全部平掉之後，帳戶收的費用都分到每一趟
    trips += account.settle(DT, 20_000, DAY)
    assert sum(t.commission for t in trips) == pytest.approx(account.commission)
    assert sum(t.tax for t in trips) == pytest.approx(account.tax)


@given(fills, st.integers(19_000, 21_000))
def test_closing_realizes_exactly_the_unrealized(sequence, price):
    account = futures_account()
    for side, qty, p in sequence:
        account.apply_fill(fill(side, qty, p), DAY, tag="")
    expected = account.realized + account.unrealized(price)
    account.settle(DT, price, DAY)
    assert account.realized == pytest.approx(expected)
