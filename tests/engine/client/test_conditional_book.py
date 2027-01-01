"""扣著的條件單：碰到哪個價格放出哪一腳。"""

import pytest

from engine.client.executor.conditional_book import ConditionalBook
from engine.client.shared.action import Cancel, Replace, Submit, Triggered
from engine.client.shared.order_intent import (
    ConditionalOrder,
    Cross,
    Leg,
    LimitOrder,
    MarketOrder,
    PriceTouch,
)
from engine.messages.market import Trade
from engine.messages.order.order import Side
from tests.engine.client.samples import CLOSE, DAY, DAY_SECTION, at, situation
from tests.engine.samples import TX

SELL = Side.SELL
STOP = Leg(PriceTouch(19_900, Cross.DOWN), MarketOrder(SELL, 1, tag="stop"))
TARGET = Leg(PriceTouch(20_100, Cross.UP), LimitOrder(SELL, 1, 20_100, tag="target"))


def one(leg: Leg) -> ConditionalOrder:
    return ConditionalOrder((leg,), one_cancels_others=False)


def submit(order_id: str, order) -> Submit:
    return Submit(order_id, order, keep_trying=False, trigger_price=None)


def touch(book: ConditionalBook, price: float, now=at(9, 0)) -> list[Triggered]:
    trade = Trade(now, TX.symbol, DAY, price, volume=1)
    s = situation(TX, now, position=1, equity=0, price=price, section=DAY_SECTION)
    return book.on_trade(trade, s)


@pytest.mark.parametrize(
    "leg, price, is_triggered",
    [
        (STOP, 19_901, False),
        (STOP, 19_900, True),  # 剛好碰到就算
        (STOP, 19_500, True),
        (TARGET, 20_099, False),
        (TARGET, 20_100, True),
        (TARGET, 20_500, True),
    ],
)
def test_touching_the_trigger(leg, price, is_triggered):
    book = ConditionalBook()
    book.on_actions([submit("1", one(leg))])
    expected = [Triggered("1", leg.order, leg.when.trigger)] if is_triggered else []
    assert touch(book, price) == expected
    assert touch(book, price) == []  # 放出去就不在簿子裡了


def test_one_leg_cancels_the_other():
    book = ConditionalBook()
    book.on_actions(
        [submit("1", ConditionalOrder((STOP, TARGET), one_cancels_others=True))]
    )
    assert [t.order.tag for t in touch(book, 20_100)] == ["target"]
    assert touch(book, 19_900) == []


def test_trade_at_the_closing_instant_does_not_trigger():
    book = ConditionalBook()
    book.on_actions([submit("1", one(STOP))])
    assert touch(book, 19_000, now=CLOSE) == []


def test_replace_and_cancel_take_effect_at_once():
    book = ConditionalBook()
    book.on_actions([submit("1", one(STOP)), submit("2", one(STOP))])
    lower = Leg(PriceTouch(19_800, Cross.DOWN), STOP.order)
    assert book.on_actions([Replace("1", one(lower)), Cancel("2")]) == []
    assert touch(book, 19_850) == []
    assert [t.order_id for t in touch(book, 19_800)] == ["1"]
    with pytest.raises(ValueError, match="already triggered or canceled"):
        book.on_actions([Replace("1", one(STOP))])


def test_other_actions_pass_through():
    actions = [
        submit("1", MarketOrder(SELL, 1)),
        Replace("2", LimitOrder(SELL, 1, 20_000)),
        Cancel("3"),
    ]
    assert ConditionalBook().on_actions(actions) == actions
