"""
看委託內容的函式，不分原生單、條件單。委託本身只是資料（messages/order.py），怎麼看是策略端的事。
"""

from dataclasses import replace

from engine.messages.order import ConditionalOrder, ExchangeOrder, Order


def may_send(order: Order) -> tuple[ExchangeOrder, ...]:
    """這張單可能送到交易所的每一張：原生單是自己，條件單是每一腳。二擇一只會送出其中一張。"""
    if isinstance(order, ConditionalOrder):
        return tuple(leg.order for leg in order.legs)
    return (order,)


def capped(order: Order, qty: int) -> Order:
    """口數最多 `qty`；條件單每一腳都是。"""
    if isinstance(order, ConditionalOrder):
        legs = tuple(replace(g, order=capped(g.order, qty)) for g in order.legs)
        return replace(order, legs=legs)
    return replace(order, qty=min(order.qty, qty))
