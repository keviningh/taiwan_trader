"""
策略端的風控：自己的紀律，比券商嚴。一支策略一份，OMS 送單前照它改寫或擋下。

- 限制（`restriction`）：這一刻部位只能怎麼動。現在只有收盤前平倉：離收盤 `no_new_within` 以內只准減倉，
  `flatten_within` 以內平倉。收盤那一刻也算（0 分鐘）。
- 事前檢查（`check`）：新單、改單送出前看最壞情況的部位，超過上限就擋。

收盤前平倉的設定是策略的性質（日內策略才要），寫在策略上；部位上限是帳戶的紀律，組裝時給。
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import NamedTuple

from engine.client.orders import may_send
from engine.messages.order import Order


@dataclass(frozen=True)
class FlatBeforeClose:
    """收盤前要空手。`sections` 是套用的節（products.json 的節名字），None 是每一節（策略不用知道商品的節名）。"""

    sections: frozenset[str] | None
    no_new_within: timedelta
    flatten_within: timedelta

    def __post_init__(self) -> None:
        if self.sections is not None and not self.sections:
            raise ValueError("收盤前平倉至少要套用一節")
        if not timedelta(0) < self.flatten_within <= self.no_new_within:
            raise ValueError(f"要 0 < flatten_within <= no_new_within：{self}")

    def applies_to(self, section: str) -> bool:
        return self.sections is None or section in self.sections


class Limit(Enum):
    REDUCE_ONLY = "reduce_only"  # 開倉的單拿掉，減倉的口數不超過部位
    FLATTEN = "flatten"  # 撤掉其他單，送一張市價平倉單


class Restriction(NamedTuple):
    limit: Limit
    reason: str
    tag: str  # 平倉單帶的 tag


class RiskManager:
    def __init__(
        self, flat_before_close: FlatBeforeClose | None, max_position: int | None
    ) -> None:
        if max_position is not None and max_position <= 0:
            raise ValueError(f"部位上限要為正：{max_position}")
        self.flat_before_close = flat_before_close
        self.max_position = max_position

    def restriction(
        self, now: datetime, section: tuple[str, datetime] | None
    ) -> Restriction | None:
        """`section` 是最近開盤的那一節（名字, 收盤時間）；收盤之後就不算在這一節裡。"""
        rule = self.flat_before_close
        if rule is None or section is None:
            return None
        name, close = section
        if not rule.applies_to(name) or now > close:
            return None
        left = close - now
        if left <= rule.flatten_within:
            return Restriction(Limit.FLATTEN, "收盤前平倉", "flat_before_close")
        if left <= rule.no_new_within:
            return Restriction(Limit.REDUCE_ONLY, "收盤前不開新倉", "flat_before_close")
        return None

    def times(self, section: str, close: datetime) -> list[datetime]:
        """這一節限制開始的時間點：OMS 要在這些時刻照限制改寫在外的單。"""
        rule = self.flat_before_close
        if rule is None or not rule.applies_to(section):
            return []
        return [close - rule.no_new_within, close - rule.flatten_within]

    def check(self, order: Order, others: list[Order], position: int) -> str:
        """
        擋下的理由，空字串是通過。最壞情況：現有部位 + 其他在外的單同方向最多加的 + 這張可能送出的每一張全部成交。
        只擋讓最壞情況變大的：已經超限時，減倉的照樣放行。
        """
        limit = self.max_position
        if limit is None:
            return ""
        for qty in (o.signed_qty for o in may_send(order)):
            base = position + _worst_same_side(others, qty > 0)
            if abs(base + qty) > abs(base) and abs(base + qty) > limit:
                return f"最壞部位 {abs(base + qty)} 超過上限 {limit}"
        return ""


def _worst_same_side(others: list[Order], buy: bool) -> int:
    """在外的單往這個方向最多加多少：每張取它可能送出的單裡，同方向口數最大的那張。"""
    total = 0
    for order in others:
        qtys = [o.signed_qty for o in may_send(order) if (o.signed_qty > 0) is buy]
        total += max(qtys, key=abs, default=0)
    return total
