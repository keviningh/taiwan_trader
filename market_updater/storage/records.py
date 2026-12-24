"""
行情資料的模板：外面送進 Storage、從 Storage 拿出來的都是這些型別。
"""

from datetime import date, time
from pathlib import Path
from typing import NamedTuple


class Bar(NamedTuple):
    date: date  # 日曆日（夜盤是實際發生的那天）
    time: time  # 視窗的起點
    open: float
    high: float
    low: float
    close: float
    volume: float
    turnover: float = 0.0
    open_interest: float = 0.0
    trading_date: date | None = None  # 只有 with_trading_date=True 才寫進檔案


class Tick(NamedTuple):
    date: date  # 實際發生的日期（夜盤是交易日的前一天）
    time: time
    price: float
    volume: float


class TickFile(NamedTuple):
    symbol: str  # 例如 TAIFEX.TX.202611
    day: date  # 交易日
    path: Path
