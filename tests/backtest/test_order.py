"""
委託的詞彙 `model.order`：統稱 `Order` 與各種單。

OMS 的宣告式 diff 靠這裡的兩件事認單（決策 #27）：`slot` 決定「是不是同一張」、
相等比較決定「內容有沒有變」。這兩件錯了不會報錯，只會多開單或該改的沒改。
"""

from datetime import datetime

import pytest
from model.order import (
    Cross,
    LimitOrder,
    MarketOrder,
    OCAOrder,
    Order,
    OrderSide,
    Released,
    ReservedOrder,
    TouchOrder,
)

from tests.backtest.helpers import make_bar

BUY, SELL = OrderSide.BUY, OrderSide.SELL
#   low 90 ---- open 100 ---- close 105 ---- high 110
BAR = make_bar(datetime(2026, 8, 3, 9, 0), open=100.0, high=110.0, low=90.0, close=105.0)


def test_order_is_only_the_family_name():
    """`Order` 是統稱，直接建一張「不知道是哪一種」的單沒有意義。"""
    with pytest.raises(TypeError, match="統稱"):
        Order()


@pytest.mark.parametrize(
    "build",
    [
        lambda: MarketOrder(side=BUY, qty=0),
        lambda: LimitOrder(side=BUY, qty=-1, price=100.0),
        lambda: TouchOrder(
            trigger=100.0,
            cross=Cross.UP,
            order=MarketOrder(side=BUY, qty=0),
        ),
    ],
    ids=["market", "limit", "stop_inner"],
)
def test_qty_must_be_positive(build):
    """方向由 side 表示，口數恆為正 —— 帶號口數是 `signed_qty` 推出來的。"""
    with pytest.raises(ValueError, match="qty"):
        build()


def test_stop_takes_side_qty_and_tag_from_the_order_inside():
    """停損的方向、口數、tag 只有一個來源：觸發後要送出的那張。"""
    inner = MarketOrder(side=SELL, qty=3, tag="exitlong")
    stop = TouchOrder(trigger=95.0, cross=Cross.DOWN, order=inner)
    assert (stop.side, stop.qty, stop.tag, stop.signed_qty) == (SELL, 3, "exitlong", -3)
    assert not stop.is_buy


def test_stop_sends_only_a_market_or_a_limit():
    """交易所看得懂的就這兩種 —— 停損裡再包停損是送不出去的。"""
    inner = TouchOrder(
        trigger=100.0,
        cross=Cross.UP,
        order=MarketOrder(side=BUY, qty=1),
    )
    with pytest.raises(TypeError, match="市價或限價"):
        TouchOrder(trigger=105.0, cross=Cross.UP, order=inner)


def test_slot_is_the_kind_and_the_side():
    """
    同一種單、同一個方向是同一張 —— 價格不同是「改單」，不是另一張。種類或方向不同
    就是另一張：市價買和停損買可以同時在外。
    """
    assert LimitOrder(side=BUY, qty=1, price=99.0).slot == LimitOrder(
        side=BUY, qty=2, price=98.0
    ).slot
    slots = {
        MarketOrder(side=BUY, qty=1).slot,
        LimitOrder(side=BUY, qty=1, price=99.0).slot,
        TouchOrder(
            trigger=105.0,
            cross=Cross.UP,
            order=MarketOrder(side=BUY, qty=1),
        ).slot,
        TouchOrder(
            trigger=95.0,
            cross=Cross.DOWN,
            order=MarketOrder(side=SELL, qty=1),
        ).slot,
    }
    assert len(slots) == 4


def test_equal_means_same_kind_and_same_content():
    """OMS 用 `!=` 判斷要不要改單：內容全等才不動，連 tag 也算。"""
    assert MarketOrder(side=BUY, qty=1) == MarketOrder(side=BUY, qty=1)
    assert MarketOrder(side=BUY, qty=1) != MarketOrder(side=BUY, qty=1, tag="x")
    inner_market = MarketOrder(side=BUY, qty=1)
    inner_limit = LimitOrder(side=BUY, qty=1, price=106.0)
    assert TouchOrder(trigger=105.0, cross=Cross.UP, order=inner_market) != TouchOrder(
        trigger=105.0, cross=Cross.UP, order=inner_limit
    )


# ---------------------------------------------------------------- release（決策 #27）


@pytest.mark.parametrize(
    "order",
    [MarketOrder(side=BUY, qty=1), LimitOrder(side=SELL, qty=1, price=95.0)],
    ids=["market", "limit"],
)
def test_unconditional_orders_release_themselves(order):
    """沒有條件的單：這一根要送的就是自己，沒有「觸發那一刻」的價格。"""
    assert order.release(BAR) == Released(order, None)
    assert not order.is_conditional


@pytest.mark.parametrize(
    "side, trigger, price",
    [
        (BUY, 105.0, 105.0),  # 盤中漲到 105 那一刻送出
        (BUY, 95.0, 100.0),  # 開盤就越過：送出那一刻已經是開盤
        (SELL, 95.0, 95.0),
        (SELL, 105.0, 100.0),
    ],
    ids=["buy_intrabar", "buy_gap", "sell_intrabar", "sell_gap"],
)
def test_stop_releases_its_order_at_the_price_seen_when_triggered(side, trigger, price):
    inner = MarketOrder(side=side, qty=1)
    stop = TouchOrder(
        trigger=trigger, cross=Cross.UP if side == BUY else Cross.DOWN, order=inner
    )
    assert stop.is_conditional
    assert stop.release(BAR) == Released(inner, price)


@pytest.mark.parametrize("side, trigger", [(BUY, 110.01), (SELL, 89.99)], ids=["buy", "sell"])
def test_stop_not_crossed_releases_nothing(side, trigger):
    assert TouchOrder(
        trigger=trigger,
        cross=Cross.UP if side == OrderSide.BUY else Cross.DOWN,
        order=MarketOrder(side=side, qty=1),
    ).release(BAR) is None


@pytest.mark.parametrize(
    "side, cross, trigger, price",
    [
        (BUY, Cross.DOWN, 95.0, 95.0),  # 觸價買：跌到 95 那一刻送出
        (BUY, Cross.DOWN, 105.0, 100.0),  # 開盤就已經在 105 之下
        (SELL, Cross.UP, 105.0, 105.0),  # 觸價賣（多單停利）：漲到 105
        (SELL, Cross.UP, 95.0, 100.0),
    ],
    ids=["mit_buy_intrabar", "mit_buy_gap", "mit_sell_intrabar", "mit_sell_gap"],
)
def test_touch_follows_its_cross_not_its_side(side, cross, trigger, price):
    """觸價買是跌到才買、觸價賣是漲到才賣 —— 方向跟停損相反，所以從買賣推不出來。"""
    inner = MarketOrder(side=side, qty=1)
    assert TouchOrder(trigger=trigger, cross=cross, order=inner).release(BAR) == Released(
        inner, price
    )


@pytest.mark.parametrize(
    "side, cross, trigger",
    [(BUY, Cross.DOWN, 89.99), (SELL, Cross.UP, 110.01)],
    ids=["mit_buy", "mit_sell"],
)
def test_touch_not_reached_releases_nothing(side, cross, trigger):
    order = TouchOrder(trigger=trigger, cross=cross, order=MarketOrder(side=side, qty=1))
    assert order.release(BAR) is None


def test_stop_and_take_profit_on_the_same_side_are_two_orders():
    """多單的停損（跌到賣）與停利（漲到賣）同時在外：方向也是身分，不然 OMS 會當成改單。"""
    stop = TouchOrder(trigger=95.0, cross=Cross.DOWN, order=MarketOrder(side=SELL, qty=1))
    take = TouchOrder(trigger=110.0, cross=Cross.UP, order=MarketOrder(side=SELL, qty=1))
    assert stop.slot != take.slot


def test_may_send_lists_what_could_reach_the_exchange():
    """風控與口數規則看的是這些：一般單就是自己，觸價是觸發後送的那張。"""
    market = MarketOrder(side=BUY, qty=1)
    inner = LimitOrder(side=SELL, qty=2, price=95.0)
    assert market.may_send == (market,)
    assert inner.may_send == (inner,)
    assert TouchOrder(trigger=95.0, cross=Cross.DOWN, order=inner).may_send == (inner,)


# ---------------------------------------------------------------- OCA


def touch(trigger, cross, side, qty=1):
    return TouchOrder(trigger=trigger, cross=cross, order=MarketOrder(side=side, qty=qty))


STOP_SELL = touch(95.0, Cross.DOWN, SELL, qty=2)  # BAR 的低點 90 碰得到
BREAKOUT_BUY = touch(105.0, Cross.UP, BUY)  # BAR 的高點 110 碰得到


@pytest.mark.parametrize(
    "legs, error",
    [
        ((BREAKOUT_BUY,), ValueError),  # 一腳就用 TouchOrder
        ((BREAKOUT_BUY, MarketOrder(side=SELL, qty=1)), TypeError),  # 沒有條件的腳會立刻成立
    ],
    ids=["one_leg", "unconditional_leg"],
)
def test_oca_needs_two_or_more_touch_legs(legs, error):
    with pytest.raises(error):
        OCAOrder(legs=legs)


def test_oca_releases_the_first_leg_that_fires():
    """同一根好幾腳成立時送第一個 —— 順序就是優先順序（建議停損排第一）。"""
    oca = OCAOrder(legs=(STOP_SELL, BREAKOUT_BUY))
    assert oca.release(BAR) == STOP_SELL.release(BAR)  # 兩腳都碰到
    assert OCAOrder(legs=(BREAKOUT_BUY, STOP_SELL)).release(BAR) == BREAKOUT_BUY.release(BAR)

    only_up = make_bar(BAR.dt, open=100.0, high=110.0, low=98.0, close=105.0)
    assert oca.release(only_up) == BREAKOUT_BUY.release(only_up)
    quiet = make_bar(BAR.dt, open=100.0, high=101.0, low=99.0, close=100.0)
    assert oca.release(quiet) is None


@pytest.mark.parametrize("attr", ["side", "qty", "tag"])
def test_oca_has_no_single_side_qty_or_tag(attr):
    """一腳買一腳賣也可以，所以問不出單一的答案 —— 風控與口數規則看 may_send。"""
    oca = OCAOrder(legs=(STOP_SELL, BREAKOUT_BUY))
    with pytest.raises(TypeError, match="OCA"):
        getattr(oca, attr)


def test_oca_may_send_every_leg():
    oca = OCAOrder(legs=(STOP_SELL, BREAKOUT_BUY))
    assert oca.is_conditional
    assert oca.may_send == (STOP_SELL.order, BREAKOUT_BUY.order)


def test_oca_slot_is_the_slots_of_its_legs():
    """同樣結構、只是價位變了是同一張（改單）；腳的方向不同就是另一張。"""
    oca = OCAOrder(legs=(STOP_SELL, BREAKOUT_BUY))
    moved = OCAOrder(legs=(touch(94.0, Cross.DOWN, SELL, qty=2), touch(106.0, Cross.UP, BUY)))
    assert oca.slot == moved.slot
    reshaped = OCAOrder(legs=(STOP_SELL, touch(105.0, Cross.UP, SELL)))
    assert oca.slot != reshaped.slot


# ---------------------------------------------------------------- 預約單


def test_reserved_takes_side_qty_and_tag_from_the_order_inside():
    inner = LimitOrder(side=SELL, qty=2, price=95.0, tag="exit")
    reserved = ReservedOrder(inner)
    assert (reserved.side, reserved.qty, reserved.tag) == (SELL, 2, "exit")
    assert reserved.is_conditional and reserved.is_reserved
    assert reserved.may_send == (inner,)
    assert not inner.is_reserved and not BREAKOUT_BUY.is_reserved


def test_reserved_sends_only_a_market_or_a_limit():
    """預約觸價先不做：裡面放觸價的話，送出之後還要再扣一次。"""
    with pytest.raises(TypeError, match="市價或限價"):
        ReservedOrder(BREAKOUT_BUY)


def test_reserved_releases_its_order_at_the_open_of_the_first_bar():
    """沒有價格條件：券商只在盤外收它，扣著之後看到的第一根就是下一節開盤。"""
    inner = MarketOrder(side=BUY, qty=1)
    assert ReservedOrder(inner).release(BAR) == Released(inner, 100.0)


def test_reserved_aligns_the_order_inside():
    def snap(price, up):
        return float(int(price) + (1 if up else 0))

    reserved = ReservedOrder(LimitOrder(side=BUY, qty=1, price=99.5)).aligned(snap)
    assert reserved == ReservedOrder(LimitOrder(side=BUY, qty=1, price=99.0))  # 限價買往下


# ---------------------------------------------------------------- 砍口數（只准減倉）


@pytest.mark.parametrize("qty, cap, expected", [(3, 2, 2), (2, 5, 2)], ids=["cut", "already_under"])
def test_capped_never_raises_the_qty(qty, cap, expected):
    assert MarketOrder(side=SELL, qty=qty).capped(cap).qty == expected


def test_capped_keeps_everything_but_the_qty():
    limit = LimitOrder(side=SELL, qty=3, price=95.0, tag="exit")
    assert limit.capped(1) == LimitOrder(side=SELL, qty=1, price=95.0, tag="exit")


def test_capped_reaches_the_order_inside():
    """觸價、預約砍裡面那張；OCA 每一腳各自砍 —— 方向、口數只有一個來源。"""
    assert STOP_SELL.capped(1) == touch(95.0, Cross.DOWN, SELL, qty=1)
    assert ReservedOrder(MarketOrder(side=SELL, qty=3)).capped(1) == ReservedOrder(MarketOrder(side=SELL, qty=1))
    oca = OCAOrder(legs=(STOP_SELL, touch(110.0, Cross.UP, SELL, qty=2)))
    assert [leg.qty for leg in oca.capped(1).legs] == [1, 1]
