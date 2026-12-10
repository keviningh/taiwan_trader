"""
先撤、後送（決策 #27）：還有沒被宣告的單在外時，新單先扣著，那些單都結束了才送；扣著的期間任何一張在外的單
成交，扣著的新單就作廢，等策略下一次決策重講。改單不讓新單等。

用 `Desk`（不經過引擎的迴圈）才看得到請求在路上、回報還沒到的那段時間。
"""

from datetime import datetime, timedelta

import pytest
from core.execution.client_order import OrderStatus
from core.execution.messages import Report, ReportType
from core.instrument import Instrument
from model.order import LimitOrder, MarketOrder, OrderSide

from tests.backtest.helpers import FLAT, NO_LIMITS, Desk, stop

B, S = OrderSide.BUY, OrderSide.SELL
T0 = datetime(2026, 7, 6, 10, 0)
T1 = T0 + timedelta(minutes=1)


@pytest.fixture(scope="module")
def tx() -> Instrument:
    return Instrument("TAIFEX", "TX", contract="HOT")


def kinds(requests):
    return [r.kind.name for r in requests]


def with_stop(tx, latency=timedelta(0)):
    """一張停損賣已經掛好（券商接了）。"""
    desk = Desk(tx, risk=NO_LIMITS, latency=latency)
    desk.declare([stop(S, 50)], T0)
    desk.deliver(T0 + latency)
    return desk


def test_reversal_waits_for_the_cancel(tx):
    """反手：停損沒再宣告要撤，市價賣 2 等撤單回報才送 —— 撤單途中停損可能先成交。"""
    desk = with_stop(tx)
    requests = desk.oms.reconcile([MarketOrder(side=S, qty=2)], T1, prices=FLAT)
    assert kinds(requests) == ["CANCEL"]

    desk.broker.submit(requests)
    assert desk.oms.on_clock(T1, prices=FLAT) == []  # 撤單還沒回報
    desk.deliver(T1)
    (new,) = desk.oms.on_clock(T1, prices=FLAT)
    assert (new.kind.name, new.order.qty) == ("NEW", 2)


def test_held_orders_are_dropped_if_anything_filled_meanwhile(tx):
    """撤單途中停損先成交：部位變了，「賣 2」是在舊部位下算的，送出去就是反向開倉。"""
    desk = with_stop(tx)
    (cancel,) = desk.oms.reconcile([MarketOrder(side=S, qty=2)], T1, prices=FLAT)
    desk.oms.on_report(Report(ReportType.FILLED, cancel.order_id, T1, price=50.0))

    assert desk.oms.on_clock(T1, prices=FLAT) == []
    assert desk.oms.on_clock(T1 + timedelta(seconds=30), prices=FLAT) == []  # 作廢了，不是還在等


def test_unacknowledged_order_is_cancelled_once_it_can_be(tx):
    """
    停損還沒被接單時撤單送不出去，但它照樣可能成交 —— 新單也要等。被接單後 on_clock 撤它，撤掉了才送新單。
    """
    latency = timedelta(seconds=90)
    desk = Desk(tx, risk=NO_LIMITS, latency=latency)
    desk.declare([stop(S, 50)], T0)
    assert desk.oms.reconcile([MarketOrder(side=S, qty=2)], T1, prices=FLAT) == []  # 撤單送不出、新單扣著

    desk.deliver(T0 + latency)  # 停損被接單
    cancels = desk.oms.on_clock(T0 + latency, prices=FLAT)
    assert kinds(cancels) == ["CANCEL"]

    desk.broker.submit(cancels)
    desk.deliver(T0 + 2 * latency)  # 撤單送到、撤掉了
    (new,) = desk.oms.on_clock(T0 + 2 * latency, prices=FLAT)
    assert new.kind.name == "NEW"


def test_new_decision_drops_held_orders(tx):
    """策略重講了意圖：之前扣著的新單作廢，以新的宣告為準。"""
    desk = with_stop(tx)
    desk.broker.submit(desk.oms.reconcile([MarketOrder(side=S, qty=2)], T1, prices=FLAT))
    desk.oms.reconcile([], T1 + timedelta(seconds=10), prices=FLAT)
    desk.deliver(T1 + timedelta(seconds=10))
    assert desk.oms.on_clock(T1 + timedelta(seconds=10), prices=FLAT) == []


def test_replace_does_not_hold_new_orders(tx):
    """改單只有一張單，不會重複成交：停損改價的同時開新單，兩個一起送 —— 每根都移停損的策略才送得出別的單。"""
    desk = with_stop(tx)
    requests = desk.oms.reconcile([stop(S, 60), LimitOrder(side=B, qty=1, price=90)], T1, prices=FLAT)
    assert kinds(requests) == ["REPLACE", "NEW"]


def test_orders_still_declared_do_not_hold_new_ones(tx):
    """停損照樣宣告、又多開一張：沒有要撤的單，新單馬上送。"""
    desk = with_stop(tx)
    requests = desk.oms.reconcile([stop(S, 50), LimitOrder(side=B, qty=1, price=90)], T1, prices=FLAT)
    assert kinds(requests) == ["NEW"]
    assert [w.status for w in desk.oms.open_orders] == [OrderStatus.NEW, OrderStatus.PENDING_NEW]

