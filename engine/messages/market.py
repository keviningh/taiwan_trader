"""
行情：行情來源發、策略端收。每則都帶時間、合約代號、交易日（夜盤屬於隔天的交易日）。
`Bar` 不帶代號：它不上匯流排，只在程式裡用。
"""

from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum

# 五檔最多幾檔
_BOOK_DEPTH = 5


@dataclass(frozen=True, slots=True)
class Trade:
    """一筆成交。"""

    dt: datetime
    symbol: str
    trading_date: date
    price: float
    volume: float


@dataclass(frozen=True, slots=True)
class Book:
    """五檔：買賣各最多 5 檔，從最好的價往外排。"""

    dt: datetime
    symbol: str
    trading_date: date
    bid_prices: tuple[float, ...]
    bid_volumes: tuple[float, ...]
    ask_prices: tuple[float, ...]
    ask_volumes: tuple[float, ...]

    def __post_init__(self) -> None:
        for side, prices, volumes in (
            ("bid", self.bid_prices, self.bid_volumes),
            ("ask", self.ask_prices, self.ask_volumes),
        ):
            if len(prices) != len(volumes):
                raise ValueError(
                    f"{side} prices and volumes differ in depth: {len(prices)}, {len(volumes)}"
                )
            if len(prices) > _BOOK_DEPTH:
                raise ValueError(
                    f"{side} has more than {_BOOK_DEPTH} levels: {len(prices)}"
                )


@dataclass(frozen=True, slots=True)
class Bar:
    """一根收完的 K。"""

    dt: datetime  # 收完的時刻
    trading_date: date
    open: float
    high: float
    low: float
    close: float
    volume: float


class StatusKind(Enum):
    OPEN = "open"  # 這一節開盤
    CLOSE = "close"  # 這一節收盤（結算日照那一天實際的收盤）
    DAY_CHANGE = "day_change"  # 換交易日


@dataclass(frozen=True, slots=True)
class Status:
    """交易狀態。開盤、收盤帶節的名字（`day`、`night`），換交易日是 None。"""

    dt: datetime
    symbol: str
    trading_date: date
    kind: StatusKind
    section: str | None
    closes_at: datetime | None  # 只有開盤有

    def __post_init__(self) -> None:
        if (self.kind is StatusKind.OPEN) != (self.closes_at is not None):
            raise ValueError(
                f"closes_at is for OPEN only: {self.kind.name}, {self.closes_at}"
            )
