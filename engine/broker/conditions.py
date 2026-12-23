"""
條件單的條件：哪一腳成立了。

- 觸價：往上碰是成交價 ≥ 觸發價，往下碰是 ≤。多腳照腳的順序，第一個成立的那腳送出。
- 預約單：那個合約下一節開盤。
"""

from engine.messages.order import ConditionalOrder, Cross, Leg, NextOpen, PriceTouch


def touched(order: ConditionalOrder, price: float) -> Leg | None:
    """成交價 `price` 讓哪一腳成立；都沒有回 None。"""
    for leg in order.legs:
        when = leg.when
        if isinstance(when, PriceTouch) and (
            price >= when.trigger if when.cross is Cross.UP else price <= when.trigger
        ):
            return leg
    return None


def is_reserved(order: ConditionalOrder) -> bool:
    """預約單：一腳，條件是下一節開盤。"""
    return isinstance(order.legs[0].when, NextOpen)


def shape_error(order: ConditionalOrder) -> str:
    """這張條件單的組成不支援的理由；空字串是可以。"""
    kinds = {type(leg.when) for leg in order.legs}
    if NextOpen in kinds and len(order.legs) > 1:
        return "預約單只能一腳"
    if kinds - {PriceTouch, NextOpen}:
        return f"不支援的條件：{kinds}"
    return ""
