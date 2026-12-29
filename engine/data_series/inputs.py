"""
策略宣告要哪些資料：一個名字對一種宣告，之後用名字從 `MarketData.series` 拿。

    inputs = {
        "m5": TimeBars("m5", count=60),
        "v500": VolumeBars(size=500, count=20),
        "kd": Indicator(partial(kd, n=9), on="m5", window=60, count=2),
    }

指標的公式在 `indicators/`，參數用 `partial` 先填好；只有一支策略用的公式寫在那支策略自己的檔。
K 是從外面來的，啟動期可以先補；指標是從 K 算出來的，由 `MarketData` 算。
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from engine.data_series.bars.bar_builder import (
    BarBuilder,
    TimeBarBuilder,
    VolumeBarBuilder,
)
from engine.data_series.bars.period import Period
from engine.messages.market import Bar


@dataclass(frozen=True)
class TimeBars:
    """時間 K，留最近 `count` 根。"""

    period: str  # mN 或 day
    count: int

    def __post_init__(self) -> None:
        Period.parse(self.period)  # 看不懂就報錯
        if self.count <= 0:
            raise ValueError(f"count must be positive: {self.count}")

    def builder(self) -> BarBuilder:
        return TimeBarBuilder(Period.parse(self.period))


@dataclass(frozen=True)
class VolumeBars:
    """量 K，每累積 `size` 口一根，留最近 `count` 根。要真的 tick 才準；1 分 K 拆出來的一筆量很大，只是近似。"""

    size: float
    count: int

    def __post_init__(self) -> None:
        if self.size <= 0 or self.count <= 0:
            raise ValueError(
                f"size and count must be positive: {self.size}, {self.count}"
            )

    def builder(self) -> BarBuilder:
        return VolumeBarBuilder(self.size)


@dataclass(frozen=True)
class Indicator:
    """`on` 每收一根，就拿它最近 `window` 根算一次，留最近 `count` 個值。"""

    fn: Callable[[Sequence[Bar]], Any]  # 純函式，K 從舊到新，回傳最後一根的值
    on: str  # 吃哪個名字的 K
    window: int
    count: int

    def __post_init__(self) -> None:
        if self.window <= 0 or self.count <= 0:
            raise ValueError(
                f"window and count must be positive: {self.window}, {self.count}"
            )


Bars = TimeBars | VolumeBars
Input = Bars | Indicator
