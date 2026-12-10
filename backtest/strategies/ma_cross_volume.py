"""
均線交叉（量 K 日內）：跟 `MaCrossIntraday` 一樣多空都做、交叉就反手，只差 K 線用量切 —— 每累積 `threshold` 口收一根，
不等時間。市場熱的時候 K 線多、反應快，冷的時候 K 線少，不會被一堆沒動的分鐘 K 稀釋。

量 K 只能從 tick 合（決策 #22），基礎週期要是 tick。均線是「N 根量 K」，不是 N 分鐘：台指期日盤一分鐘約 200 口、
夜盤約 50 口，同一個門檻在兩節的時間長度差好幾倍。收盤前平倉交給風控（`FlatBeforeClose`）。

量 K 的兩個特性（彙總器的行為）：只在換交易日時強制收掉湊到一半的那根，所以一根可能跨過夜盤收盤到日盤開盤的空檔；
沒有時鐘，一天最後那根要等下一個交易日的第一筆才收。日內每節收盤前都空手，兩者都不影響交易。
"""

from core.market.data import Subscription
from model.market import VolumeSpec
from model.order import MarketOrder, Order, OrderSide


class MaCrossVolume:
    def __init__(self, threshold: float, fast: int, slow: int, qty: int) -> None:
        """`threshold` 是一根量 K 幾口，`fast` / `slow` 是均線的量 K 根數，`qty` 是一次開倉的口數。"""
        if not 0 < fast < slow:
            raise ValueError(f"要 0 < fast < slow：fast={fast}、slow={slow}")

        self._fast = fast
        self._slow = slow
        self._qty = qty
        # 比上一根與這一根兩條均線，所以多要一根
        subscription = Subscription(VolumeSpec(threshold), slow + 1, main=True)
        self._key = subscription.key  # 例如 "v200"
        self.subscriptions = [subscription]

    def decide(self, market, account) -> list[Order]:
        closes = [b.close for b in market.bars(self._key)]
        cross = self._ma_cross(closes)
        position = account.position

        if cross > 0 and position <= 0:  # 黃金交叉：空手做多，持空就反手
            return [MarketOrder(side=OrderSide.BUY, qty=-position + self._qty)]
        if cross < 0 and position >= 0:  # 死亡交叉：空手做空，持多就反手
            return [MarketOrder(side=OrderSide.SELL, qty=position + self._qty)]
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
