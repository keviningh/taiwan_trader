"""
策略端的單：給策略用的建立函式，與 OMS 用的規則（槽位、對齊網格、可能送出的單、口數上限）。

訊息本身（`engine.messages.order`）只是資料；這些規則是策略端自己的。有效期間現在只支援 ROD，建立函式直接用它。
"""

from collections.abc import Hashable
from dataclasses import replace

from common.products import TickTable
from engine.messages.order import (
    ConditionalOrder,
    Cross,
    ExchangeOrder,
    Leg,
    NextOpen,
    Order,
    OrderType,
    PriceTouch,
    Side,
    TimeInForce,
)

# ---- 建立函式 ----


def market_order(side: Side, qty: int, tag: str = "") -> ExchangeOrder:
    return ExchangeOrder(OrderType.MARKET, side, qty, None, TimeInForce.ROD, tag)


def limit_order(side: Side, qty: int, price: float, tag: str = "") -> ExchangeOrder:
    return ExchangeOrder(OrderType.LIMIT, side, qty, price, TimeInForce.ROD, tag)


def touch(trigger: float, cross: Cross, order: ExchangeOrder) -> ConditionalOrder:
    """觸價（停損、停利）：價格往 `cross` 碰到 `trigger` 就送出 `order`。"""
    return ConditionalOrder((Leg(PriceTouch(trigger, cross), order),), False)


def oca(*legs: ConditionalOrder) -> ConditionalOrder:
    """二擇一：幾張觸價合成一張，一腳送出、其他腳作廢。"""
    return ConditionalOrder(tuple(leg.legs[0] for leg in legs), True)


def reserved(order: ExchangeOrder) -> ConditionalOrder:
    """預約單：盤外送，下一節開盤才送到交易所。"""
    return ConditionalOrder((Leg(NextOpen(), order),), False)


# ---- OMS 用的規則 ----


def slot(order: Order) -> Hashable:
    """
    宣告與在外的單比對時，認「同一張」的身分：同一種單、同一個方向是同一張，內容不同就是改單。
    同一個方向的停損與停利是兩張，所以觸價方向也算；二擇一是每一腳合起來。
    """
    if isinstance(order, ExchangeOrder):
        return order.type, order.side
    if order.one_cancels_others:
        return "oca", tuple(_leg_slot(leg) for leg in order.legs)
    return _leg_slot(order.legs[0])


def _leg_slot(leg: Leg) -> Hashable:
    if isinstance(leg.when, PriceTouch):
        return "touch", leg.order.type, leg.order.side, leg.when.cross
    return "reserved", leg.order.type, leg.order.side


def may_send(order: Order) -> tuple[ExchangeOrder, ...]:
    """這張單可能送到交易所的每一張。"""
    if isinstance(order, ExchangeOrder):
        return (order,)
    return tuple(leg.order for leg in order.legs)


def aligned(order: Order, ticks: TickTable) -> Order:
    """
    價格對齊網格，往對自己不利的那一邊：限價買往下、賣往上；觸發價往上碰的往上、往下碰的往下。
    """
    if isinstance(order, ExchangeOrder):
        if order.type is OrderType.MARKET:
            return order
        return replace(order, price=ticks.snap(order.price, up=order.side is Side.SELL))
    legs = []
    for leg in order.legs:
        when = leg.when
        if isinstance(when, PriceTouch):
            up = when.cross is Cross.UP
            when = replace(when, trigger=ticks.snap(when.trigger, up=up))
        legs.append(Leg(when, aligned(leg.order, ticks)))
    return replace(order, legs=tuple(legs))


def capped(order: Order, qty: int) -> Order:
    """口數最多 `qty`；條件單每一腳都砍。"""
    if isinstance(order, ExchangeOrder):
        return replace(order, qty=min(order.qty, qty))
    legs = tuple(replace(leg, order=capped(leg.order, qty)) for leg in order.legs)
    return replace(order, legs=legs)
