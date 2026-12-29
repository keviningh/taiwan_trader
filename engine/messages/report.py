"""
回報與帳戶快照：Gateway → 策略端，發布到 `exec.report.<帳戶>`、`account.<帳戶>`。一種回報一個型別，
各自只帶需要的欄位。

單號是策略端當初送出時的單號。不帶策略，策略端用單號自己對回去。價格一律是真實合約的價格，沒有復權。
"""

from dataclasses import dataclass
from datetime import datetime

from engine.messages.exchange_order import Side


@dataclass(frozen=True, slots=True)
class _Report:
    """每種回報共同的開頭。"""

    dt: datetime  # Gateway 處理的時間
    order_id: str
    account: str
    symbol: str  # 合約代號


@dataclass(frozen=True, slots=True)
class OrderAccepted(_Report):
    """接單。"""


@dataclass(frozen=True, slots=True)
class OrderRejected(_Report):
    """拒單。"""

    reason: str


@dataclass(frozen=True, slots=True)
class OrderReplaced(_Report):
    """改單成功。"""


@dataclass(frozen=True, slots=True)
class OrderReplaceRejected(_Report):
    """改單被拒：單本身沒有被拒，維持原內容。"""

    reason: str


@dataclass(frozen=True, slots=True)
class OrderCanceled(_Report):
    """撤單成功。"""


@dataclass(frozen=True, slots=True)
class OrderCancelRejected(_Report):
    """撤單被拒（例如已經成交）。"""

    reason: str


@dataclass(frozen=True, slots=True)
class OrderFilled(_Report):
    """
    成交。帶買賣方向：二擇一的單光看單號不知道是哪一腳成交，部位要往哪邊加看這個。
    """

    side: Side
    price: float
    qty: int  # 這次成交的口數
    leaves_qty: int  # 還沒成交的口數；0 是全部成交，單已經結束

    def __post_init__(self) -> None:
        if self.qty <= 0:
            raise ValueError(f"filled qty must be positive: {self.qty}")
        if self.leaves_qty < 0:
            raise ValueError(f"leaves_qty cannot be negative: {self.leaves_qty}")


@dataclass(frozen=True, slots=True)
class OrderExpired(_Report):
    """當節有效的單到收盤失效。"""


Report = (
    OrderAccepted
    | OrderRejected
    | OrderReplaced
    | OrderReplaceRejected
    | OrderCanceled
    | OrderCancelRejected
    | OrderFilled
    | OrderExpired
)


@dataclass(frozen=True, slots=True)
class Position:
    """一個合約的部位。"""

    symbol: str
    qty: int  # 正多負空


@dataclass(frozen=True, slots=True)
class AccountSnapshot:
    """實際帳戶的快照。Gateway 成交後、收盤後主動發，收到查詢也回一份。"""

    dt: datetime
    account: str
    positions: tuple[Position, ...]  # 有部位的合約
    cash: float
    equity: float
    margin_used: float
    margin_available: float
