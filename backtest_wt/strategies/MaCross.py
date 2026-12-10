import numpy as np
from wtpy import BaseCtaStrategy, CtaContext


def ma_cross(closes: list[float], fast: int, slow: int) -> int:
    if len(closes) < slow + 1:
        raise ValueError(f"要 {slow + 1} 根收盤，只有 {len(closes)} 根")

    def above(end: int) -> bool:
        window = closes[:end]
        return sum(window[-fast:]) / fast > sum(window[-slow:]) / slow

    was, now = above(len(closes) - 1), above(len(closes))
    if now and not was:
        return 1
    if was and not now:
        return -1
    return 0


class MaCross(BaseCtaStrategy):
    def __init__(
        self,
        name: str,
        code: str,
        barCnt: int,
        period: str,
        fast: int,
        slow: int,
    ) -> None:
        BaseCtaStrategy.__init__(self, name)

        self.__period__ = period
        self.__bar_cnt__ = barCnt
        self.__code__ = code

        """`fast` / `slow` 是均線的天數，`qty` 是一次買的股數（台股一張是 1,000 股）。"""
        if not 0 < fast < slow:
            raise ValueError(f"要 0 < fast < slow：fast={fast}、slow={slow}")
        self.__fast__ = fast
        self.__slow__ = slow

    def on_init(self, context: CtaContext):
        code = self.__code__  # 品种代码
        context.stra_get_bars(code, self.__period__, self.__bar_cnt__, isMain=True)
        context.stra_log_text("MaCross inited")

    def on_tick(self, context: CtaContext, stdCode: str, newTick: dict):
        # print(newTick)
        pass

    def on_calculate(self, context: CtaContext):
        code = self.__code__  # 品种代码
        np_bars = context.stra_get_bars(
            code, self.__period__, self.__bar_cnt__, isMain=True
        )

        closes = np_bars.closes
        cross = ma_cross(closes, self.__fast__, self.__slow__)

        trdUnit = 1000
        position = context.stra_get_position(code) / trdUnit

        if position == 0 and cross > 0:
            context.stra_enter_long(code, 1 * trdUnit, "cross_up")
            context.stra_log_text("向上突破%.2f，多單进场" % (cross))
            return

        if position > 0 and cross < 0:
            context.stra_exit_long(code, 1 * trdUnit, "cross_down")
            context.stra_log_text("向下反转%.2f，多單出廠" % (cross))
            return
