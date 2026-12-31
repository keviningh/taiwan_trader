"""
均線交叉（m1）：短均線由下往上穿過長均線時做多，由上往下穿過時做空；反向交叉就反手。

這根收完看到交叉就送市價單。日盤、夜盤都不留倉，寫在 `rules`，`decide` 不用管：收盤前只准減倉時，反手只剩平倉。
均線跨節照算，夜盤收盤到日盤開盤的跳空也在裡面。
"""

from datetime import timedelta

from engine import (
    Account,
    FlatBeforeClose,
    MarketData,
    MarketOrder,
    OrderIntent,
    Side,
    Strategy,
    TimeBars,
)


class MaCrossIntraday(Strategy):
    rules = [
        FlatBeforeClose(
            no_new_within=timedelta(minutes=15),
            flatten_within=timedelta(minutes=5),
            sections=frozenset({"day", "night"}),
        )
    ]

    def __init__(self, fast: int, slow: int, qty: int) -> None:
        """`fast`、`slow` 是均線的根數，`qty` 是一次開倉的口數。"""
        if not 0 < fast < slow:
            raise ValueError(f"must be 0 < fast < slow: fast={fast}, slow={slow}")
        self._fast = fast
        self._slow = slow
        self._qty = qty
        # 要比上一根和這一根，所以多要一根
        self.inputs = {"m1": TimeBars("m1", count=slow + 1)}
        self.main = "m1"

    def decide(self, market: MarketData, account: Account) -> list[OrderIntent]:
        closes = [b.close for b in market.series("m1")]
        was, now = self._is_above(closes[:-1]), self._is_above(closes)
        position = account.position
        if now and not was and position <= 0:
            return [MarketOrder(Side.BUY, self._qty - position, tag="cross")]
        if was and not now and position >= 0:
            return [MarketOrder(Side.SELL, self._qty + position, tag="cross")]
        return []

    def _is_above(self, closes: list[float]) -> bool:
        """最後一根時，短均線在長均線上面。"""
        fast, slow = closes[-self._fast :], closes[-self._slow :]
        return sum(fast) / self._fast > sum(slow) / self._slow
