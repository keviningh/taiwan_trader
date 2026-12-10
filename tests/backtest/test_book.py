"""
`SimBook`：上簿、撤單、改單、盤別失效。

交易所掛著的單與（之後）券商扣著的條件單共用這一份 —— 所以直接測它，不只透過交易所。
簿不審查新單：收不收、屬於哪一節由持有者決定，這裡給它現成的 `Section`。
"""

from datetime import datetime, timedelta

from core.execution.messages import ReportType, Request, RequestType
from core.instrument import Section
from core.sim.book import SimBook
from model.order import LimitOrder, OrderSide

R = ReportType
DAY = Section("day", datetime(2026, 7, 6, 8, 45), datetime(2026, 7, 6, 13, 45))
T = datetime(2026, 7, 6, 10, 0)


def limit(price, qty=1):
    return LimitOrder(side=OrderSide.BUY, qty=qty, price=price)


def book_with(*orders, check=lambda order: ""):
    book = SimBook(check=check)
    for i, o in enumerate(orders, 1):
        book.new(i, o, T, section=DAY)
    return book


def test_new_order_goes_on_the_book():
    book = SimBook(check=lambda order: "")
    report = book.new(1, limit(100), T, section=DAY)
    assert (report.kind, report.dt) == (R.ACCEPTED, T)
    assert [(r.id, r.order, r.section) for r in book] == [(1, limit(100), DAY)]


def test_duplicate_id_is_rejected_without_overwriting():
    """不信任送單的那一方：重複單號直接拒，簿上原本那張不能被蓋掉。"""
    book = book_with(limit(100))
    report = book.new(1, limit(999), T, section=DAY)
    assert (report.kind, report.reason) == (R.REJECTED, "重複單號")
    assert [r.order for r in book] == [limit(100)]


def test_cancel_and_replace():
    book = book_with(limit(100), limit(90))
    later = T + timedelta(minutes=1)

    (canceled,) = book.amend(Request(RequestType.CANCEL, 1, None, later), later)
    (replaced,) = book.amend(Request(RequestType.REPLACE, 2, limit(95), later), later)

    assert (canceled.kind, replaced.kind) == (R.CANCELED, R.REPLACED)
    assert [(r.id, r.order) for r in book] == [(2, limit(95))]


def test_replace_rejected_by_the_holders_rule_keeps_the_old_content():
    book = book_with(limit(100), check=lambda order: "太多" if order.qty > 1 else "")
    (report,) = book.amend(Request(RequestType.REPLACE, 1, limit(95, qty=2), T), T)
    assert (report.kind, report.reason) == (R.REPLACE_REJECTED, "太多")
    assert [r.order for r in book] == [limit(100)]


def test_request_at_the_close_finds_the_order_expired_but_leaves_the_rest():
    """
    收盤那一刻起這一節不收請求：被請求的那張先失效、請求落空。其他同一節的單不動 ——
    它們還要留給收盤那一刻的撮合（決策 #20）。
    """
    book = book_with(limit(100), limit(90))
    reports = book.amend(Request(RequestType.CANCEL, 1, None, DAY.close), DAY.close)

    assert [(r.kind, r.dt) for r in reports] == [
        (R.EXPIRED, DAY.close),
        (R.CANCEL_REJECTED, DAY.close),
    ]
    assert [r.id for r in book] == [2]


def test_expire_keeps_the_closing_instant_and_ignores_unbound_orders():
    """收盤那一刻還能成交，過了才失效；不受盤別限制（`section=None`）的單永遠不失效。"""
    book = book_with(limit(100))
    book.new(2, limit(90), T, section=None)

    assert book.expire(DAY.close) == []
    (report,) = book.expire(DAY.close + timedelta(seconds=1))
    assert (report.kind, report.order_id, report.dt) == (R.EXPIRED, 1, DAY.close)
    assert [r.id for r in book] == [2]


def test_remove_takes_a_filled_order_off():
    book = book_with(limit(100), limit(90))
    assert book.remove(1).order == limit(100)
    assert 1 not in book and 2 in book


def test_new_keeps_the_arrival_price():
    """券商觸發送出的子單帶著觸發時看到的價格上簿；一般單沒有。"""
    book = SimBook(check=lambda order: "")
    book.new(1, limit(100), T, section=DAY, arrival_price=99.5)
    book.new(2, limit(90), T, section=DAY)
    assert [r.arrival_price for r in book] == [99.5, None]
