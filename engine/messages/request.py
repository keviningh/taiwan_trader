"""
委託與查詢：策略端 → 券商 → 交易所，用 `send` 送給指定的目的地。一種請求一個型別。

單號是**發送方**的：策略端 → 券商是客戶端的單號（OMS 給），券商 → 交易所是券商的單號（券商給）。
不帶策略 —— 券商不知道策略；哪張單是哪支策略的，策略端用單號自己記。
"""

from dataclasses import dataclass
from datetime import datetime

from engine.messages.order import Order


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

    order: Order


@dataclass(frozen=True, slots=True)
class ReplaceOrder(_Request):
    """改單：換成 `order` 的內容。FIX 35=G"""

    order: Order


@dataclass(frozen=True, slots=True)
class CancelOrder(_Request):
    """撤單。FIX 35=F"""


Request = NewOrder | ReplaceOrder | CancelOrder


@dataclass(frozen=True, slots=True)
class AccountQuery:
    """查詢實際帳戶：券商回一份帳戶快照。開盤、斷線重連後、收盤後的全面對帳用。"""

    dt: datetime
    account: str
