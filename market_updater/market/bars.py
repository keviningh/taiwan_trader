"""
一個交易日的 tick 合成 bar，任何商品都適用。只做轉換：不讀檔、不決定要建哪些，進出都是 Bar / Tick。
bar 標收完的時刻，涵蓋 [起點, 標籤)：09:01:00 的成交在 09:02 那根。每一節收盤那一刻的成交併進最後一根。
"""

from datetime import date, datetime, timedelta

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
    `sections` 是這個合約那一天的每一節。不在任何一節裡的成交報錯：日曆、交易時段或資料有錯。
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
