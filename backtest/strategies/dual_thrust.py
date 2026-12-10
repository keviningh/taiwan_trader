"""
把 strategies/DualThrust.py（WonderTrader 版本）的邏輯翻譯成這個引擎的介面。

**這支是基準，請勿更動行為。** verify_futures.py 靠它跟 WT 逐項比對來驗證引擎正確性——改了
它，回歸測試就失去參照。要試不同的執行假設請另外開一支。

翻譯必須「忠實」——只有兩邊訊號完全一致，後面比對損益時才能確定差異來自成交假設，
而不是策略本身就寫得不一樣。翻譯時注意原版的幾個地方：
  - highs[-days:-1] 結尾是 -1，排除了當前這根 bar
  - days=30 配 period="m1" 其實是 30 根一分鐘 bar，不是 30 天（變數名和註解會誤導）
  - 觸發條件用的是「當前 bar 的 high/low」，不是收盤價
"""

from core.market.data import Subscription
from model.market import Bar, Period
from model.order import MarketOrder, Order, OrderSide


class DualThrust:
    def __init__(self, bar_cnt: int, days: int, k1: float, k2: float) -> None:
        self._days = days
        self._k1 = k1
        self._k2 = k2

        self.subscriptions = [Subscription(Period.parse("m1"), bar_cnt, main=True)]

    def decide(self, market, account) -> list[Order]:
        history = market.bars("m1")
        upper_bound, lower_bound = self._dual_thrust_bounds(history)
        highpx = history[-1].high
        lowpx = history[-1].low
        position = account.position

        if position == 0:
            if highpx >= upper_bound:
                return [self._order(OrderSide.BUY)]
            elif lowpx <= lower_bound:
                return [self._order(OrderSide.SELL)]
        elif position > 0:
            if lowpx <= lower_bound:
                return [self._order(OrderSide.SELL)]
        else:
            if highpx >= upper_bound:
                return [self._order(OrderSide.BUY)]

        return []

    def _dual_thrust_bounds(self, history: list[Bar]) -> tuple[float, float]:
        """
        算出這根 bar 的上下軌，回傳 (upper_bound, lower_bound)。
        """
        window = history[-self._days : -1]
        hh = max(b.high for b in window)
        hc = max(b.close for b in window)
        ll = min(b.low for b in window)
        lc = min(b.close for b in window)

        openpx = history[-1].open
        range_ = max(hh - lc, hc - ll)
        return openpx + self._k1 * range_, openpx - self._k2 * range_

    @staticmethod
    def _order(side: OrderSide) -> MarketOrder:
        """
        這支策略永遠只做 1 口市價，所以把 qty 固定掉，呼叫端只講方向。
        """
        return MarketOrder(side=side, qty=1)
