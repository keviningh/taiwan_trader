"""
均線交叉（日 K）：短均線由下往上穿過長均線時買進，由上往下穿過時賣出。只做多，放空要融券，先不做。

收盤後看到交叉，用預約單隔天開盤送市價單。台股和台指期都能跑，`qty` 的單位不同：股、口。
"""

from engine import (
    Account,
    MarketData,
    MarketOrder,
    OrderIntent,
    ReservedOrder,
    Side,
    Strategy,
    TimeBars,
)


class MaCross(Strategy):
    def __init__(self, fast: int, slow: int, qty: int) -> None:
        """`fast`、`slow` 是均線的天數，`qty` 是一次買多少，台股一張是 1,000 股。"""
        if not 0 < fast < slow:
            raise ValueError(f"must be 0 < fast < slow: fast={fast}, slow={slow}")
        self._fast = fast
        self._slow = slow
        self._qty = qty
        # 要比昨天和今天，所以多要一根
        self.inputs = {"day": TimeBars("day", count=slow + 1)}
        self.main = "day"

    def decide(self, market: MarketData, account: Account) -> list[OrderIntent]:
        closes = [b.close for b in market.series("day")]
        was, now = self._is_above(closes[:-1]), self._is_above(closes)
        position = account.position
        if now and not was and position == 0:
            return [ReservedOrder(MarketOrder(Side.BUY, self._qty, tag="cross"))]
        if was and not now and position > 0:
            return [ReservedOrder(MarketOrder(Side.SELL, position, tag="cross"))]
        return []

    def _is_above(self, closes: list[float]) -> bool:
        """最後一根時，短均線在長均線上面。"""
        fast, slow = closes[-self._fast :], closes[-self._slow :]
        return sum(fast) / self._fast > sum(slow) / self._slow
