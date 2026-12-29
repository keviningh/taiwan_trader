"""KD 隨機指標：收盤價落在最近高低之間的哪裡。"""

from collections.abc import Sequence
from typing import NamedTuple

from engine.messages.market import Bar


class KD(NamedTuple):
    k: float
    d: float


def kd(bars: Sequence[Bar], n: int) -> KD:
    """
    最後一根的 KD。RSV 看最近 `n` 根；K、D 從 50 開始，每根往新的值靠 1/3。
    前面的 K 都有影響，給的根數要比 `n` 多很多才穩定。
    """
    if len(bars) < n:
        raise ValueError(f"KD({n}) needs at least {n} bars, got {len(bars)}")
    k = d = 50.0
    for end in range(n, len(bars) + 1):
        recent = bars[end - n : end]
        low, high = min(b.low for b in recent), max(b.high for b in recent)
        if high > low:  # 整段都是同一個價就沒有 RSV，K 不動
            rsv = (recent[-1].close - low) / (high - low) * 100
            k += (rsv - k) / 3
        d += (k - d) / 3
    return KD(k, d)
