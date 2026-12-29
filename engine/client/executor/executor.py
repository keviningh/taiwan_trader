"""
執行器：把策略端的單轉成交易所收的單，補上有效期間、帳戶、商品。上匯流排的委託只從這裡產生。

排在條件單後面，條件單放出來的單也從這裡走。不決定該不該有這張單，那是 OMS 的事。
還沒做：市價單沒有全部成交時補送、大單切開。
"""

from datetime import datetime

from engine.client.shared.action import Action, Cancel, Replace, Submit
from engine.client.shared.order_intent import LimitOrder, MarketOrder
from engine.messages.order.order import Order, OrderType, TimeInForce
from engine.messages.order.request import (
    CancelOrder,
    NewOrder,
    OrderRequest,
    ReplaceOrder,
)


class Executor:
    def __init__(self, account: str, symbol: str) -> None:
        self._account = account
        self._symbol = symbol

    def on_action(self, action: Action, now: datetime) -> list[OrderRequest]:
        """要送去 Gateway 的請求。之後會切單，所以回傳一串。"""
        head = now, action.order_id, self._account, self._symbol
        match action:
            case Submit():
                return [NewOrder(*head, self._to_exchange(action.order))]
            case Replace():
                return [ReplaceOrder(*head, self._to_exchange(action.order))]
            case Cancel():
                return [CancelOrder(*head)]

    @staticmethod
    def _to_exchange(order: MarketOrder | LimitOrder) -> Order:
        """有效期間照期交所的規定：市價單 IOC、限價單 ROD。"""
        match order:
            case MarketOrder():
                kind, price, tif = OrderType.MARKET, None, TimeInForce.IOC
            case LimitOrder():
                kind, price, tif = OrderType.LIMIT, order.price, TimeInForce.ROD
            case _:
                raise TypeError(
                    f"a conditional order must be released by ConditionalBook first: {order!r}"
                )
        return Order(kind, order.side, order.qty, price, tif)
