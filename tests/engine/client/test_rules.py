"""每一條規則的門檻，和一組規則怎麼合起來。"""

from datetime import date, datetime, timedelta

import pytest

from common.sessions import DatedSection
from engine.client.rules.before_close import FlatBeforeClose
from engine.client.rules.daily_loss import DailyLossLimit
from engine.client.rules.position import MarginRule, MaxLeverage, MaxPosition
from engine.client.rules.rule import Rule, RuleSet
from engine.client.shared.order_intent import (
    ConditionalOrder,
    Cross,
    Leg,
    LimitOrder,
    MarketOrder,
    PriceTouch,
)
from engine.client.shared.restriction import Limit, Restriction
from engine.messages.order.order import Side
from tests.engine.client.samples import CLOSE, DAY, DAY_SECTION, at, situation
from tests.engine.samples import STOCK, TX

BUY, SELL = Side.BUY, Side.SELL
NIGHT = DatedSection("night", datetime(2026, 7, 6, 15), datetime(2026, 7, 7, 5))


def limit_of(restriction: Restriction | None) -> Limit | None:
    return None if restriction is None else restriction.limit


# ---- 收盤前平倉 ----

FLAT = FlatBeforeClose(
    no_new_within=timedelta(minutes=15),
    flatten_within=timedelta(minutes=5),
    sections=frozenset({"day"}),
)


@pytest.mark.parametrize(
    "now, limit, next_check",
    [
        (at(13, 29, 59), None, at(13, 30)),
        (at(13, 30), Limit.REDUCE_ONLY, at(13, 40)),
        (at(13, 39, 59), Limit.REDUCE_ONLY, at(13, 40)),
        (at(13, 40), Limit.FLATTEN, None),
        (CLOSE, Limit.FLATTEN, None),
    ],
)
def test_flat_before_close(now, limit, next_check):
    s = situation(TX, now, position=1, equity=0, price=None, section=DAY_SECTION)
    assert limit_of(FLAT.limit(s)) is limit
    assert FLAT.next_check(s) == next_check


def test_flatten_may_start_as_soon_as_new_orders_stop():
    five = timedelta(minutes=5)
    rule = FlatBeforeClose(
        no_new_within=five, flatten_within=five, sections=frozenset({"day"})
    )
    s = situation(TX, at(13, 40), 1, equity=0, price=None, section=DAY_SECTION)
    assert limit_of(rule.limit(s)) is Limit.FLATTEN


@pytest.mark.parametrize("section, now", [(NIGHT, at(4, 59)), (None, at(6, 0))])
def test_flat_before_close_only_in_its_sections(section, now):
    s = situation(TX, now, position=1, equity=0, price=None, section=section)
    assert FLAT.limit(s) is None
    assert FLAT.next_check(s) is None


# ---- 部位上限：最壞的部位 ----

STOP_OR_TARGET = ConditionalOrder(
    (
        Leg(PriceTouch(19_900, Cross.DOWN), MarketOrder(SELL, 1)),
        Leg(PriceTouch(20_100, Cross.UP), LimitOrder(SELL, 1, 20_100)),
    ),
    one_cancels_others=True,
)


@pytest.mark.parametrize(
    "position, others, order, worst",
    [
        (0, [], MarketOrder(BUY, 1), None),
        (0, [MarketOrder(BUY, 1)], LimitOrder(BUY, 1, 20_000), 2),
        (0, [MarketOrder(BUY, 1)], MarketOrder(SELL, 1), None),  # 兩邊分開看
        (1, [], MarketOrder(SELL, 2), None),  # 反手之後是 -1
        (1, [MarketOrder(SELL, 2)], LimitOrder(SELL, 1, 20_100), 2),
        (3, [], MarketOrder(SELL, 1), None),  # 已經超過了，減倉還是收
        (1, [STOP_OR_TARGET], MarketOrder(SELL, 1), None),  # 二擇一只算一腳
        (1, [STOP_OR_TARGET], MarketOrder(SELL, 2), 2),
    ],
)
def test_max_position_assumes_everything_out_there_fills(
    position, others, order, worst
):
    s = situation(TX, at(9, 0), position, equity=0, price=20_000, section=DAY_SECTION)
    reason = "" if worst is None else f"worst-case position {worst} exceeds the limit 1"
    assert MaxPosition(max_position=1).refuse(order, others, s) == reason


# ---- 槓桿 ----


@pytest.mark.parametrize(
    "position, order, price, refused",
    [
        (0, MarketOrder(BUY, 2000), 500, False),  # 剛好 100 萬
        (0, MarketOrder(BUY, 2001), 500, True),
        (1000, MarketOrder(BUY, 1001), 500, True),
        (3000, MarketOrder(SELL, 1000), 500, False),  # 超過了，減倉還是收
        (0, MarketOrder(BUY, 1), None, True),  # 還沒有價格，算不出來
    ],
)
def test_max_leverage(position, order, price, refused):
    s = situation(
        STOCK,
        at(9, 0),
        position,
        equity=1_000_000,
        price=price,
        section=DAY_SECTION,
    )
    assert bool(MaxLeverage(max_leverage=1.0).refuse(order, [], s)) is refused


@pytest.mark.parametrize("equity, refused", [(4_000_000, False), (3_999_999, True)])
def test_max_leverage_counts_the_multiplier(equity, refused):
    """台指期一口是 20,000 × 200 = 400 萬。"""
    s = situation(TX, at(9, 0), 0, equity, price=20_000, section=DAY_SECTION)
    rule = MaxLeverage(max_leverage=1.0)
    assert bool(rule.refuse(MarketOrder(BUY, 1), [], s)) is refused


# ---- 保證金：每口 10 萬 ----

MARGIN = MarginRule(no_new_ratio=1.0, flatten_ratio=0.5)


@pytest.mark.parametrize(
    "position, equity, limit",
    [
        (1, 100_000, None),
        (1, 99_999, Limit.REDUCE_ONLY),
        (-2, 199_999, Limit.REDUCE_ONLY),
        (1, 50_000, Limit.REDUCE_ONLY),
        (1, 49_999, Limit.FLATTEN),
        (1, -1, Limit.FLATTEN),
        (0, 100_000, None),
        (0, 99_999, Limit.HALT),  # 空手，一口都開不了
    ],
)
def test_margin_level(position, equity, limit):
    s = situation(TX, at(9, 0), position, equity, price=20_000, section=DAY_SECTION)
    assert limit_of(MARGIN.limit(s)) is limit


@pytest.mark.parametrize(
    "position, others, order, refused",
    [
        (0, [], MarketOrder(BUY, 2), False),
        (0, [], MarketOrder(BUY, 3), True),
        (0, [MarketOrder(BUY, 1)], MarketOrder(BUY, 2), True),
        (3, [], MarketOrder(SELL, 3), False),  # 保證金越不夠，越要能出場
        (3, [], MarketOrder(SELL, 6), False),  # 反手到 -3，沒有比現在大
        (3, [], MarketOrder(SELL, 7), True),
    ],
)
def test_margin_after_the_order_fills(position, others, order, refused):
    s = situation(
        TX,
        at(9, 0),
        position,
        equity=200_000,
        price=20_000,
        section=DAY_SECTION,
    )
    assert bool(MARGIN.refuse(order, others, s)) is refused


# ---- 單日虧損 ----


def test_daily_loss_lasts_until_the_next_trading_day():
    rule = DailyLossLimit(max_loss=50_000)

    def limit(day: date, equity: float, position: int) -> Limit | None:
        return limit_of(
            rule.limit(
                situation(
                    TX,
                    at(9, 0),
                    position,
                    equity,
                    price=20_000,
                    section=DAY_SECTION,
                    trading_date=day,
                )
            )
        )

    assert limit(DAY, 2_000_000, position=0) is None
    assert limit(DAY, 1_950_001, position=1) is None
    assert limit(DAY, 1_950_000, position=1) is Limit.FLATTEN
    assert limit(DAY, 1_990_000, position=0) is Limit.HALT  # 賺回來也不解除
    tomorrow = date(2026, 7, 8)
    assert limit(tomorrow, 1_990_000, position=0) is None  # 從今天的權益重算
    assert limit(tomorrow, 1_941_000, position=1) is None


# ---- 門檻寫錯 ----


@pytest.mark.parametrize(
    "build",
    [
        lambda: FlatBeforeClose(
            no_new_within=timedelta(minutes=5),
            flatten_within=timedelta(minutes=15),
            sections=frozenset({"day"}),
        ),
        lambda: FlatBeforeClose(
            no_new_within=timedelta(minutes=5),
            flatten_within=timedelta(0),
            sections=frozenset({"day"}),
        ),
        lambda: FlatBeforeClose(
            no_new_within=timedelta(minutes=15),
            flatten_within=timedelta(minutes=5),
            sections=frozenset(),
        ),
        lambda: MaxPosition(max_position=0),
        lambda: MaxLeverage(max_leverage=0),
        lambda: MarginRule(no_new_ratio=0.5, flatten_ratio=0.5),
        lambda: MarginRule(no_new_ratio=1.0, flatten_ratio=0),
        lambda: DailyLossLimit(max_loss=0),
    ],
)
def test_impossible_thresholds_are_rejected(build):
    with pytest.raises(ValueError, match="must be|at least one"):
        build()


# ---- 一組規則 ----


class Fixed(Rule):
    """永遠給同樣的答案。"""

    def __init__(
        self, limit: Limit | None, tag: str, refusal: str, check: datetime | None
    ) -> None:
        self._limit, self._tag = limit, tag
        self._refusal, self._check = refusal, check

    def limit(self, s):
        return self._limit and Restriction(self._limit, self._tag, reason="")

    def refuse(self, order, others, s):
        return self._refusal

    def next_check(self, s):
        return self._check


def test_rule_set_takes_the_strictest_the_first_refusal_and_the_earliest_check():
    rules = RuleSet(
        [
            Fixed(Limit.REDUCE_ONLY, "a", refusal="", check=at(10, 0)),
            Fixed(Limit.HALT, "b", refusal="b says no", check=None),
            Fixed(Limit.HALT, "c", refusal="c says no", check=at(9, 30)),
        ]
    )
    s = situation(TX, at(9, 0), position=0, equity=0, price=None, section=DAY_SECTION)
    assert rules.strictest(s).tag == "b"  # 一樣嚴取前面的
    assert rules.refuse(MarketOrder(BUY, 1), [], s) == "b says no"
    assert rules.next_check(s) == at(9, 30)
    empty = RuleSet([])
    assert empty.strictest(s) is None
    assert empty.refuse(MarketOrder(BUY, 1), [], s) == ""
    assert empty.next_check(s) is None


def test_rule_set_does_not_share_state_with_the_rule_it_was_given():
    """同一個規則物件給兩次執行，前一次的虧損不能留到下一次。"""
    rule = DailyLossLimit(max_loss=1)
    for _ in range(2):
        rules = RuleSet([rule])
        start, later = (
            situation(
                TX,
                at(9, 0),
                position=0,
                equity=equity,
                price=None,
                section=DAY_SECTION,
            )
            for equity in (100, 50)
        )
        assert rules.strictest(start) is None
        assert rules.strictest(later).limit is Limit.HALT
