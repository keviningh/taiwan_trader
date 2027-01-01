"""RSI：最近的漲幅佔漲跌總幅度的百分比。"""

from collections.abc import Sequence

from engine.messages.market import Bar


def rsi(bars: Sequence[Bar], n: int) -> float:
    """
    最後一根的 RSI，用收盤價。先平均前 `n` 次漲跌，之後每根佔 1/n（Wilder 的平滑法）。
    前面的 K 都有影響，給的根數要比 `n` 多很多才穩定。
    """
    if len(bars) <= n:
        raise ValueError(f"RSI({n}) needs at least {n + 1} bars, got {len(bars)}")
    changes = [b.close - a.close for a, b in zip(bars, bars[1:])]
    up = sum(max(c, 0.0) for c in changes[:n]) / n
    down = sum(max(-c, 0.0) for c in changes[:n]) / n
    for c in changes[n:]:
        up += (max(c, 0.0) - up) / n
        down += (max(-c, 0.0) - down) / n
    if up + down == 0:  # 完全沒有漲跌
        return 50.0
    return up / (up + down) * 100
