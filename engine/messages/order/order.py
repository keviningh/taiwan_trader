"""
交易所收的委託，市價或限價。送到 Gateway 的只有這一種。

策略想要的單（市價、限價、條件單）在 `engine/client/shared/order_intent.py`，由執行器轉成這一種才送出。
"""

from dataclasses import dataclass
from enum import Enum, IntEnum


class Side(IntEnum):
    """買賣方向。值是部位的正負號：買是 +1、賣是 -1。"""

    BUY = 1
    SELL = -1


class OrderType(Enum):
    MARKET = "market"
    LIMIT = "limit"


class TimeInForce(Enum):
    """有效期間。跟期交所一樣：市價單用 IOC，限價單用 ROD，其他組合 Gateway 會拒單。"""

    ROD = "rod"  # 當節有效
    IOC = "ioc"  # 立即成交，剩下的取消
    FOK = "fok"  # 全部立即成交，否則取消


@dataclass(frozen=True, slots=True)
class Order:
    type: OrderType
    side: Side
    qty: int  # 恆為正；方向由 side 表示
    price: float | None  # 限價才有
    tif: TimeInForce

    def __post_init__(self) -> None:
        if self.qty <= 0:
            raise ValueError(f"qty must be positive: {self.qty}")
        if (self.type is OrderType.LIMIT) != (self.price is not None):
            raise ValueError(
                f"limit orders need a price, market orders have none: {self.type.name}, {self.price}"
            )
