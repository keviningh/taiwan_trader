"""
客戶端與交易所之間只靠訊息往來（決策 #31）：客戶端送 `Request`，券商帶回 `Report`。

上實盤時真實券商 API 吐出同樣的回報，`OrderManager` 一行都不用改。
"""

from datetime import datetime
from enum import Enum
from typing import NamedTuple

from model.order import Order


class RequestType(Enum):
    NEW = "new"  # FIX 35=D
    CANCEL = "cancel"  # 35=F
    REPLACE = "replace"  # 35=G


class Request(NamedTuple):
    kind: RequestType
    order_id: int
    order: Order | None  # 新單與改單的內容；撤單是 None
    dt: datetime  # 客戶端送出的時間（目前等於決策時間：策略計算延遲為 0）


class ReportType(Enum):
    """FIX `ExecType` 的子集，加上撤單／改單被拒（FIX 另用 `OrderCancelReject`）。"""

    ACCEPTED = "accepted"
    REJECTED = "rejected"
    CANCELED = "canceled"
    CANCEL_REJECTED = "cancel_rejected"
    REPLACED = "replaced"
    REPLACE_REJECTED = "replace_rejected"
    FILLED = "filled"
    EXPIRED = "expired"


class Report(NamedTuple):
    kind: ReportType
    order_id: int
    dt: datetime  # 交易所處理的時間：送達、收盤失效、成交那根 bar 的起點
    order: Order | None = None  # 改單後的內容；成交時是對齊網格後實際撮合的內容
    price: float | None = None  # 成交價（HOT 座標系）
    notional_price: float | None = None  # 真實合約價，費用按這個課
    reason: str = ""  # 拒絕的理由
