"""
均線交叉（m1 日內）：短均線由下往上穿過長均線時做多，由上往下穿過時做空；反向交叉就反手。

主時間軸是 m1：這根收完看到交叉，送市價單，下一根開盤成交（盤中，不用預約單）。收盤前平倉寫成設定
（`flat_before_close`），由風控執行，`decide` 不管：收盤前只准減倉時反手只剩平倉，平完空手就等下一次交叉。
均線跨節照算 —— 夜盤收盤到日盤開盤的跳空也在均線裡。
"""

from datetime import timedelta

from engine.client.orders import market_order
from engine.client.risk import FlatBeforeClose
from engine.messages.order import Order, Side


class MaCrossIntraday:
    def __init__(self, fast: int, slow: int, qty: int) -> None:
        """`fast` / `slow` 是均線的 m1 根數，`qty` 是一次開倉的口數。"""
        if not 0 < fast < slow:
            raise ValueError(f"要 0 < fast < slow：fast={fast}、slow={slow}")

        self._fast = fast
        self._slow = slow
        self._qty = qty
        # 比上一根與這一根兩條均線，所以多要一根
        self.subscriptions = [("m1", slow + 1)]
        self.main = "m1"
        # 日內：每一節收盤前 15 分鐘只准減倉、5 分鐘平倉
        self.flat_before_close = FlatBeforeClose(
            None, timedelta(minutes=15), timedelta(minutes=5)
        )

    def decide(self, market, account) -> list[Order]:
        closes = [b.close for b in market.bars("m1")]
        cross = self._ma_cross(closes)
        position = account.position

        if cross > 0 and position <= 0:  # 黃金交叉：空手做多，持空就反手
            return [market_order(Side.BUY, -position + self._qty)]
        if cross < 0 and position >= 0:  # 死亡交叉：空手做空，持多就反手
            return [market_order(Side.SELL, position + self._qty)]
        return []

    def _ma_cross(self, closes: list[float]) -> int:
        """
        最後一根收盤時的交叉：1 是短均線由下往上穿過長均線（黃金交叉）、-1 是由上往下（死亡交叉）、0 是沒有。
        比的是上一根與這一根兩條均線的上下關係，所以要 slow + 1 根收盤。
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
