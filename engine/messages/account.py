"""
券商帳戶：Gateway 把 `AccountSnapshot`、`PositionSettled` 發布到 `account`，策略端也可以送 `AccountQuery` 去要一份快照。
"""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class AccountQuery:
    """查詢實際帳戶：Gateway 回一份帳戶快照。開盤、斷線重連後、收盤後的全面對帳用。"""

    dt: datetime


@dataclass(frozen=True, slots=True)
class PositionSettled:
    """合約到期，剩下的部位全部用結算價結掉。不是哪一張單的成交，所以不是委託回報。"""

    dt: datetime
    symbol: str
    price: float  # 結算價


@dataclass(frozen=True, slots=True)
class Position:
    """一個合約的部位。"""

    symbol: str
    qty: int  # 正多負空


@dataclass(frozen=True, slots=True)
class AccountSnapshot:
    """實際帳戶的快照。Gateway 成交後、收盤後主動發，收到查詢也回一份。"""

    dt: datetime
    positions: tuple[Position, ...]  # 有部位的合約
    cash: float
    equity: float
    margin_used: float
    margin_available: float
