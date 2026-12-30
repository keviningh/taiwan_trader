"""
對帳用的策略，WonderTrader 這一版。規則見 `engine_strategy.py`，數字也從那裡拿。

跟 engine 不同、要自己處理的：
- 每一節的最後一根不下單：WonderTrader 的單會留到下一節開盤才成交，engine 收盤後不收單。
- 收盤前平倉要自己算離收盤多久，engine 由規則做。
- K 還不滿 `WINDOW` 根時不動：WonderTrader 有幾根給幾根，engine 湊滿才問策略。
"""

from datetime import datetime, timedelta

from engine_strategy import (
    FLAT,
    FLATTEN_WITHIN,
    LIMIT,
    NO_NEW_WITHIN,
    STOP,
    WINDOW,
    K,
)
from wtpy import BaseCtaStrategy, CtaContext

from common.sessions import DatedSection


class WtAlternatingExit(BaseCtaStrategy):
    def __init__(
        self, name: str, symbol: str, intraday: bool, sections: list[DatedSection]
    ) -> None:
        """`sections` 是要跑的每一節，照時間排。"""
        super().__init__(name)
        self._symbol = symbol
        self._intraday = intraday
        self._sections = sections
        self._current = 0  # 現在在第幾節

    def on_init(self, context: CtaContext) -> None:
        context.stra_prepare_bars(self._symbol, "m1", WINDOW, isMain=True)

    def on_calculate(self, context: CtaContext) -> None:
        left = self._time_left(context)
        if not left:
            return
        position = context.stra_get_position(self._symbol)
        if self._intraday and left <= FLATTEN_WITHIN:
            if position:
                context.stra_set_position(self._symbol, 0, FLAT)
            return

        bars = context.stra_get_bars(self._symbol, "m1", WINDOW, isMain=True)
        if len(bars.closes) < WINDOW:
            return
        if position:
            self._exit(context, bars, is_long=position > 0)
        elif not (self._intraday and left <= NO_NEW_WITHIN):
            self._enter(context, bars)

    def _time_left(self, context: CtaContext) -> timedelta:
        """這根 K 收完時，離這一節收盤還有多久。"""
        day, clock = context.stra_get_date(), context.stra_get_time()
        now = datetime.strptime(f"{day}{clock:04d}", "%Y%m%d%H%M")
        while self._sections[self._current].closes_at < now:
            self._current += 1
        return self._sections[self._current].closes_at - now

    def _enter(self, context: CtaContext, bars) -> None:
        highs, lows, closes = bars.highs[:-1], bars.lows[:-1], bars.closes[:-1]
        spread = K * max(highs.max() - closes.min(), closes.max() - lows.min())
        last_open = bars.opens[-1]
        if bars.highs[-1] >= last_open + spread:
            context.stra_enter_long(self._symbol, 1, "market")
        elif bars.lows[-1] <= last_open - spread:
            context.stra_enter_short(self._symbol, 1, "market")

    def _exit(self, context: CtaContext, bars, is_long: bool) -> None:
        high, low = float(bars.highs.max()), float(bars.lows.min())
        close = context.stra_exit_long if is_long else context.stra_exit_short
        if context.stra_get_time() % 2 == 0:
            close(self._symbol, 1, LIMIT, limitprice=high if is_long else low)
        else:
            close(self._symbol, 1, STOP, stopprice=low if is_long else high)
