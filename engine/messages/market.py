"""
行情：交易所發、券商轉送、策略端收。三種模式共用，只是資料。

每則都帶時間（事件發生的時間）、商品代號（合約，例如 `TAIFEX.TX.202607`）、交易日（夜盤屬於隔天的交易日）。
交易日是交易所的資料本來就帶的；每則自己就完整，不靠之前收過的交易狀態。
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
    """五檔：買賣各最多 5 檔，從最好的價往外排。資料有才發。"""

    dt: datetime
    symbol: str
    trading_date: date
    bid_prices: tuple[float, ...]
    bid_volumes: tuple[float, ...]
    ask_prices: tuple[float, ...]
    ask_volumes: tuple[float, ...]

    def __post_init__(self) -> None:
        for side, prices, volumes in (
            ("買", self.bid_prices, self.bid_volumes),
            ("賣", self.ask_prices, self.ask_volumes),
        ):
            if len(prices) != len(volumes):
                raise ValueError(
                    f"{side}方的價與量檔數不同：{len(prices)}、{len(volumes)}"
                )
            if len(prices) > _BOOK_DEPTH:
                raise ValueError(f"{side}方超過 {_BOOK_DEPTH} 檔：{len(prices)}")


class StatusKind(Enum):
    OPEN = "open"  # 這一節開盤
    CLOSE = "close"  # 這一節收盤（結算日照那一天實際的收盤）
    DAY_CHANGE = "day_change"  # 換交易日


@dataclass(frozen=True, slots=True)
class Status:
    """
    交易狀態。開盤、收盤帶節的名字（products.json 的 `day`、`night`）；換交易日不屬於哪一節，是 None。
    開盤帶這一節的收盤時間（結算日照那一天實際的）：收盤那一刻的成交在收盤狀態之前到，收的人要先知道。
    """

    dt: datetime
    symbol: str
    trading_date: date
    kind: StatusKind
    section: str | None
    closes_at: datetime | None  # 只有開盤有

    def __post_init__(self) -> None:
        if (self.kind is StatusKind.OPEN) != (self.closes_at is not None):
            raise ValueError(f"只有開盤帶收盤時間：{self.kind.name}、{self.closes_at}")


@dataclass(frozen=True, slots=True)
class Bar:
    """
    一根 K：策略端從成交合出來的，不上匯流排。`dt` 是起點（標籤），`end_dt` 是收完、看得到它的時刻。
    `symbol` 是這根的成交所屬的合約。
    """

    dt: datetime
    end_dt: datetime
    symbol: str
    trading_date: date
    open: float
    high: float
    low: float
    close: float
    volume: float
