"""
委託與查詢：策略端 → Gateway，用 `send` 送。一種請求一個型別。

單號是 OMS 給的，從送出到成交都是同一個。不帶策略 —— Gateway 不知道策略，策略端用單號自己對回去。
"""

from dataclasses import dataclass
from datetime import datetime

from engine.messages.exchange_order import ExchangeOrder


@dataclass(frozen=True, slots=True)
class _Request:
    """每種委託請求共同的開頭。"""

    dt: datetime  # 送出的時間
    order_id: str
    account: str
    symbol: str  # 合約代號


@dataclass(frozen=True, slots=True)
class NewOrder(_Request):
    """新單。FIX 35=D"""

    order: ExchangeOrder


@dataclass(frozen=True, slots=True)
class ReplaceOrder(_Request):
    """改單：換成 `order` 的內容。FIX 35=G"""

    order: ExchangeOrder


@dataclass(frozen=True, slots=True)
class CancelOrder(_Request):
    """撤單。FIX 35=F"""


Request = NewOrder | ReplaceOrder | CancelOrder


@dataclass(frozen=True, slots=True)
class AccountQuery:
    """查詢實際帳戶：Gateway 回一份帳戶快照。開盤、斷線重連後、收盤後的全面對帳用。"""

    dt: datetime
    account: str
