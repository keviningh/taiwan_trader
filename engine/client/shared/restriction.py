"""
規則這一刻的限制：規則 → OMS。規則只說部位能怎麼動，撤單、平倉由 OMS 做。
"""

from datetime import datetime
from enum import IntEnum
from typing import NamedTuple


class Limit(IntEnum):
    """部位這一刻只能怎麼動，數字大的比較嚴。"""

    REDUCE_ONLY = 1  # 只准減倉：開倉的單拿掉，減倉的口數不超過部位
    HALT = 2  # 停：撤掉在外的單、不送新單、不問策略；部位留著
    FLATTEN = 3  # 平倉：撤掉其他單，送市價平倉單


class Restriction(NamedTuple):
    """一條規則這一刻的限制。"""

    limit: Limit
    tag: str  # 平倉單帶的標記，交易明細看得出為什麼出場
    reason: str  # 為什麼，不用寫變成哪一級，`limit` 已經說了


class RestrictionChange(NamedTuple):
    """風控的限制變了：開始限制、換一級或換一條規則、解除。"""

    dt: datetime
    limit: Limit | None  # 變成哪一級，None 是解除
    tag: str  # 哪一條規則；解除時是剛才限制的那一條
    reason: str  # 解除時是空的
