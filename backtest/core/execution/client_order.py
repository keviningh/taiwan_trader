"""
委託的生命週期：客戶端手上帶 id、狀態與時間的 `ClientOrder`（決策 #27）。

這是**客戶端那一份**：只有 `OrderManager` 改它 —— 送出請求時標 `PENDING_*`，之後照回報
轉換（決策 #31）。交易所簿上的是另一份（`core.sim.book.Resting`）。
策略碰不到這一層，它只宣告 `model.order.Order`。
"""

from datetime import datetime
from enum import Enum
from typing import NamedTuple

from model.order import Order, OrderSide


class OrderStatus(Enum):
    """
    委託狀態，取 FIX `OrdStatus` 的子集（決策 #27）。

        客戶端送出請求  -> PENDING_NEW / PENDING_CANCEL / PENDING_REPLACE
        券商回報        -> NEW / CANCELED / REJECTED（改單確認後回到原本的狀態）
        交易所撮合      -> FILLED / PARTIALLY_FILLED

    改單是**同一張單**上的修改：id 不變，回報後回到 NEW / PARTIALLY_FILLED。
    所以沒有 REPLACED —— 那是一個事件，不是單的狀態。
    """

    PENDING_NEW = "pending_new"
    PENDING_REPLACE = "pending_replace"
    PENDING_CANCEL = "pending_cancel"
    NEW = "new"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELED = "canceled"
    REJECTED = "rejected"
    EXPIRED = "expired"


S = OrderStatus
_TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    S.PENDING_NEW: frozenset({S.NEW, S.REJECTED}),
    # 撤單 / 改單都要先送請求（PENDING_*），不能直接跳到 CANCELED
    S.NEW: frozenset(
        {S.PENDING_REPLACE, S.PENDING_CANCEL, S.PARTIALLY_FILLED, S.FILLED, S.EXPIRED}
    ),
    S.PARTIALLY_FILLED: frozenset(
        {S.PENDING_REPLACE, S.PENDING_CANCEL, S.PARTIALLY_FILLED, S.FILLED, S.EXPIRED}
    ),
    # 請求還在路上時，交易所端那張單仍然有效，可能先被撮到
    S.PENDING_CANCEL: frozenset({S.CANCELED, S.FILLED, S.PARTIALLY_FILLED, S.EXPIRED}),
    # 回報後回到改單前的狀態（NEW / PARTIALLY_FILLED），或在路上時先成交
    # 請求在路上時收盤 -> 單跟著失效（上面那行同理）
    S.PENDING_REPLACE: frozenset({S.NEW, S.PARTIALLY_FILLED, S.FILLED, S.EXPIRED}),
}  # 不在表裡的（FILLED / CANCELED / REJECTED / EXPIRED）都是終態

_AMENDABLE = frozenset({S.NEW, S.PARTIALLY_FILLED})
_LIVE = _AMENDABLE | {S.PENDING_CANCEL, S.PENDING_REPLACE}
_OPEN = _LIVE | {S.PENDING_NEW}


class ClientOrder:
    """
    引擎手上的一張在外委託：策略的 `Order` 加上 id、狀態與時間。
    策略只宣告意圖、碰不到這一層，所以不可能建出一張狀態錯的單。

    id 對應交易所的單號 —— 改單不換 id，只換內容（`versions` 留下每一版）。
    """

    def __init__(
        self,
        order_id: int,
        order: Order,
        dt: datetime,
        status: OrderStatus = OrderStatus.PENDING_NEW,
    ) -> None:
        self.id = order_id
        self.order = order  # 交易所上目前生效的內容
        self.versions = [order]
        self.status = status
        self.created_dt = dt
        self.request_dt = dt  # 最近一次請求；回報時間 = request_dt + latency
        self.reject_reason = ""  # 最近一次被拒的理由（新單或改單）
        self._pending: Order | None = None  # 改單請求要換成的內容
        self._resume: OrderStatus | None = None  # 改單確認後回到的狀態

    @property
    def slot(self) -> tuple[type, OrderSide]:
        """diff 用來認「同一張」的槽位（決策 #27）—— 由單自己定義。"""
        return self.order.slot

    # 以下都從 `status` 算出來，不另存 —— 狀態只有一個來源。

    @property
    def is_open(self) -> bool:
        """還沒結束（非終態）。"""
        return self.status in _OPEN

    @property
    def is_live(self) -> bool:
        """客戶端認為它還在交易所上 —— 撤單／改單在路上時，交易所那張仍然有效。"""
        return self.status in _LIVE

    @property
    def can_amend(self) -> bool:
        """已確認、沒有請求在路上：可以送改單或撤單。"""
        return self.status in _AMENDABLE

    def transition(self, to: OrderStatus) -> None:
        if to not in _TRANSITIONS.get(self.status, frozenset()):
            raise ValueError(
                f"委託 #{self.id} 不能從 {self.status.name} 轉到 {to.name}"
            )
        self.status = to

    def request_cancel(self, dt: datetime) -> None:
        self.transition(OrderStatus.PENDING_CANCEL)
        self.request_dt = dt

    def request_replace(self, order: Order, dt: datetime) -> None:
        # 確認前交易所上仍是舊內容，所以先記著，回報時才換
        self._pending, self._resume = order, self.status
        self.transition(OrderStatus.PENDING_REPLACE)
        self.request_dt = dt

    def acknowledge(self) -> None:
        """券商確認在路上的請求。已經不在 PENDING_*（例如先成交了）就什麼都不做。"""
        if self.status is OrderStatus.PENDING_NEW:
            self.transition(OrderStatus.NEW)
        elif self.status is OrderStatus.PENDING_CANCEL:
            self.transition(OrderStatus.CANCELED)
        elif self.status is OrderStatus.PENDING_REPLACE:
            self.order = self._pending
            self.versions.append(self._pending)
            self.transition(self._resume)
            self._pending = self._resume = None

    def reject(self, reason: str) -> None:
        """
        券商／交易所拒絕在路上的請求。新單 -> REJECTED；改單被拒時單維持原內容、
        回到原狀態（FIX 的 OrderCancelReject，單本身沒有被拒）。
        """
        self.reject_reason = reason
        if self.status is OrderStatus.PENDING_NEW:
            self.transition(OrderStatus.REJECTED)
        elif self.status is OrderStatus.PENDING_REPLACE:
            self.transition(self._resume)
            self._pending = self._resume = None

    def __repr__(self) -> str:
        return f"ClientOrder(#{self.id} {self.status.name} {self.order})"


class Blocked(NamedTuple):
    """客戶端事前檢查擋下、沒有送出的請求。"""

    dt: datetime
    order: Order
    reason: str


class Halt(NamedTuple):
    """一段停機：風控說停的那一刻到解除的那一刻；跑到最後還停著是 None。"""

    start: datetime
    end: datetime | None
    reason: str
