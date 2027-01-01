"""委託回報：Gateway → 策略端。單號是策略端送出時給的，價格是合約真的價格，沒有復權。"""

from dataclasses import dataclass
from datetime import datetime

from engine.messages.order.order import Side


@dataclass(frozen=True, slots=True)
class _Report:
    """每種回報共同的開頭。"""

    dt: datetime  # Gateway 處理的時間
    order_id: str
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
    """成交。帶買賣方向：二擇一的單只看單號，不知道是哪一腳成交。"""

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


OrderReport = (
    OrderAccepted
    | OrderRejected
    | OrderReplaced
    | OrderReplaceRejected
    | OrderCanceled
    | OrderCancelRejected
    | OrderFilled
    | OrderExpired
)
