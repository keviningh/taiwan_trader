"""OMS：策略想要的單、規則的限制、回報，合起來該送、該改、該撤哪些。"""

from datetime import timedelta

import pytest

from engine.client.oms.order_manager import OmsResult, OrderManager
from engine.client.rules.before_close import FlatBeforeClose
from engine.client.rules.position import MaxPosition
from engine.client.rules.rule import Rule, RuleSet
from engine.client.shared.action import Cancel, Replace, Submit, Triggered
from engine.client.shared.order_intent import (
    ConditionalOrder,
    Cross,
    Leg,
    LimitOrder,
    MarketOrder,
    OrderIntent,
    PriceTouch,
    ReservedOrder,
)
from engine.client.shared.restriction import Limit, Restriction, RestrictionChange
from engine.client.shared.situation import Situation
from engine.messages.order.order import Side
from engine.messages.order.report import (
    OrderAccepted,
    OrderCanceled,
    OrderExpired,
    OrderFilled,
    OrderRejected,
    OrderReplaced,
    OrderReplaceRejected,
)
from tests.engine.client.samples import DAY_SECTION, OPEN, at, situation
from tests.engine.samples import TX

BUY, SELL = Side.BUY, Side.SELL
NOW = at(9, 0)
NORMAL = 1_000_000


class EquityAsSwitch(Rule):
    """測試用的開關：權益 1、2、3 當成只准減倉、停、平倉，其他是沒有限制。"""

    def __init__(self, tag: str) -> None:
        self._tag = tag

    def limit(self, s: Situation) -> Restriction | None:
        if s.equity not in list(Limit):
            return None
        return Restriction(Limit(s.equity), self._tag, reason=f"position {s.position}")


def manager(strategy_rules: list[Rule], risk_rules: list[Rule]) -> OrderManager:
    return OrderManager(TX, RuleSet(strategy_rules), RuleSet(risk_rules))


def now(position: int, limit: Limit | None = None) -> Situation:
    equity = NORMAL if limit is None else limit
    return situation(TX, NOW, position, equity, price=20_000, section=DAY_SECTION)


def closed(position: int) -> Situation:
    return situation(TX, NOW, position, NORMAL, price=20_000, section=None)


def stop(side: Side, qty: int, trigger: float) -> ConditionalOrder:
    """停損單：碰到 `trigger` 送市價單。"""
    cross = Cross.DOWN if side is SELL else Cross.UP
    leg = Leg(PriceTouch(trigger, cross), MarketOrder(side, qty, tag="stop"))
    return ConditionalOrder((leg,), one_cancels_others=False)


def stop_limit(qty: int, trigger: float, price: float) -> ConditionalOrder:
    leg = Leg(PriceTouch(trigger, Cross.DOWN), LimitOrder(SELL, qty, price))
    return ConditionalOrder((leg,), one_cancels_others=False)


def submit(order_id: str, order: OrderIntent, keep_trying: bool = False) -> Submit:
    return Submit(order_id, order, keep_trying, trigger_price=None)


def filled(order_id: str, side: Side, qty: int, leaves_qty: int) -> OrderFilled:
    return OrderFilled(NOW, order_id, TX.symbol, side, 20_000, qty, leaves_qty)


def accepted(order_id: str) -> OrderAccepted:
    return OrderAccepted(NOW, order_id, TX.symbol)


def canceled(order_id: str) -> OrderCanceled:
    return OrderCanceled(NOW, order_id, TX.symbol)


def working(
    oms: OrderManager, orders: list[OrderIntent], position: int
) -> OrderManager:
    """宣告 `orders`，從 1 號開始都送出去、Gateway 也都接了。"""
    result = oms.declare(orders, now(position))
    assert len(result.actions) == len(orders)
    for action in result.actions:
        if not isinstance(action.order, ConditionalOrder):
            oms.on_report(accepted(action.order_id), now(position))
    return oms


NOTHING = OmsResult(actions=[], blocked=[])
BID = LimitOrder(BUY, 1, 19_900)


# ---- 比對 ----


def test_new_order_is_sent_once():
    oms = manager([], [])
    orders = [MarketOrder(BUY, 1), LimitOrder(SELL, 2, 20_100)]
    assert oms.declare(orders, now(0)).actions == [
        submit("1", orders[0]),
        submit("2", orders[1]),
    ]
    assert oms.declare(orders, now(0)) == NOTHING
    assert oms.review(now(0)) == NOTHING


def test_price_change_is_a_replace():
    oms = working(manager([], []), [BID], position=0)
    higher = LimitOrder(BUY, 1, 19_950)
    assert oms.declare([higher], now(0)).actions == [Replace("1", higher)]


def test_undeclared_order_is_canceled():
    oms = working(manager([], []), [BID], position=0)
    assert oms.declare([], now(0)).actions == [Cancel("1")]
    assert oms.declare([], now(0)) == NOTHING  # 只撤一次


def test_market_order_is_left_alone_once_sent():
    oms = working(manager([], []), [MarketOrder(BUY, 1)], position=0)
    assert oms.declare([], now(0)) == NOTHING
    assert oms.declare([MarketOrder(BUY, 3)], now(0)) == NOTHING


def test_remaining_qty_is_what_is_compared():
    """買 10 口成交 3 口：再買 7 口就是同一張；改價時送的是原本的口數。"""
    oms = working(manager([], []), [LimitOrder(BUY, 10, 19_900)], position=0)
    oms.on_report(filled("1", BUY, qty=3, leaves_qty=7), now(3))
    assert oms.declare([LimitOrder(BUY, 7, 19_900)], now(3)) == NOTHING
    assert oms.declare([LimitOrder(BUY, 7, 19_950)], now(3)).actions == [
        Replace("1", LimitOrder(BUY, 10, 19_950))
    ]


@pytest.mark.parametrize(
    "order, aligned",
    [
        (LimitOrder(BUY, 1, 19_900.7), LimitOrder(BUY, 1, 19_900)),
        (LimitOrder(SELL, 1, 20_100.2), LimitOrder(SELL, 1, 20_101)),
        (stop(SELL, 1, trigger=19_900.7), stop(SELL, 1, trigger=19_900)),
        (stop(BUY, 1, trigger=20_100.2), stop(BUY, 1, trigger=20_101)),
    ],
)
def test_prices_are_moved_to_the_tick_grid_against_us(order, aligned):
    oms = manager([], [])
    assert oms.declare([order], now(0)).actions == [submit("1", aligned)]
    assert oms.declare([order], now(0)) == NOTHING


@pytest.mark.parametrize(
    "order", [MarketOrder(BUY, 11), LimitOrder(BUY, 101, 19_900), stop(BUY, 11, 20_100)]
)
def test_order_over_the_size_limit_is_blocked_whole(order):
    [blocked] = manager([], []).declare([order], now(0)).blocked
    assert blocked.order == order
    assert "exceeds the limit" in blocked.reason


@pytest.mark.parametrize("order", [MarketOrder(BUY, 10), LimitOrder(BUY, 100, 19_900)])
def test_order_right_at_the_size_limit_is_sent(order):
    assert manager([], []).declare([order], now(0)).actions == [submit("1", order)]


def test_rejected_order_is_not_sent_again_until_declared():
    oms = manager([], [])
    oms.declare([BID], now(0))
    rejected = OrderRejected(NOW, "1", TX.symbol, reason="no")
    assert oms.on_report(rejected, now(0)) == NOTHING
    assert oms.review(now(0)) == NOTHING
    assert oms.declare([BID], now(0)).actions == [submit("2", BID)]


def test_reports_may_come_in_any_order():
    """成交比接單先到；全部成交之後再來的都不理。"""
    oms = manager([], [])
    oms.declare([LimitOrder(BUY, 2, 19_900)], now(0))
    oms.on_report(filled("1", BUY, qty=1, leaves_qty=1), now(1))
    oms.on_report(accepted("1"), now(1))
    assert oms.declare([BID], now(1)) == NOTHING
    oms.on_report(filled("1", BUY, qty=1, leaves_qty=0), now(2))
    assert oms.on_report(accepted("1"), now(2)) == NOTHING
    assert oms.declare([BID], now(2)).actions == [submit("2", BID)]


def test_two_orders_of_the_same_kind_raise():
    with pytest.raises(ValueError, match="only one order per type and side"):
        manager([], []).declare([BID, LimitOrder(BUY, 1, 19_800)], now(0))


# ---- 先撤、後送 ----


def test_qty_change_waits_for_the_cancel():
    oms = working(manager([], []), [BID], position=0)
    bigger = LimitOrder(BUY, 2, 19_900)
    assert oms.declare([bigger], now(0)).actions == [Cancel("1")]
    assert oms.review(now(0)) == NOTHING
    assert oms.on_report(canceled("1"), now(0)).actions == [submit("2", bigger)]


def test_latest_declaration_wins_while_waiting():
    oms = working(manager([], []), [BID], position=0)
    oms.declare([LimitOrder(BUY, 2, 19_900)], now(0))
    latest = LimitOrder(SELL, 3, 20_100)
    assert oms.declare([latest], now(0)) == NOTHING
    assert oms.on_report(canceled("1"), now(0)).actions == [submit("2", latest)]


def test_entry_is_dropped_when_the_old_order_fills_first():
    oms = working(manager([], []), [BID], position=0)
    oms.declare([LimitOrder(BUY, 2, 19_900)], now(0))
    assert oms.on_report(filled("1", BUY, qty=1, leaves_qty=0), now(1)) == NOTHING


def test_exit_shrinks_to_the_position_when_the_old_order_fills_first():
    """部位 3：賣 3 換成賣 2，撤單前先成交了 2，只剩 1 口可以賣。"""
    oms = working(manager([], []), [LimitOrder(SELL, 3, 20_100)], position=3)
    oms.declare([LimitOrder(SELL, 2, 20_100)], now(3))
    assert oms.on_report(filled("1", SELL, qty=2, leaves_qty=1), now(1)) == NOTHING
    assert oms.on_report(canceled("1"), now(1)).actions == [
        submit("2", LimitOrder(SELL, 1, 20_100))
    ]


def test_order_wanted_again_while_being_canceled():
    oms = working(manager([], []), [BID], position=0)
    oms.declare([], now(0))
    assert oms.declare([BID], now(0)) == NOTHING
    assert oms.on_report(canceled("1"), now(0)).actions == [submit("2", BID)]


def test_order_not_accepted_yet_is_canceled_once_it_is():
    oms = manager([], [])
    oms.declare([BID], now(0))
    assert oms.declare([], now(0)) == NOTHING
    assert oms.on_report(accepted("1"), now(0)).actions == [Cancel("1")]


def test_order_wanted_again_before_it_is_accepted_is_kept():
    oms = manager([], [])
    oms.declare([BID], now(0))
    oms.declare([], now(0))
    assert oms.declare([BID], now(0)) == NOTHING
    assert oms.on_report(accepted("1"), now(0)) == NOTHING


@pytest.mark.parametrize(
    "report",
    [
        OrderReplaced(NOW, "1", TX.symbol),
        OrderReplaceRejected(NOW, "1", TX.symbol, "no"),
    ],
)
def test_change_waits_for_the_replace_in_flight(report):
    oms = working(manager([], []), [BID], position=0)
    oms.declare([LimitOrder(BUY, 1, 19_950)], now(0))
    latest = LimitOrder(BUY, 1, 19_980)
    assert oms.declare([latest], now(0)) == NOTHING
    assert oms.on_report(report, now(0)).actions == [Replace("1", latest)]


def test_rejected_replace_keeps_the_old_price():
    oms = working(manager([], []), [BID], position=0)
    higher = LimitOrder(BUY, 1, 19_950)
    oms.declare([higher], now(0))
    rejected = OrderReplaceRejected(NOW, "1", TX.symbol, reason="no")
    assert oms.on_report(rejected, now(0)) == NOTHING
    assert oms.declare([BID], now(0)) == NOTHING
    assert oms.declare([higher], now(0)).actions == [Replace("1", higher)]


def test_order_that_ends_while_being_replaced_is_sent_again():
    oms = working(manager([], []), [BID], position=0)
    higher = LimitOrder(BUY, 1, 19_950)
    oms.declare([higher], now(0))
    assert oms.on_report(canceled("1"), now(0)).actions == [submit("2", higher)]


# ---- 出場單跟著部位縮小 ----

STOP = stop(SELL, 1, trigger=19_900)
TARGET = LimitOrder(SELL, 1, 20_100, tag="target")


def test_stop_is_canceled_once_the_target_closes_the_position():
    oms = working(manager([], []), [STOP, TARGET], position=1)
    result = oms.on_report(filled("2", SELL, qty=1, leaves_qty=0), now(0))
    assert result.actions == [Cancel("1")]


def test_stop_shrinks_with_the_position():
    orders = [stop(SELL, 3, trigger=19_900), LimitOrder(SELL, 3, 20_100)]
    oms = working(manager([], []), orders, position=3)
    result = oms.on_report(filled("2", SELL, qty=2, leaves_qty=1), now(1))
    assert result.actions == [Replace("1", stop(SELL, 1, trigger=19_900))]


def test_stop_declared_with_the_entry_becomes_an_exit_when_declared_again():
    oms = working(manager([], []), [MarketOrder(BUY, 1), STOP], position=0)
    oms.on_report(filled("1", BUY, qty=1, leaves_qty=0), now(1))
    assert oms.declare([STOP], now(1)) == NOTHING
    assert oms.review(now(0)).actions == [Cancel("2")]


# ---- 條件單 ----


def test_untriggered_order_changes_at_once():
    """改和撤都不用等，也不擋新單。"""
    oms = working(manager([], []), [STOP], position=1)
    higher = stop(SELL, 1, trigger=19_950)
    assert oms.declare([higher], now(1)).actions == [Replace("1", higher)]
    assert oms.declare([higher], now(1)) == NOTHING
    add = MarketOrder(BUY, 1)
    assert oms.declare([add], now(1)).actions == [Cancel("1"), submit("2", add)]


def trigger(oms: OrderManager, order: ConditionalOrder) -> list:
    leg = order.legs[0]
    return oms.on_triggered(Triggered("1", leg.order, leg.when.trigger)).actions


def test_triggered_market_order_is_left_alone():
    oms = working(manager([], []), [STOP], position=1)
    assert trigger(oms, STOP) == [
        Submit("1", STOP.legs[0].order, keep_trying=False, trigger_price=19_900)
    ]
    for orders in ([STOP], [stop(SELL, 1, trigger=19_950)], []):
        assert oms.declare(orders, now(1)) == NOTHING


def test_triggered_limit_order_is_replaced_by_a_new_conditional_order():
    order = stop_limit(qty=1, trigger=19_900, price=19_890)
    oms = working(manager([], []), [order], position=1)
    trigger(oms, order)
    oms.on_report(accepted("1"), now(1))
    assert oms.declare([order], now(1)) == NOTHING
    lower = stop_limit(qty=1, trigger=19_800, price=19_790)
    assert oms.declare([lower], now(1)).actions == [Cancel("1")]
    assert oms.on_report(canceled("1"), now(1)).actions == [submit("2", lower)]


# ---- 規則收不收 ----


def test_refused_order_is_blocked_with_the_reason():
    oms = manager([MaxPosition(max_position=1)], [])
    result = oms.declare([MarketOrder(BUY, 2)], now(0))
    assert result.actions == []
    [blocked] = result.blocked
    assert blocked == (NOW, MarketOrder(BUY, 2), blocked.reason)
    assert blocked.reason == "worst-case position 2 exceeds the limit 1"


def test_orders_sent_together_count_against_each_other():
    oms = manager([], [MaxPosition(max_position=1)])
    result = oms.declare([MarketOrder(BUY, 1), BID], now(0))
    assert result.actions == [submit("1", MarketOrder(BUY, 1))]
    assert [b.order for b in result.blocked] == [BID]


def test_replaced_order_does_not_count_against_itself():
    oms = working(manager([], [MaxPosition(max_position=1)]), [BID], position=0)
    higher = LimitOrder(BUY, 1, 19_950)
    assert oms.declare([higher], now(0)).actions == [Replace("1", higher)]


def test_order_refused_only_because_of_a_change_in_flight_is_held():
    """停損買 1 口換成 2 口：那張買 1 口的限價單還在撤，等它撤掉再判斷。"""
    oms = manager([], [MaxPosition(max_position=2)])
    working(oms, [BID, stop(BUY, 1, trigger=20_100)], position=0)
    bigger = stop(BUY, 2, trigger=20_100)
    assert oms.declare([bigger], now(0)) == OmsResult([Cancel("1")], blocked=[])
    assert oms.on_report(canceled("1"), now(0)).actions == [Replace("2", bigger)]


def test_order_refused_because_of_one_not_accepted_yet_is_held():
    """同上，但那張限價單連接單都還沒回報，要先等接單才能撤。"""
    oms = manager([], [MaxPosition(max_position=2)])
    oms.declare([BID, stop(BUY, 1, trigger=20_100)], now(0))
    bigger = stop(BUY, 2, trigger=20_100)
    assert oms.declare([bigger], now(0)) == NOTHING
    assert oms.on_report(accepted("1"), now(0)).actions == [Cancel("1")]
    assert oms.on_report(canceled("1"), now(0)).actions == [Replace("2", bigger)]


# ---- 規則有限制 ----


def test_reduce_only_cancels_entries_and_keeps_exits():
    oms = manager([], [EquityAsSwitch("risk")])
    working(oms, [BID, STOP, TARGET], position=1)
    result = oms.review(now(1, Limit.REDUCE_ONLY))
    assert result.actions == [Cancel("1")]
    assert [(b.order, b.reason) for b in result.blocked] == [(BID, "position 1")]


def test_reduce_only_keeps_the_closing_part_of_a_reversal():
    oms = manager([], [EquityAsSwitch("risk")])
    result = oms.declare([MarketOrder(SELL, 2)], now(1, Limit.REDUCE_ONLY))
    assert result.actions == [submit("1", MarketOrder(SELL, 1))]


def test_halt_cancels_everything_and_leaves_the_position():
    oms = manager([], [EquityAsSwitch("risk")])
    working(oms, [STOP, TARGET], position=1)
    assert oms.review(now(1, Limit.HALT)).actions == [Cancel("1"), Cancel("2")]
    assert oms.on_report(canceled("2"), now(1, Limit.HALT)) == NOTHING


def test_flatten_waits_until_the_other_orders_are_gone():
    oms = manager([], [EquityAsSwitch("risk")])
    working(oms, [STOP, TARGET], position=1)
    flatten = now(1, Limit.FLATTEN)
    assert oms.review(flatten).actions == [Cancel("1"), Cancel("2")]
    assert oms.review(flatten) == NOTHING
    flat = submit("3", MarketOrder(SELL, 1, tag="risk"), keep_trying=True)
    assert oms.on_report(canceled("2"), flatten).actions == [flat]
    assert oms.review(flatten) == NOTHING  # 只送一張


def test_flatten_goes_out_at_once_when_only_conditional_orders_are_left():
    oms = manager([], [EquityAsSwitch("risk")])
    short_stop = stop(BUY, 1, trigger=20_100)
    working(oms, [short_stop], position=-1)
    assert oms.review(now(-1, Limit.FLATTEN)).actions == [
        Cancel("1"),
        submit("2", MarketOrder(BUY, 1, tag="risk"), keep_trying=True),
    ]


def test_flatten_is_one_order_for_the_whole_position():
    """超過一張單的上限也是一張，分批是執行器的事。"""
    oms = manager([], [EquityAsSwitch("risk")])
    [action] = oms.review(now(25, Limit.FLATTEN)).actions
    assert action.order == MarketOrder(SELL, 25, tag="risk")


def test_nothing_to_flatten_without_a_position():
    oms = manager([], [EquityAsSwitch("risk")])
    result = oms.declare([BID], now(0, Limit.FLATTEN))
    assert result.actions == []
    assert [b.order for b in result.blocked] == [BID]


def test_flatten_in_progress_when_the_limit_is_lifted():
    """平到一半解除：繼續平完；策略下次沒講到才撤。"""
    oms = manager([], [EquityAsSwitch("risk")])
    oms.review(now(25, Limit.FLATTEN))
    oms.on_report(accepted("1"), now(25, Limit.FLATTEN))
    oms.on_report(filled("1", SELL, qty=10, leaves_qty=15), now(15))
    assert oms.review(now(15)) == NOTHING
    assert oms.declare([], now(15)).actions == [Cancel("1")]


def test_strategy_rule_comes_first_when_equally_strict():
    oms = manager([EquityAsSwitch("strategy")], [EquityAsSwitch("risk")])
    assert oms.restriction(now(1, Limit.FLATTEN)).tag == "strategy"
    assert oms.restriction(now(1)) is None


def test_risk_change_is_reported_when_the_level_changes():
    oms = manager([EquityAsSwitch("strategy")], [EquityAsSwitch("risk")])
    assert oms.risk_change(now(2)) is None
    assert oms.risk_change(now(2, Limit.REDUCE_ONLY)) == RestrictionChange(
        NOW, Limit.REDUCE_ONLY, "risk", reason="position 2"
    )
    # 只有理由裡的數字不同
    assert oms.risk_change(now(1, Limit.REDUCE_ONLY)) is None
    assert oms.risk_change(now(1, Limit.FLATTEN)).limit is Limit.FLATTEN
    assert oms.risk_change(now(0)) == RestrictionChange(NOW, None, "risk", reason="")
    assert oms.risk_change(now(0)) is None


def test_strategy_rules_are_not_a_risk_change():
    oms = manager([EquityAsSwitch("strategy")], [])
    assert oms.risk_change(now(1, Limit.FLATTEN)) is None


def test_next_check_is_the_earliest_of_both_sets():
    def before_close(minutes: int) -> FlatBeforeClose:
        return FlatBeforeClose(
            no_new_within=timedelta(minutes=minutes),
            flatten_within=timedelta(minutes=5),
            sections=frozenset({"day"}),
        )

    oms = manager([before_close(minutes=15)], [before_close(minutes=30)])
    assert oms.next_check(now(0)) == at(13, 15)
    assert manager([], []).next_check(now(0)) is None


# ---- 收盤、預約單 ----


def test_close_drops_what_is_waiting_and_cancels_conditional_orders():
    """掛著的限價單由 Gateway 回報失效；留著的要求收盤就作廢。"""
    oms = working(manager([], []), [STOP, TARGET], position=1)
    oms.declare([STOP, LimitOrder(SELL, 2, 20_100)], now(1))
    assert oms.review(closed(1)).actions == [Cancel("1")]
    assert oms.on_report(OrderExpired(NOW, "2", TX.symbol), closed(1)) == NOTHING
    assert oms.review(now(1)) == NOTHING


def test_reserved_order_is_sent_at_the_next_open():
    oms = manager([], [])
    reserved = ReservedOrder(LimitOrder(BUY, 1, 19_900.5))
    assert oms.declare([reserved], closed(0)) == NOTHING
    assert oms.review(closed(0)) == NOTHING
    assert oms.review(now(0)).actions == [submit("1", BID)]
    assert oms.review(now(0)) == NOTHING


def test_reserved_order_is_checked_against_the_rules_at_the_open():
    oms = manager([], [EquityAsSwitch("risk")])
    oms.declare([ReservedOrder(MarketOrder(BUY, 1))], closed(0))
    result = oms.review(now(0, Limit.REDUCE_ONLY))
    assert result.actions == []
    assert [b.order for b in result.blocked] == [MarketOrder(BUY, 1)]


def test_only_reserved_orders_are_taken_after_the_close():
    reserved = ReservedOrder(MarketOrder(BUY, 1))
    for s, order, reason in [
        (closed(0), BID, "market is closed"),
        (now(0), reserved, "reserved orders are only accepted after the close"),
    ]:
        result = manager([], []).declare([order], s)
        assert result.actions == []
        assert result.blocked == [(NOW, order, reason)]


def test_next_check_only_looks_forward():
    """門檻那一刻已經看過了，不再排同一個時刻。"""
    rule = FlatBeforeClose(
        no_new_within=timedelta(minutes=15),
        flatten_within=timedelta(minutes=5),
        sections=frozenset({"day"}),
    )
    oms = manager([rule], [])
    s = situation(TX, at(13, 30), 0, NORMAL, price=None, section=DAY_SECTION)
    assert oms.next_check(s) == at(13, 40)
    at_open = situation(TX, OPEN, 0, NORMAL, price=None, section=DAY_SECTION)
    assert oms.next_check(at_open) == at(13, 30)
