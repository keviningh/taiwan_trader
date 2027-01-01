"""策略想要的單：哪些寫法不行、口數怎麼縮、算不算只減倉。"""

import pytest

from engine.client.shared.order_intent import (
    ConditionalOrder,
    Cross,
    Leg,
    LimitOrder,
    MarketOrder,
    PriceTouch,
    ReservedOrder,
    only_reduces,
)
from engine.messages.order.order import Side

BUY, SELL = Side.BUY, Side.SELL
STOP = Leg(PriceTouch(19_900, Cross.DOWN), MarketOrder(SELL, 2, tag="stop"))
TARGET = Leg(PriceTouch(20_100, Cross.UP), LimitOrder(SELL, 3, 20_100, tag="target"))
EITHER = ConditionalOrder((STOP, TARGET), one_cancels_others=True)


@pytest.mark.parametrize("qty", [0, -1])
def test_qty_must_be_positive(qty):
    with pytest.raises(ValueError, match="qty must be positive"):
        MarketOrder(BUY, qty)


@pytest.mark.parametrize(
    "legs, one_cancels_others", [((), False), ((STOP,), True), ((STOP, TARGET), False)]
)
def test_legs_and_one_cancels_others_must_agree(legs, one_cancels_others):
    with pytest.raises(ValueError, match="leg"):
        ConditionalOrder(legs, one_cancels_others)


def test_capped_lowers_every_leg_and_keeps_the_rest():
    assert MarketOrder(BUY, 2, tag="a").capped(5) == MarketOrder(BUY, 2, tag="a")
    assert [o.qty for o in EITHER.capped(1).may_send] == [1, 1]
    assert EITHER.capped(1).legs[0].when == STOP.when
    reserved = ReservedOrder(LimitOrder(BUY, 3, 20_000, tag="a"))
    assert reserved.capped(1) == ReservedOrder(LimitOrder(BUY, 1, 20_000, tag="a"))


@pytest.mark.parametrize(
    "order, position, expected",
    [
        (MarketOrder(SELL, 2), 2, True),
        (MarketOrder(SELL, 3), 2, False),  # 會反向
        (MarketOrder(BUY, 1), 2, False),
        (MarketOrder(SELL, 1), 0, False),
        (MarketOrder(BUY, 1), -2, True),
        (EITHER, 3, True),  # 每一腳都要
        (EITHER, 2, False),
    ],
)
def test_only_reduces(order, position, expected):
    assert only_reduces(order, position) is expected
