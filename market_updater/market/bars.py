"""
bar 的轉換，任何商品都適用。只做轉換：不讀檔、不決定要建哪些，進出都是 Bar / Tick。
- ticks_to_bars：一個交易日的 tick -> 最細的底（例如 60 秒 = 1 分 K）
- aggregate：細的 bar 照時鐘合成粗的週期（OHLCV 可結合，不失真），跟回測端的 TimeAggregator 同一套規則
- back_adjust：照「交易日 -> 係數」往回復權。期貨換月（continuous.py）、之後股票的除權息都是這個
"""

from collections.abc import Callable
from datetime import date, datetime, time, timedelta

from common.sessions import DatedSection
from storage.records import Bar, Tick


def ticks_to_bars(
    ticks: list[Tick],
    trading_date: date,
    seconds: int,
    sections: list[DatedSection],
) -> list[Bar]:
    """
    一個交易日的 tick（照時間排）-> 每 `seconds` 秒一根 bar；`seconds` 要能整除 60，視窗才對齊整分鐘。

    `sections`：這個合約那一天的每一節（ProductSessions.sections_on）。剛好在收盤那一刻的成交併進該節最後一根，
    不另開一根；不在任何一節裡的成交報錯（日曆、交易時段或資料有錯）。
    """
    if seconds <= 0 or 60 % seconds:
        raise ValueError(f"seconds 要能整除 60，收到 {seconds}")

    buckets = {}  # 視窗的起點 -> [open, high, low, close, volume]，照時間順序
    for t in ticks:
        dt = datetime.combine(t.date, t.time)
        section = next((s for s in sections if s.opens_at <= dt <= s.closes_at), None)
        if section is None:
            raise ValueError(f"{dt} 的成交不在交易日 {trading_date} 的任何一節裡")
        start = dt.replace(second=dt.second // seconds * seconds, microsecond=0)
        if dt == section.closes_at:
            start -= timedelta(seconds=seconds)
        b = buckets.get(start)
        if b is None:
            buckets[start] = [t.price, t.price, t.price, t.price, t.volume]
        else:
            b[1] = max(b[1], t.price)
            b[2] = min(b[2], t.price)
            b[3] = t.price
            b[4] += t.volume

    return [
        Bar(start.date(), start.time(), *ohlcv, trading_date=trading_date)
        for start, ohlcv in buckets.items()
    ]


def aggregate(bars: list[Bar], period: str) -> list[Bar]:
    """
    細的 bar（要有 trading_date）合成 `period`（"mN" 或 "d"），不跨交易日：
    - "mN"：照時鐘切，視窗是一天中第幾分鐘 // N，時間戳是視窗的起點；中間少了幾根也不會錯位
    - "d"：一個交易日一根，時間戳是第一根的（TX 是前一個營業日夜盤的 15:00，不是交易日本身）
    """
    if period == "d":
        n = None
    elif period.startswith("m") and period[1:].isdigit() and int(period[1:]) > 0:
        n = int(period[1:])
    else:
        raise ValueError(f"不支援的週期 {period!r}：只有 mN 與 d")

    groups = {}  # 照時間順序
    for b in bars:
        if n is None:
            key = (b.trading_date,)
        else:
            key = (b.trading_date, b.date, (b.time.hour * 60 + b.time.minute) // n)
        groups.setdefault(key, []).append(b)

    merged = []
    for key, chunk in groups.items():
        bar = _merge(chunk)
        if n is not None:
            start = key[2] * n
            bar = bar._replace(date=key[1], time=time(start // 60, start % 60))
        merged.append(bar)
    return merged


def _merge(bars: list[Bar]) -> Bar:
    first, last = bars[0], bars[-1]
    return Bar(
        first.date,
        first.time,
        first.open,
        max(b.high for b in bars),
        min(b.low for b in bars),
        last.close,
        sum(b.volume for b in bars),
        sum(b.turnover for b in bars),
        0.0,
        first.trading_date,
    )


def back_adjust(bars: list[Bar], factor_of: Callable[[date], float]) -> list[Bar]:
    """
    `bars`（要有 trading_date）乘上那個交易日的係數往回復權，價格取到小數點兩位。`factor_of` 是「交易日 -> 係數」，
    最後一段是 1.0（真實價格）；期貨換月傳 RolloverSchedule.factor。
    """
    adjusted = []
    for b in bars:
        factor = factor_of(b.trading_date)
        if factor != 1.0:
            b = b._replace(
                open=round(b.open * factor, 2),
                high=round(b.high * factor, 2),
                low=round(b.low * factor, 2),
                close=round(b.close * factor, 2),
            )
        adjusted.append(b)
    return adjusted
