"""
OMS 手上的一張委託：內容加上單號和狀態。只有 OMS 改它：送出請求時標成在路上，之後照回報更新。

回報的先後不能假設：成交可能比接單先到；撤單、改單還在路上時，單也可能先成交或失效。
"""

from dataclasses import replace
from enum import Enum

from engine.client.order_content import capped
from engine.messages.order import ConditionalOrder, Order
from engine.messages.report import (
    OrderAccepted,
    OrderCanceled,
    OrderExpired,
    OrderFilled,
    OrderRejected,
    OrderReplaced,
    OrderReplaceRejected,
    Report,
)


class OrderStatus(Enum):
    """委託狀態，取 FIX `OrdStatus` 的子集。"""

    # 請求在路上
    PENDING_NEW = "pending_new"
    PENDING_REPLACE = "pending_replace"
    PENDING_CANCEL = "pending_cancel"
    # 在外面
    NEW = "new"
    PARTIALLY_FILLED = "partially_filled"
    # 結束
    FILLED = "filled"
    CANCELED = "canceled"
    REJECTED = "rejected"
    EXPIRED = "expired"


_AMENDABLE = frozenset({OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED})
_CHANGING = frozenset({OrderStatus.PENDING_REPLACE, OrderStatus.PENDING_CANCEL})
_ENDED = frozenset(
    {
        OrderStatus.FILLED,
        OrderStatus.CANCELED,
        OrderStatus.REJECTED,
        OrderStatus.EXPIRED,
    }
)


class ClientOrder:
    def __init__(self, order_id: str, order: Order) -> None:
        self.id = order_id
        self.order = order  # 目前生效的內容，口數是原本的
        self.status = OrderStatus.PENDING_NEW
        # 出場單：宣告時只會減少部位。部位變了，口數要跟著縮小，不然會變成反向開倉
        self.is_exit = False
        self._leaves_qty: int | None = None  # 還沒成交的口數；沒成交過是 None
        self._replacement: Order | None = None  # 在路上的改單要換成的內容

    @property
    def remaining(self) -> Order:
        """還沒成交的部分：口數是剩下的。策略看著部位宣告，要跟這個比。"""
        return self._unfilled(self.order)

    @property
    def target(self) -> Order:
        """請求都成功的話會是什麼內容：改單在路上就是新的，不然就是現在的。口數是剩下的。"""
        return self._unfilled(self._replacement or self.order)

    def _unfilled(self, order: Order) -> Order:
        return order if self._leaves_qty is None else capped(order, self._leaves_qty)

    @property
    def worst_case(self) -> Order:
        """
        算最壞部位用的內容。條件單的改單還在路上時，成交的可能是舊的、也可能是新的，每一腳取口數大的；
        原生單改單不改口數，看剩下的就好。
        """
        new = self._replacement
        if not isinstance(new, ConditionalOrder):
            return self.remaining
        legs = tuple(
            max(old_leg, new_leg, key=lambda leg: leg.order.qty)
            for old_leg, new_leg in zip(self.remaining.legs, new.legs, strict=True)
        )
        return replace(new, legs=legs)

    @property
    def is_partially_filled(self) -> bool:
        return bool(self._leaves_qty)

    @property
    def is_open(self) -> bool:
        """還沒結束，請求在路上的也算。"""
        return self.status not in _ENDED

    @property
    def is_changing(self) -> bool:
        """改單或撤單在路上，還沒有結果。"""
        return self.status in _CHANGING

    @property
    def can_amend(self) -> bool:
        """沒有請求在路上：可以改單、撤單。"""
        return self.status in _AMENDABLE

    # ---- 送出請求 ----

    def request_replace(self, order: Order) -> None:
        self._request(OrderStatus.PENDING_REPLACE)
        self._replacement = order

    def request_cancel(self) -> None:
        self._request(OrderStatus.PENDING_CANCEL)

    def _request(self, status: OrderStatus) -> None:
        if not self.can_amend:
            raise ValueError(f"委託 {self.id} 是 {self.status.name}，不能改單或撤單")
        self.status = status

    # ---- 收到回報 ----

    def apply(self, report: Report) -> None:
        """照回報更新。已經結束的不再變。撤單被拒不動，由 OMS 決定什麼時候再撤（`cancel_failed`）。"""
        if not self.is_open:
            return
        match report:
            case OrderFilled():
                self._leaves_qty = report.leaves_qty
                if report.leaves_qty == 0:
                    self.status = OrderStatus.FILLED
                elif not self.is_changing:
                    self.status = OrderStatus.PARTIALLY_FILLED
            case OrderAccepted():
                if self.status is OrderStatus.PENDING_NEW:
                    self.status = OrderStatus.NEW
            case OrderReplaced():
                self.order = self._replacement
                self._settle()
            case OrderReplaceRejected():  # 單本身沒有被拒，維持原內容
                self._settle()
            case OrderCanceled():
                self.status = OrderStatus.CANCELED
            case OrderRejected():
                self.status = OrderStatus.REJECTED
            case OrderExpired():
                self.status = OrderStatus.EXPIRED

    def cancel_failed(self) -> None:
        """撤單被拒而單還在外面：當作沒撤過，可以再撤。"""
        self._settle()

    def _settle(self) -> None:
        """路上的請求有結果了，回到在外面的狀態。"""
        self._replacement = None
        self.status = (
            OrderStatus.NEW
            if self._leaves_qty is None
            else OrderStatus.PARTIALLY_FILLED
        )

    def __repr__(self) -> str:
        return f"ClientOrder({self.id} {self.status.name} {self.remaining})"
