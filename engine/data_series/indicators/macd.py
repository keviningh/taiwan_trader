"""MACD：快慢兩條指數平均的差，看漲跌的力道。"""

from collections.abc import Sequence
from typing import NamedTuple

from engine.messages.market import Bar


class MACD(NamedTuple):
    dif: float  # 快線減慢線
    signal: float  # dif 再平滑一次
    histogram: float  # dif 減 signal；有的軟體畫兩倍


def macd(bars: Sequence[Bar], fast: int, slow: int, signal: int) -> MACD:
    """
    最後一根的 MACD，用收盤價。三個參數是指數平均的根數，新的一根佔 2 / (根數 + 1)。
    前面的 K 都有影響，給的根數要比 `slow` 多很多才穩定。
    """
    if not 0 < fast < slow or signal <= 0:
        raise ValueError(
            f"must be 0 < fast < slow and signal > 0: {fast}, {slow}, {signal}"
        )
    if len(bars) < slow + signal:
        raise ValueError(
            f"MACD({fast}, {slow}, {signal}) needs at least {slow + signal} bars, got {len(bars)}"
        )
    fast_ema = slow_ema = bars[0].close
    dif = smoothed = 0.0
    for bar in bars:
        fast_ema += (bar.close - fast_ema) * 2 / (fast + 1)
        slow_ema += (bar.close - slow_ema) * 2 / (slow + 1)
        dif = fast_ema - slow_ema
        smoothed += (dif - smoothed) * 2 / (signal + 1)
    return MACD(dif, smoothed, dif - smoothed)
