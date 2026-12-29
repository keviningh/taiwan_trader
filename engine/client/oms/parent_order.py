"""
OMS 手上的一張委託（母單）：內容加上單號和狀態。只有 OMS 改它：送出請求時標成在路上，之後照回報更新。

條件單從待觸發開始，還在自己的程式裡，改和撤馬上生效；觸發之後跟一般的單一樣。

回報的先後不能假設：成交可能比接單先到；撤單、改單還在路上時，單也可能先成交或失效。
"""

from enum import Enum

from engine.client.shared.order_intent import (
    ConditionalOrder,
    LimitOrder,
    MarketOrder,
    OrderIntent,
)
from engine.messages.order.report import (
    OrderAccepted,
    OrderCanceled,
    OrderExpired,
    OrderFilled,
    OrderRejected,
    OrderReplaced,
    OrderReplaceRejected,
    OrderReport,
)


class OrderStatus(Enum):
    """委託狀態，取 FIX `OrdStatus` 的子集。"""

    UNTRIGGERED = "untriggered"  # 條件單扣在策略端，還沒觸發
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


_CHANGEABLE = frozenset({OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED})
_CHANGING = frozenset({OrderStatus.PENDING_REPLACE, OrderStatus.PENDING_CANCEL})
_ENDED = frozenset(
    {
        OrderStatus.FILLED,
        OrderStatus.CANCELED,
        OrderStatus.REJECTED,
        OrderStatus.EXPIRED,
    }
)


class ParentOrder:
    def __init__(self, order_id: str, order: OrderIntent, is_exit: bool) -> None:
        self.id = order_id
        self.order = (
            order  # 目前生效的內容，口數是原本的；條件單觸發後還是當初宣告的那張
        )
        self.triggered: MarketOrder | LimitOrder | None = None  # 條件單放出去的那一腳
        self.status = (
            OrderStatus.UNTRIGGERED
            if isinstance(order, ConditionalOrder)
            else OrderStatus.PENDING_NEW
        )
        # 出場單：宣告時只會減少部位。部位變了，口數要跟著縮小，不然會變成反向開倉。策略重新宣告時 OMS 會重認
        self.is_exit = is_exit
        self._leaves_qty: int | None = None  # 還沒成交的口數；沒成交過是 None
        self._replacement: OrderIntent | None = None  # 在路上的改單要換成的內容

    @property
    def remaining(self) -> OrderIntent:
        """還沒成交的部分：口數是剩下的。策略看著部位宣告，要跟這個比。"""
        return self._unfilled(self.order)

    @property
    def target(self) -> OrderIntent:
        """請求都成功的話會是什麼內容：改單在路上就是新的，不然就是現在的。口數是剩下的。"""
        return self._unfilled(self._replacement or self.order)

    def _unfilled(self, order: OrderIntent) -> OrderIntent:
        return order if self._leaves_qty is None else order.capped(self._leaves_qty)

    @property
    def worst_case(self) -> OrderIntent:
        """算最壞部位用的內容：還可能成交的部分。條件單觸發後只剩放出去的那一腳。"""
        return self._unfilled(self.triggered or self.order)

    @property
    def is_open(self) -> bool:
        """還沒結束，請求在路上的也算。"""
        return self.status not in _ENDED

    @property
    def is_untriggered(self) -> bool:
        """條件單還沒觸發：改和撤馬上生效，不用等回報。"""
        return self.status is OrderStatus.UNTRIGGERED

    @property
    def is_changing(self) -> bool:
        """改單或撤單在路上，還沒有結果。"""
        return self.status in _CHANGING

    @property
    def can_change(self) -> bool:
        """在 Gateway 那邊，沒有請求在路上：可以改單、撤單。"""
        return self.status in _CHANGEABLE

    # ---- 待觸發的條件單 ----

    def replace_untriggered(self, order: ConditionalOrder) -> None:
        """換成新的內容，馬上生效。"""
        self._require_untriggered()
        self.order = order

    def trigger(self, order: MarketOrder | LimitOrder) -> None:
        """碰到價格了，放出去的是 `order`：從這裡開始要等 Gateway 的回報。"""
        self._require_untriggered()
        self.triggered = order
        self.status = OrderStatus.PENDING_NEW

    def _require_untriggered(self) -> None:
        if not self.is_untriggered:
            raise ValueError(f"order {self.id} is {self.status.name}, not untriggered")

    # ---- 送出請求 ----

    def request_replace(self, order: OrderIntent) -> None:
        self._request(OrderStatus.PENDING_REPLACE)
        self._replacement = order

    def request_cancel(self) -> None:
        self._request(OrderStatus.PENDING_CANCEL)

    def _request(self, status: OrderStatus) -> None:
        if not self.can_change:
            raise ValueError(
                f"order {self.id} is {self.status.name}, cannot be replaced or canceled"
            )
        self.status = status

    # ---- 收到回報 ----

    def apply(self, report: OrderReport) -> None:
        """照回報更新。已經結束的不再變。撤單被拒不會到這裡，執行器會再撤。"""
        if not self.is_open:
            return
        is_replacing = self.status is OrderStatus.PENDING_REPLACE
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
            case OrderReplaced() | OrderReplaceRejected() if not is_replacing:
                pass  # 沒有改單在路上，例如券商重複送的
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

    def _settle(self) -> None:
        """路上的改單有結果了，回到在外面的狀態。"""
        self._replacement = None
        self.status = (
            OrderStatus.NEW
            if self._leaves_qty is None
            else OrderStatus.PARTIALLY_FILLED
        )

    def __repr__(self) -> str:
        return f"ParentOrder({self.id} {self.status.name} {self.remaining})"
