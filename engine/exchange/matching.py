"""
一筆成交對一張單：成不成交、成交在什麼價。

- 市價：成交在這一筆的價格，往不利的方向加滑價（沿著網格走幾跳）。
- 限價：價格碰到就成交，成交在這一筆的價格；不看量、全部成交（永遠排第一個）。
"""

from common.products import TickTable
from engine.messages.order import ExchangeOrder, OrderType, Side


def fill_price(
    order: ExchangeOrder, price: float, ticks: TickTable, slippage_ticks: int
) -> float | None:
    """這張單碰到成交價 `price` 成交在多少；不成交回 None。"""
    if order.type is OrderType.MARKET:
        return ticks.step(price, order.side * slippage_ticks)
    if order.side is Side.BUY:
        return price if price <= order.price else None
    return price if price >= order.price else None
