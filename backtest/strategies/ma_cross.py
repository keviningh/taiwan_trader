"""
均線交叉（日線）：短均線由下往上穿過長均線時買進，由上往下穿過時賣出。只做多 —— 股票放空要融券，先不做。

主時間軸是日線：收盤後看到交叉，送預約單（收盤後已經在盤外），隔天開盤以市價成交。
用來檢查引擎在日線 base 下的機制（成交時間、委託失效、費用、分級跳動），不是要評估這個策略。
"""

from core.market.data import Subscription
from model.market import Period
from model.order import MarketOrder, Order, OrderSide, ReservedOrder


class MaCross:
    def __init__(self, fast: int, slow: int, qty: int) -> None:
        """`fast` / `slow` 是均線的天數，`qty` 是一次買的股數（台股一張是 1,000 股）。"""
        if not 0 < fast < slow:
            raise ValueError(f"要 0 < fast < slow：fast={fast}、slow={slow}")

        self._fast = fast
        self._slow = slow
        self._qty = qty
        # 比昨天與今天兩條均線，所以多要一根
        self.subscriptions = [Subscription(Period.parse("d"), slow + 1, main=True)]

    def decide(self, market, account) -> list[Order]:
        closes = [b.close for b in market.bars("d")]
        cross = self._ma_cross(closes)
        position = account.position

        if position == 0 and cross > 0:
            return [ReservedOrder(MarketOrder(side=OrderSide.BUY, qty=self._qty))]
        if position > 0 and cross < 0:
            return [ReservedOrder(MarketOrder(side=OrderSide.SELL, qty=position))]
        return []

    def _ma_cross(self, closes: list[float]) -> int:
        """
        最後一根收盤時的交叉：1 是短均線由下往上穿過長均線（黃金交叉）、-1 是由上往下（死亡交叉）、0 是沒有。
        比的是「昨天」與「今天」兩條均線的上下關係，所以要 slow + 1 根收盤。
        """
        if len(closes) < self._slow + 1:
            raise ValueError(f"要 {self._slow + 1} 根收盤，只有 {len(closes)} 根")

        def above(end: int) -> bool:
            window = closes[:end]
            return (
                sum(window[-self._fast :]) / self._fast
                > sum(window[-self._slow :]) / self._slow
            )

        was, now = above(len(closes) - 1), above(len(closes))
        if now and not was:
            return 1
        if was and not now:
            return -1
        return 0
