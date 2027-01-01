"""執行器：一般的單原樣送，平倉單分批、重試，直到做完。"""

from datetime import datetime, timedelta

import pytest

from engine.client.executor.executor import Executor, ExecutorResult
from engine.client.shared.action import Cancel, Replace, Submit
from engine.client.shared.order_intent import (
    ConditionalOrder,
    Cross,
    Leg,
    LimitOrder,
    MarketOrder,
    PriceTouch,
)
from engine.client.shared.situation import Situation
from engine.messages.order.order import Order, OrderType, Side, TimeInForce
from engine.messages.order.report import (
    OrderAccepted,
    OrderCanceled,
    OrderCancelRejected,
    OrderExpired,
    OrderFilled,
    OrderRejected,
)
from engine.messages.order.request import CancelOrder, NewOrder, ReplaceOrder
from tests.engine.client.samples import CLOSE, DAY_SECTION, at, situation
from tests.engine.samples import TX

SELL = Side.SELL
T0 = at(13, 40)
SECOND = timedelta(seconds=1)


def now(dt: datetime) -> Situation:
    return situation(TX, dt, position=0, equity=0, price=None, section=DAY_SECTION)


def head(dt: datetime, order_id: str) -> tuple[datetime, str, str]:
    return dt, order_id, TX.symbol


def filled(dt: datetime, order_id: str, qty: int, leaves_qty: int = 0) -> OrderFilled:
    return OrderFilled(*head(dt, order_id), SELL, 20_000, qty, leaves_qty)


def start_flatten(qty: int) -> tuple[Executor, ExecutorResult]:
    """母單 7 號：平掉 `qty` 口。日盤市價單一張最多 10 口。"""
    executor = Executor(TX)
    order = MarketOrder(SELL, qty, tag="margin")
    action = Submit("7", order, keep_trying=True, trigger_price=None)
    return executor, executor.on_actions([action], now(T0))


def sent(result: ExecutorResult) -> list[tuple[str, int]]:
    return [(r.order_id, r.order.qty) for r in result.requests]


# ---- 一般的單 ----


def test_plain_orders_go_out_as_they_are():
    executor = Executor(TX)
    result = executor.on_actions(
        [
            Submit("1", MarketOrder(SELL, 2), keep_trying=False, trigger_price=19_900),
            Submit(
                "2", LimitOrder(SELL, 2, 20_100), keep_trying=False, trigger_price=None
            ),
            Replace("2", LimitOrder(SELL, 2, 20_200)),
            Cancel("2"),
        ],
        now(T0),
    )
    market = Order(OrderType.MARKET, SELL, 2, None, TimeInForce.IOC)
    first, second = (
        Order(OrderType.LIMIT, SELL, 2, price, TimeInForce.ROD)
        for price in (20_100, 20_200)
    )
    assert result.requests == [
        NewOrder(*head(T0, "1"), market, trigger_price=19_900),
        NewOrder(*head(T0, "2"), first, trigger_price=None),
        ReplaceOrder(*head(T0, "2"), second),
        CancelOrder(*head(T0, "2")),
    ]
    assert result.reports == []
    report = filled(T0, "1", qty=2)
    assert executor.on_report(report, now(T0)).reports == [report]


def test_conditional_order_must_be_released_first():
    leg = Leg(PriceTouch(19_900, Cross.DOWN), MarketOrder(SELL, 1))
    order = ConditionalOrder((leg,), one_cancels_others=False)
    with pytest.raises(TypeError, match="released by ConditionalBook first"):
        Executor(TX).on_actions(
            [Submit("1", order, keep_trying=False, trigger_price=None)], now(T0)
        )


# ---- 平倉單：分批 ----


def test_large_flatten_is_sent_in_batches():
    executor, result = start_flatten(25)
    assert sent(result) == [("7-1", 10)]
    assert result.reports == [OrderAccepted(*head(T0, "7"))]

    result = executor.on_report(filled(T0, "7-1", qty=10), now(T0))
    assert sent(result) == [("7-2", 10)]
    assert result.reports == [filled(T0, "7", qty=10, leaves_qty=15)]
    result = executor.on_report(filled(T0, "7-2", qty=10), now(T0))
    assert sent(result) == [("7-3", 5)]
    result = executor.on_report(filled(T0, "7-3", qty=5), now(T0))
    assert result.requests == []
    assert result.reports == [filled(T0, "7", qty=5, leaves_qty=0)]


def test_child_accepted_is_not_reported():
    executor, _ = start_flatten(5)
    result = executor.on_report(OrderAccepted(*head(T0, "7-1")), now(T0))
    assert result == ExecutorResult(requests=[], reports=[], stuck=[])


# ---- 平倉單：沒成交就再試 ----


def test_unfilled_part_is_sent_again_after_a_second():
    """10 口成交 4 口、剩下的取消：隔 1 秒再送 6 口。"""
    executor, _ = start_flatten(10)
    executor.on_report(filled(T0, "7-1", qty=4, leaves_qty=6), now(T0))
    result = executor.on_report(OrderCanceled(*head(T0, "7-1")), now(T0))
    assert result == ExecutorResult(requests=[], reports=[], stuck=[])
    assert executor.next_check(now(T0)) == T0 + SECOND
    assert executor.review(now(T0)).requests == []
    assert sent(executor.review(now(T0 + SECOND))) == [("7-2", 6)]
    assert executor.next_check(now(T0 + SECOND)) is None


@pytest.mark.parametrize(
    "kind, waits",
    [("canceled", [1, 1, 1, 1]), ("rejected", [1, 1, 10, 10])],
)
def test_someone_is_told_once_after_three_failures(kind, waits):
    """被拒的多半再試也一樣，第三次起隔 10 秒。"""
    executor, _ = start_flatten(5)
    dt, told = T0, []
    for number, wait in enumerate(waits, start=1):
        child = head(dt, f"7-{number}")
        report = (
            OrderCanceled(*child)
            if kind == "canceled"
            else OrderRejected(*child, reason="no margin")
        )
        told.append(len(executor.on_report(report, now(dt)).stuck))
        assert executor.next_check(now(dt)) == dt + timedelta(seconds=wait)
        dt += timedelta(seconds=wait)
        assert sent(executor.review(now(dt))) == [(f"7-{number + 1}", 5)]
    assert told == [0, 0, 1, 0]


def test_a_fill_starts_the_count_again():
    executor, _ = start_flatten(5)
    dt, told = T0, []
    for number in range(1, 6):
        if number == 3:
            report = filled(dt, "7-3", qty=1, leaves_qty=4)
            executor.on_report(report, now(dt))
        report = OrderCanceled(*head(dt, f"7-{number}"))
        told.append(len(executor.on_report(report, now(dt)).stuck))
        dt += SECOND
        executor.review(now(dt))
    assert told == [0, 0, 0, 0, 0]


# ---- 中途停 ----


def test_cancel_while_a_child_is_out():
    executor, _ = start_flatten(5)
    result = executor.on_actions([Cancel("7")], now(T0))
    assert result.requests == [CancelOrder(*head(T0, "7-1"))]
    result = executor.on_report(OrderCanceled(*head(T0, "7-1")), now(T0))
    assert result.reports == [OrderCanceled(*head(T0, "7"))]
    assert executor.next_check(now(T0)) is None


def test_cancel_while_waiting_to_retry_ends_at_once():
    executor, _ = start_flatten(5)
    executor.on_report(OrderCanceled(*head(T0, "7-1")), now(T0))
    result = executor.on_actions([Cancel("7")], now(T0))
    assert result.requests == []
    assert result.reports == [OrderCanceled(*head(T0, "7"))]
    assert executor.review(now(T0 + SECOND)).requests == []


def test_fill_after_the_parent_ended_is_still_reported():
    executor, _ = start_flatten(5)
    executor.on_actions([Cancel("7")], now(T0))
    executor.on_report(OrderCanceled(*head(T0, "7-1")), now(T0))
    late = filled(T0, "7-1", qty=5)
    assert executor.on_report(late, now(T0)).reports == [filled(T0, "7", qty=5)]


# ---- 撤單被拒 ----


def test_refused_cancel_is_tried_again_until_the_order_ends():
    executor = Executor(TX)
    executor.on_actions([Cancel("1")], now(T0))
    refused = OrderCancelRejected(*head(T0, "1"), reason="busy")
    assert executor.on_report(refused, now(T0)).reports == []
    later = T0 + SECOND
    assert executor.next_check(now(T0)) == later
    assert executor.review(now(T0)).requests == []
    assert executor.review(now(later)).requests == [CancelOrder(*head(later, "1"))]

    executor.on_report(filled(later, "1", qty=1), now(later))  # 已經成交了
    executor.on_report(refused, now(later))
    assert executor.next_check(now(later)) is None


# ---- 收盤 ----


def test_close_ends_the_flatten():
    """等著再送的由執行器結束；在外面的等 Gateway 回報失效。"""
    waiting, _ = start_flatten(5)
    waiting.on_report(OrderCanceled(*head(T0, "7-1")), now(T0))
    assert waiting.review(now(CLOSE)).reports == [OrderExpired(*head(CLOSE, "7"))]

    outside, _ = start_flatten(5)
    assert outside.review(now(CLOSE)).reports == []
    result = outside.on_report(OrderExpired(*head(CLOSE, "7-1")), now(CLOSE))
    assert result.reports == [OrderExpired(*head(CLOSE, "7"))]


def test_close_ends_the_cancel_that_was_refused():
    executor = Executor(TX)
    executor.on_actions([Cancel("1")], now(T0))
    refused = OrderCancelRejected(*head(T0, "1"), reason="busy")
    executor.on_report(refused, now(T0))
    executor.review(now(CLOSE))
    assert executor.next_check(now(T0)) is None


def test_batch_filled_at_the_close_does_not_send_another():
    executor, _ = start_flatten(25)
    result = executor.on_report(filled(CLOSE, "7-1", qty=10), now(CLOSE))
    assert result.requests == []
    assert result.reports[-1] == OrderExpired(*head(CLOSE, "7"))
