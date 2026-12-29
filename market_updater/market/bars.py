"""
bar 的轉換，任何商品都適用。只做轉換：不讀檔、不決定要建哪些，進出都是 Bar / Tick。
bar 標收完的時刻，涵蓋 [起點, 標籤)：09:01:00 的成交在 09:02 那根。每一節收盤那一刻的成交併進最後一根（標收盤）。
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

    `sections`：這個合約那一天的每一節（ProductSessions.sections_on）。剛好在收盤那一刻的成交併進該節最後一根；不在
    任何一節裡的成交報錯（日曆、交易時段或資料有錯）。
    """
    if seconds <= 0 or 60 % seconds:
        raise ValueError(f"seconds must divide 60, got {seconds}")

    buckets = {}  # 收完的時刻 -> [open, high, low, close, volume]，照時間順序
    for t in ticks:
        dt = datetime.combine(t.date, t.time)
        section = next((s for s in sections if s.opens_at <= dt <= s.closes_at), None)
        if section is None:
            raise ValueError(f"trade at {dt} is not in any section of {trading_date}")
        if dt == section.closes_at:
            end = dt
        else:
            start = dt.replace(second=dt.second // seconds * seconds, microsecond=0)
            end = start + timedelta(seconds=seconds)
        b = buckets.get(end)
        if b is None:
            buckets[end] = [t.price, t.price, t.price, t.price, t.volume]
        else:
            b[1] = max(b[1], t.price)
            b[2] = min(b[2], t.price)
            b[3] = t.price
            b[4] += t.volume

    return [
        Bar(end.date(), end.time(), *ohlcv, 0.0, 0.0, trading_date)
        for end, ohlcv in buckets.items()
    ]


def aggregate(
    bars: list[Bar],
    period: str,
    sections_on: Callable[[date], list[DatedSection]],
) -> list[Bar]:
    """
    1 分 K 合成 `period`（"mN" 或 "d"），不跨交易日。`sections_on`：交易日 -> 那天的每一節。
    - "mN"：照時鐘切，視窗是一天中第幾分鐘 // N，中間少了幾根也不會錯位；標視窗的終點，最多到那一節收盤
      （m60 的日盤最後一根標 13:45，結算日標 13:30）
    - "d"：一個交易日一根，標最後一節的收盤
    """
    if period == "d":
        n = None
    elif period.startswith("m") and period[1:].isdigit() and int(period[1:]) > 0:
        n = int(period[1:])
    else:
        raise ValueError(f"unsupported period {period!r}: only mN and d")

    groups = {}  # (交易日, 視窗的起點) -> [Bar]，照時間順序；日線沒有起點
    for b in bars:
        start = None
        if n is not None:
            # 標籤是終點，往前一分鐘才落在自己的視窗裡
            inside = datetime.combine(b.date, b.time) - timedelta(minutes=1)
            minute = inside.hour * 60 + inside.minute
            start = inside - timedelta(minutes=minute % n)
        groups.setdefault((b.trading_date, start), []).append(b)

    merged = []
    for (trading_date, start), chunk in groups.items():
        sections = sections_on(trading_date)
        if start is None:
            end = sections[-1].closes_at
        else:
            last = datetime.combine(chunk[-1].date, chunk[-1].time)
            section = next(s for s in sections if s.opens_at < last <= s.closes_at)
            midnight = datetime.combine(start.date() + timedelta(days=1), time(0))
            end = min(start + timedelta(minutes=n), midnight, section.closes_at)
        merged.append(_merge(chunk, end))
    return merged


def _merge(bars: list[Bar], end: datetime) -> Bar:
    first, last = bars[0], bars[-1]
    return Bar(
        end.date(),
        end.time(),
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
    `bars` 乘上那個交易日的係數往回復權，價格取到小數點兩位。`factor_of` 是「交易日 -> 係數」，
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
