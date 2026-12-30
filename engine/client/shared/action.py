"""
OMS 要對一張單做的事（`Action`）：OMS → 條件單 → 執行器。條件單觸發了，用 `Triggered` 告訴 OMS。
"""

from dataclasses import dataclass

from engine.client.shared.order_intent import LimitOrder, MarketOrder, OrderIntent


@dataclass(frozen=True, slots=True)
class Submit:
    """送出一張新單。"""

    order_id: str
    order: OrderIntent
    keep_trying: bool  # 沒做完就一直送，直到收盤。現在只有平倉單是 True
    trigger_price: float | None  # 條件單放出來的才有：碰到哪個價格


@dataclass(frozen=True, slots=True)
class Replace:
    """換成 `order` 的內容，口數是原本的，不是剩下的。"""

    order_id: str
    order: OrderIntent


@dataclass(frozen=True, slots=True)
class Cancel:
    """撤掉。"""

    order_id: str


Action = Submit | Replace | Cancel


@dataclass(frozen=True, slots=True)
class Triggered:
    """條件單碰到價格了：`order` 是放出來的那一腳。條件單 → OMS。"""

    order_id: str
    order: MarketOrder | LimitOrder
    trigger_price: float
