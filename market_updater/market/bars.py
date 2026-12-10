"""
bar 的轉換，任何商品都適用。只做轉換：不讀檔、不決定要建哪些，進出都是 Bar / Tick。
- ticks_to_bars：一個交易日的 tick -> 最細的底（例如 60 秒 = 1 分 K）
- aggregate：細的 bar 照時鐘合成粗的週期（OHLCV 可結合，不失真），跟回測端的 TimeAggregator 同一套規則
- back_adjust：照「交易日 -> 係數」往回復權。期貨換月（continuous.py）、之後股票的除權息都是這個
"""

from collections.abc import Callable
from datetime import date, time

from storage.records import Bar, Tick


def ticks_to_bars(
    ticks: list[Tick], trading_date: date, seconds: int, session_closes: tuple
) -> list[Bar]:
    """
    一個交易日的 tick（照時間排）-> 每 `seconds` 秒一根 bar；`seconds` 要能整除 60，視窗才對齊整分鐘。

    `session_closes`：各段收盤的時刻（time，例如期交所夜盤 05:00、日盤 13:45），從 products.json 的交易時段來。
    收盤那一分鐘的成交歸到該段最後一根，不另開一根：日盤 08:45:00–13:45:00 兩端都含，等長的半開區間
    切不完整，總有一個端點會多出來。
    """
    if seconds <= 0 or 60 % seconds:
        raise ValueError(f"seconds 要能整除 60，收到 {seconds}")

    close_minutes = {c.hour * 60 + c.minute for c in session_closes}
    buckets = {}  # (日曆日, 視窗) -> [open, high, low, close, volume]，照時間順序
    for t in ticks:
        minute = t.time.hour * 60 + t.time.minute
        if minute in close_minutes:
            window = minute * 60 // seconds - 1  # 收盤那一分鐘 -> 該段最後一根
        else:
            window = (minute * 60 + t.time.second) // seconds
        b = buckets.get((t.date, window))
        if b is None:
            buckets[(t.date, window)] = [t.price, t.price, t.price, t.price, t.volume]
        else:
            b[1] = max(b[1], t.price)
            b[2] = min(b[2], t.price)
            b[3] = t.price
            b[4] += t.volume

    bars = []
    for (bar_date, window), (o, h, low, c, v) in buckets.items():
        start = window * seconds
        bars.append(
            Bar(
                bar_date,
                time(start // 3600, start // 60 % 60, start % 60),
                o,
                h,
                low,
                c,
                v,
                trading_date=trading_date,
            )
        )
    return bars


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
