"""
委託請求：策略端 → Gateway，用 `send` 送。一種請求一個型別。

單號是 OMS 給的，從送出到成交都是同一個。不帶策略 —— Gateway 不知道策略，策略端用單號自己對回去。
"""

from dataclasses import dataclass
from datetime import datetime

from engine.messages.order.order import Order


@dataclass(frozen=True, slots=True)
class _Request:
    """每種委託請求共同的開頭。"""

    dt: datetime  # 送出的時間
    order_id: str
    symbol: str  # 合約代號


@dataclass(frozen=True, slots=True)
class NewOrder(_Request):
    """新單。FIX 35=D"""

    order: Order
    trigger_price: float | None  # 條件單放出來的才有：碰到哪個價格


@dataclass(frozen=True, slots=True)
class ReplaceOrder(_Request):
    """改單：換成 `order` 的內容。FIX 35=G"""

    order: Order


@dataclass(frozen=True, slots=True)
class CancelOrder(_Request):
    """撤單。FIX 35=F"""


OrderRequest = NewOrder | ReplaceOrder | CancelOrder
