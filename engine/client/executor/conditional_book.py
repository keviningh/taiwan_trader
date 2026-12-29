"""
扣著條件單的簿子：價格碰到就放出那一腳。沒碰到之前單都在自己的程式裡，改和撤馬上生效，不用等回報。

放出來的先交給 OMS 記成已觸發，再由 OMS 送出去，所以 OMS 不會去改一張已經觸發的單。
收盤時由 OMS 撤掉還扣著的，這裡不管開收盤。還沒做：預約單（`NextOpen`）。
"""

from engine.client.shared.action import Action, Cancel, Replace, Submit, Triggered
from engine.client.shared.order_intent import ConditionalOrder, Cross, Leg, NextOpen
from engine.client.shared.situation import Situation
from engine.messages.market import Trade


class ConditionalBook:
    def __init__(self) -> None:
        self._orders: dict[str, ConditionalOrder] = {}  # 單號 -> 待觸發的單，照送來先後

    def on_actions(self, actions: list[Action]) -> list[Action]:
        """OMS 要做的事。條件單在這裡處理完，其他的原樣交出去。"""
        others = []
        for action in actions:
            match action:
                case Submit(order_id, ConditionalOrder() as order):
                    self._check(order)
                    self._orders[order_id] = order
                case Replace(order_id, ConditionalOrder() as order):
                    if order_id not in self._orders:
                        raise ValueError(f"{order_id} is already triggered or canceled")
                    self._check(order)
                    self._orders[order_id] = order  # 先後不變
                case Cancel(order_id) if order_id in self._orders:
                    del self._orders[order_id]
                case _:
                    others.append(action)
        return others

    def on_trade(self, trade: Trade, s: Situation) -> list[Triggered]:
        """這一筆讓哪些單觸發。收盤那一刻的成交不算，Gateway 那時已經不收單了。"""
        if not s.is_open:
            return []
        triggered = []
        for order_id, order in list(self._orders.items()):
            leg = self._touched(order, trade.price)
            if leg is not None:
                del self._orders[order_id]
                triggered.append(Triggered(order_id, leg.order))
        return triggered

    @staticmethod
    def _touched(order: ConditionalOrder, price: float) -> Leg | None:
        """這個價格碰到哪一腳：往上碰是 ≥、往下碰是 ≤。同時碰到好幾腳取第一腳。"""
        for leg in order.legs:
            up = leg.when.cross is Cross.UP
            if price >= leg.when.trigger if up else price <= leg.when.trigger:
                return leg
        return None

    @staticmethod
    def _check(order: ConditionalOrder) -> None:
        if any(isinstance(leg.when, NextOpen) for leg in order.legs):
            raise NotImplementedError(f"NextOpen orders are not supported yet: {order}")
