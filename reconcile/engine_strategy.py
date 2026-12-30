"""
對帳用的策略，engine 這一版；WonderTrader 那一版在 `wt/strategy.py`，兩邊的規則要一樣，數字只寫在這裡。

- 進場：這根 K 從開盤突破最近波動的 `K` 倍，市價進場。
- 出場：兩種單輪流掛。這根 K 標偶數分鐘掛限價停利，奇數分鐘掛條件單停損，價位是最近 `WINDOW` 根的高低點。
- 日內版：收盤前只准減倉、再平倉，交給 `FlatBeforeClose`。

不同時掛兩張：一根 K 裡兩張都碰到時，兩邊假設的先後不同，本來就會不一樣。不是拿來賺錢的策略。
"""

from datetime import timedelta

from engine import (
    Account,
    ConditionalOrder,
    Cross,
    FlatBeforeClose,
    Leg,
    LimitOrder,
    MarketData,
    MarketOrder,
    OrderIntent,
    PriceTouch,
    Side,
    Strategy,
    TimeBars,
)

WINDOW = 30  # 看最近幾根 K，包括剛收完的這根
K = 0.1
NO_NEW_WITHIN = timedelta(minutes=15)
FLATTEN_WITHIN = timedelta(minutes=5)

# 出場原因，兩邊寫一樣的字才能比
LIMIT = "limit"
STOP = "stop"
FLAT = "flat_before_close"  # `FlatBeforeClose` 寫的


class AlternatingExit(Strategy):
    def __init__(self, intraday: bool) -> None:
        self.inputs = {"m1": TimeBars("m1", count=WINDOW)}
        self.main = "m1"
        if intraday:
            self.rules = [
                FlatBeforeClose(
                    no_new_within=NO_NEW_WITHIN,
                    flatten_within=FLATTEN_WITHIN,
                    sections=frozenset({"day", "night"}),
                )
            ]

    def decide(self, market: MarketData, account: Account) -> list[OrderIntent]:
        bars = market.series("m1")
        if account.position == 0:
            return self._entry(bars)
        return [self._exit(bars, is_long=account.position > 0)]

    @staticmethod
    def _entry(bars: list) -> list[OrderIntent]:
        before, last = bars[:-1], bars[-1]
        closes = [b.close for b in before]
        spread = K * max(
            max(b.high for b in before) - min(closes),
            max(closes) - min(b.low for b in before),
        )
        if last.high >= last.open + spread:
            return [MarketOrder(Side.BUY, 1)]
        if last.low <= last.open - spread:
            return [MarketOrder(Side.SELL, 1)]
        return []

    @staticmethod
    def _exit(bars: list, is_long: bool) -> OrderIntent:
        high, low = max(b.high for b in bars), min(b.low for b in bars)
        side = Side.SELL if is_long else Side.BUY
        if bars[-1].dt.minute % 2 == 0:
            return LimitOrder(side, 1, high if is_long else low, tag=LIMIT)
        touch = PriceTouch(low, Cross.DOWN) if is_long else PriceTouch(high, Cross.UP)
        leg = Leg(touch, MarketOrder(side, 1, tag=STOP))
        return ConditionalOrder((leg,), one_cancels_others=False)
