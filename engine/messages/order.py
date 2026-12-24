"""
委託的內容，分兩類，跟現實的分法一樣：

    ExchangeOrder      交易所收的原生單：市價或限價
    ConditionalOrder   策略端扣著的條件單：一腳或多腳，每腳是「條件 → 原生單」，條件到了才把那張原生單送出去

觸價（停損、停利）、二擇一、預約單都是條件單：觸價是一腳 `PriceTouch`，二擇一是多腳 `PriceTouch` 加
`one_cancels_others`，預約單是一腳 `NextOpen`。之後加移動停損、時間條件只是多一種條件。

只是資料：槽位、對齊網格、判斷條件都是策略端的事。Gateway 只收原生單。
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
class ExchangeOrder:
    """交易所收的原生單。"""

    type: OrderType
    side: Side
    qty: int  # 恆為正；方向由 side 表示
    price: float | None  # 限價才有
    tif: TimeInForce
    tag: str = ""  # 出場理由，例如 flat_before_close、margin；交易明細看得出為什麼出場

    def __post_init__(self) -> None:
        if self.qty <= 0:
            raise ValueError(f"口數要為正：{self.qty}")
        if (self.type is OrderType.LIMIT) != (self.price is not None):
            raise ValueError(
                f"限價單一定要有價格，市價單不能有：{self.type.name}、{self.price}"
            )

    @property
    def signed_qty(self) -> int:
        """帶方向的口數：買為正、賣為負。"""
        return self.side * self.qty


class Cross(Enum):
    """觸價的方向：價格往上碰到，或往下碰到觸發價。"""

    UP = "up"
    DOWN = "down"


@dataclass(frozen=True, slots=True)
class PriceTouch:
    """條件：價格碰到 `trigger`。"""

    trigger: float
    cross: Cross


@dataclass(frozen=True, slots=True)
class NextOpen:
    """條件：下一節開盤（預約單）。"""


Condition = PriceTouch | NextOpen


@dataclass(frozen=True, slots=True)
class Leg:
    """一腳：條件成立就送出這張原生單。"""

    when: Condition
    order: ExchangeOrder


@dataclass(frozen=True, slots=True)
class ConditionalOrder:
    """策略端扣著的條件單。一腳，或二擇一的多腳（一腳送出、其他腳作廢）。"""

    legs: tuple[Leg, ...]
    one_cancels_others: bool

    def __post_init__(self) -> None:
        if not self.legs:
            raise ValueError("條件單至少要一腳")
        # 互不相干的多腳就是好幾張單，分開送
        if self.one_cancels_others != (len(self.legs) > 1):
            raise ValueError(f"二擇一要兩腳以上，一腳的不是二擇一：{len(self.legs)} 腳")


Order = ExchangeOrder | ConditionalOrder
