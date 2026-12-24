"""
歷史資料源：照日曆一天一天播，一次放一筆進 clock；處理完一筆才放下一筆。

- 放出的只有交易狀態（`Status`）與成交（`Trade`）。成交從哪來由每個 feed 的讀取器決定（`HistoryTicks`
  讀真的 tick、`HistoryBars` 把 K 棒拆成近似的 tick），這裡不知道格式，後面的元件也看不出差別。
- 只播具體的合約（`TAIFEX.TX.202607`）。連續合約由外面照換月排程，一個月份跑一次。
- 交易狀態照日曆產生、不看有沒有資料：換交易日與開盤在每一節開盤那一刻，收盤在收盤那一刻。每一節幾點
  開收盤問 `Instrument`；到期的合約播到最後交易日就停。
- 同一時刻：換交易日 → 開盤 → 五檔 → 成交 → 收盤；不同合約照代號。
- 成交要落在它的交易日、那個合約的某一節裡（收盤那一刻算這一節），對不上就報錯（日曆或資料有錯）。
"""

import heapq
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime
from functools import partial
from typing import Protocol

from common.calendar import TradingCalendar
from common.sessions import DatedSection
from engine.messages.market import Status, StatusKind, Trade
from engine.reference.instrument import Instrument
from engine.runtime.clock import Clock

Item = Status | Trade
OnData = Callable[[Item], None]
_Entry = tuple[datetime, int, str, Item]  # (放出時間, 同一時刻的先後, 合約, 訊息)

# 同一時刻的先後（2 留給五檔）
_DAY_CHANGE, _OPEN, _TRADE, _CLOSE = 0, 1, 3, 4


class TradeReader(Protocol):
    """某個合約某個交易日的成交，照時間排；沒有資料就是沒有成交。`sections` 是那天的每一節，用不到的讀取器忽略。"""

    def trades(
        self, symbol: str, day: date, sections: list[DatedSection]
    ) -> list[Trade]: ...


@dataclass(frozen=True)
class Feed:
    """要播的一個合約。"""

    instrument: Instrument
    reader: TradeReader  # 成交從哪讀，例如 HistoryTicks、HistoryBars


class HistoricalSource:
    def __init__(
        self,
        clock: Clock,
        feeds: list[Feed],
        first_day: date,
        last_day: date,
        calendar: TradingCalendar,
    ) -> None:
        """`first_day`、`last_day` 是交易日（含），暖身也算在內。"""
        if not feeds:
            raise ValueError("沒有要播的東西")
        if first_day > last_day:
            raise ValueError(f"區間顛倒：{first_day} > {last_day}")
        symbols = [f.instrument.symbol for f in feeds]
        if len(set(symbols)) != len(symbols):
            raise ValueError(f"同一個合約給了兩次：{symbols}")
        self._clock = clock
        self._feeds = feeds
        self._first_day = first_day
        self._last_day = last_day
        self._calendar = calendar
        self._items: Iterator[_Entry] | None = None
        self._on_data: OnData | None = None

    def start(self, on_data: OnData) -> None:
        """放第一筆；之後每處理完一筆放下一筆。"""
        streams = [self._feed_stream(f) for f in self._feeds]
        self._items = heapq.merge(*streams, key=lambda e: e[:3])
        self._on_data = on_data
        self._post_next()

    def _post_next(self) -> None:
        entry = next(self._items, None)
        if entry is not None:
            when, _, _, item = entry
            self._clock.post_data(when, partial(self._deliver, item))

    def _deliver(self, item: Item) -> None:
        self._on_data(item)
        self._post_next()

    # ---- 一個 feed：一天一天產生 ----

    def _feed_stream(self, feed: Feed) -> Iterator[_Entry]:
        instrument = feed.instrument
        for day in self._calendar.trading_days(self._first_day, self._last_day):
            if instrument.expires_at and day > instrument.expires_at.date():
                return
            sections = instrument.sections_on(day)
            entries = self._statuses(instrument.symbol, day, sections)
            entries += self._trades(feed.reader, instrument.symbol, day, sections)
            # 同一時刻同一類照產生的順序（sort 是穩定的）
            entries.sort(key=lambda e: e[:2])
            yield from entries

    @staticmethod
    def _statuses(symbol: str, day: date, sections: list[DatedSection]) -> list[_Entry]:
        """這個合約這一天的交易狀態。"""

        def entry(
            dt: datetime,
            order: int,
            kind: StatusKind,
            section: str | None = None,
            closes_at: datetime | None = None,
        ) -> _Entry:
            return dt, order, symbol, Status(dt, symbol, day, kind, section, closes_at)

        entries = [entry(sections[0].opens_at, _DAY_CHANGE, StatusKind.DAY_CHANGE)]
        for s in sections:
            entries.append(
                entry(s.opens_at, _OPEN, StatusKind.OPEN, s.name, s.closes_at)
            )
            entries.append(entry(s.closes_at, _CLOSE, StatusKind.CLOSE, s.name))
        return entries

    @staticmethod
    def _trades(
        reader: TradeReader, symbol: str, day: date, sections: list[DatedSection]
    ) -> list[_Entry]:
        entries = []
        for t in reader.trades(symbol, day, sections):
            if not any(s.opens_at <= t.dt <= s.closes_at for s in sections):
                raise ValueError(f"{symbol} {t.dt} 的成交不在交易日 {day} 的任何一節裡")
            entries.append((t.dt, _TRADE, symbol, t))
        return entries
