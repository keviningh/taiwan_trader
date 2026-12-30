"""
策略想要的單，還沒送出去：策略、規則、OMS、條件單看到的都是這裡的型別，統稱 `OrderIntent`。上匯流排的是
`messages/order/order.py` 的 `Order`，由執行器轉過去。

    MarketOrder        市價
    LimitOrder         限價
    ConditionalOrder   條件單：一腳或多腳，每腳是「條件 → 市價或限價單」，條件到了才把那張單送出去
    ReservedOrder      預約單：收盤後給，下一節開盤才把裡面的市價或限價單送出去

觸價（停損、停利）和二擇一都是條件單：觸價是一腳 `PriceTouch`，二擇一是多腳 `PriceTouch` 加
`one_cancels_others`。之後加移動停損、時間條件只是多一種條件。

每一種都有 `may_send` 和 `capped`，外面不用分是哪一種。
"""

from dataclasses import dataclass, replace
from enum import Enum
from typing import Self

from engine.messages.order.order import Side


@dataclass(frozen=True, slots=True)
class _SingleOrder:
    """市價和限價共同的部分。"""

    side: Side
    qty: int  # 恆為正；方向由 side 表示

    def __post_init__(self) -> None:
        if self.qty <= 0:
            raise ValueError(f"qty must be positive: {self.qty}")

    @property
    def signed_qty(self) -> int:
        """帶方向的口數：買為正、賣為負。"""
        return self.side * self.qty

    @property
    def may_send(self) -> tuple[Self]:
        """可能送出去的每一張：就是自己。"""
        return (self,)

    def capped(self, qty: int) -> Self:
        """口數最多 `qty`。"""
        return replace(self, qty=min(self.qty, qty))


@dataclass(frozen=True, slots=True)
class MarketOrder(_SingleOrder):
    tag: str = ""  # 出場理由，例如 flat_before_close、margin；交易明細看得出為什麼出場


@dataclass(frozen=True, slots=True)
class LimitOrder(_SingleOrder):
    price: float
    tag: str = ""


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
class Leg:
    """一腳：條件成立就送出這張單。"""

    when: PriceTouch
    order: MarketOrder | LimitOrder


@dataclass(frozen=True, slots=True)
class ConditionalOrder:
    """扣在策略端的條件單。一腳，或二擇一的多腳（一腳送出、其他腳作廢）。"""

    legs: tuple[Leg, ...]
    one_cancels_others: bool

    def __post_init__(self) -> None:
        if not self.legs:
            raise ValueError("a conditional order needs at least one leg")
        # 互不相干的多腳就是好幾張單，分開送
        if self.one_cancels_others != (len(self.legs) > 1):
            raise ValueError(
                f"one_cancels_others is for two or more legs, got {len(self.legs)}"
            )

    @property
    def may_send(self) -> tuple[MarketOrder | LimitOrder, ...]:
        """可能送出去的每一張：每一腳的單。二擇一只會送出其中一張。"""
        return tuple(leg.order for leg in self.legs)

    def capped(self, qty: int) -> Self:
        """每一腳的口數都最多 `qty`。"""
        legs = tuple(replace(g, order=g.order.capped(qty)) for g in self.legs)
        return replace(self, legs=legs)


@dataclass(frozen=True, slots=True)
class ReservedOrder:
    """
    預約單：收盤後才能給，下一節開盤當成一般的單送出。給看日 K 的策略用，收 K 時已經收盤了。
    開盤後才送，所以不參加開盤的集合競價。
    """

    order: MarketOrder | LimitOrder

    @property
    def may_send(self) -> tuple[MarketOrder | LimitOrder, ...]:
        """可能送出去的：裡面那張。"""
        return self.order.may_send

    def capped(self, qty: int) -> Self:
        """口數最多 `qty`。"""
        return replace(self, order=self.order.capped(qty))


OrderIntent = MarketOrder | LimitOrder | ConditionalOrder | ReservedOrder


def only_reduces(order: OrderIntent, position: int) -> bool:
    """全部成交也只會減少部位，不會反向。"""
    return all(
        o.signed_qty * position < 0 and o.qty <= abs(position) for o in order.may_send
    )
