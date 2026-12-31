"""
畫圖用的 K 棒，向引擎拿：遇到收盤怎麼切、沒有成交的那一分鐘怎麼補，都跟策略看到的一樣。
"""

import contextlib
import io
from datetime import date
from typing import NamedTuple

from runners.backtest import REFERENCE, STORAGE, find_spec

from backtest.runs import seconds
from engine import (
    BarReader,
    HistoryLoader,
    Instrument,
    TickReader,
    TimeBars,
    TradingCalendar,
)

PERIODS = ("m1", "m5", "m15", "m60", "day")
_ALL = 10**9  # 要幾根：有多少給多少


class BarColumns(NamedTuple):
    """每一欄一樣長。時間是收完的那一刻，跟紀錄一樣；怎麼寫成秒數見 `runs.seconds`。"""

    times: list[int]
    open: list[float]
    high: list[float]
    low: list[float]
    close: list[float]
    volume: list[float]


def find_periods(symbol: str) -> tuple[str, ...]:
    """這個代號有哪些週期可以看。只有日 K 檔的（股票）只有日 K。"""
    has_minutes = BarReader(STORAGE / "csv", "m1").days(symbol) or TickReader(
        STORAGE / "bin" / "ticks"
    ).days(symbol)
    return PERIODS if has_minutes else ("day",)


def read_bars(symbol: str, period: str, first: date, last: date) -> BarColumns:
    """`first` 到 `last` 這幾個交易日的 K 棒，頭尾都算。"""
    spec = find_spec(symbol)
    calendar = TradingCalendar.load(REFERENCE, spec.calendar_name)
    with contextlib.redirect_stdout(io.StringIO()):  # 它會印讀了幾根，看圖時不用
        fetched = HistoryLoader(STORAGE).fetch(
            Instrument(symbol, spec, calendar),
            {period: TimeBars(period, count=_ALL)},
            before=calendar.next_trading_day(last),
        )
    bars = [bar for bar in fetched[period] if bar.trading_date >= first]
    return BarColumns(
        times=[seconds(bar.dt) for bar in bars],
        open=[bar.open for bar in bars],
        high=[bar.high for bar in bars],
        low=[bar.low for bar in bars],
        close=[bar.close for bar in bars],
        volume=[bar.volume for bar in bars],
    )
