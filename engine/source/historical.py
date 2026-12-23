"""
歷史資料源：照日曆一天一天播，一次放一筆進 clock；處理完一筆才放下一筆。

- 放出的只有交易狀態（`Status`）與成交（`Trade`）。成交從哪來由每個 feed 的讀取器決定（`history_tick`
  讀真的 tick、`history_bar` 把 1 分 K 拆成近似的 tick），這裡不知道格式，交易所與之後的各層也看不出差別。
- 要播的東西給合約（`TAIFEX.TX.202607`）或商品（`TAIFEX.TX`）：商品每天照換月排程只播當天用的合約。
  訊息一律帶真實的合約代號；當成連續的商品來看是策略端的事。
- 交易狀態照日曆產生、不看有沒有資料：換交易日與開盤在每一節開盤那一刻，收盤在收盤那一刻；到期合約只到
  最後交易日，那天的節照到期規則換時間（台指期日盤 13:30 收）。
- 同一時刻：換交易日 → 開盤 → 五檔 → 成交 → 收盤；不同合約照代號。
- 成交要落在它的交易日、那個合約的某一節裡（收盤那一刻算這一節），對不上就報錯（日曆或資料有錯）。
"""

import heapq
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from functools import partial
from typing import Protocol

from common.calendar import TradingCalendar
from common.contracts import ContractRules
from common.products import ProductCatalog, Section, Session
from common.rollover import RolloverSchedule
from engine.clock import Clock
from engine.messages.market import Status, StatusKind, Trade

Item = Status | Trade
OnData = Callable[[Item], None]
_Entry = tuple[datetime, int, str, Item]  # (放出時間, 同一時刻的先後, 合約, 訊息)

# 同一時刻的先後（2 留給五檔）
_DAY_CHANGE, _OPEN, _TRADE, _CLOSE = 0, 1, 3, 4


class TradeReader(Protocol):
    """某個合約某個交易日的成交，照時間排。`sections` 是那天各節的（開盤, 收盤），用不到的讀取器忽略。"""

    def trades(
        self, symbol: str, day: date, sections: list[tuple[datetime, datetime]]
    ) -> list[Trade]: ...


@dataclass(frozen=True)
class Feed:
    """要播的東西。"""

    code: str  # 合約 TAIFEX.TX.202607，或商品 TAIFEX.TX（每天照換月排程播當天的合約）
    reader: TradeReader  # 成交從哪讀，例如 HistoryTicks、HistoryBars


class HistoricalSource:
    def __init__(
        self,
        clock: Clock,
        feeds: list[Feed],
        first_day: date,
        last_day: date,
        catalog: ProductCatalog,
        calendar: TradingCalendar,
        schedules: dict[str, RolloverSchedule],
    ) -> None:
        """
        `first_day`、`last_day` 是交易日（含），暖身也算在內。`schedules` 是商品（例如 `TAIFEX.TX`）的換月排程，
        給商品的 feed 才用得到。
        """
        if not feeds:
            raise ValueError("沒有要播的東西")
        if first_day > last_day:
            raise ValueError(f"區間顛倒：{first_day} > {last_day}")
        products = [_product_of(f.code) for f in feeds]
        for f, p in zip(feeds, products):
            if f.code == p and products.count(p) > 1:
                raise ValueError(f"{p} 給了商品又給了它的合約，同一個合約會播兩次")
        self._clock = clock
        self._feeds = feeds
        self._first_day = first_day
        self._last_day = last_day
        self._catalog = catalog
        self._calendar = calendar
        self._schedules = schedules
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
        for day in self._calendar.trading_days(self._first_day, self._last_day):
            symbol = self._contract_on(feed.code, day)
            expiry = self._expiry_of(symbol)
            if expiry is not None and day > expiry:
                if feed.code == symbol:  # 單一合約到期了
                    return
                raise ValueError(f"換月排程在 {day} 給了已經到期的 {symbol}")
            entries, spans = self._statuses(symbol, day, expiry)
            entries += self._trades(feed.reader, symbol, day, spans)
            entries.sort(
                key=lambda e: e[:2]
            )  # 同一時刻同一類照產生的順序（sort 是穩定的）
            yield from entries

    def _contract_on(self, code: str, day: date) -> str:
        """給合約就是它；給商品就問換月排程那天用哪個合約。"""
        if code != _product_of(code):
            return code
        schedule = self._schedules.get(code)
        if schedule is None:
            raise ValueError(f"{code} 是商品，但沒有給它的換月排程")
        symbol = schedule.contract_on(day)  # 例如 TX202608
        if symbol is None:
            raise ValueError(f"{code} 的換月排程不知道 {day} 用哪個合約")
        exchg, product = code.split(".")
        return f"{code}.{symbol.removeprefix(product)}"

    def _expiry_of(self, symbol: str) -> date | None:
        exchg, product, month = symbol.split(".")
        spec = self._catalog.get(exchg, product)
        if spec.expiry is None:
            return None
        rules = ContractRules(spec, self._catalog.expiry_of(spec), self._calendar)
        return rules.expiry_date(date(int(month[:4]), int(month[4:]), 1))

    def _statuses(
        self, symbol: str, day: date, expiry: date | None
    ) -> tuple[list[_Entry], list[tuple[datetime, datetime]]]:
        """這個合約這一天的交易狀態，與各節的（開盤, 收盤）。"""
        exchg, product, _ = symbol.split(".")
        spec = self._catalog.get(exchg, product)
        changes = {}
        if day == expiry:
            changes = self._catalog.expiry_of(spec).last_trading_day_sections
        spans = _section_spans(
            self._catalog.session_of(spec), day, self._calendar, changes
        )

        first_open = spans[0][1]
        entries = [
            (
                first_open,
                _DAY_CHANGE,
                symbol,
                Status(first_open, symbol, day, StatusKind.DAY_CHANGE, None, None),
            )
        ]
        for name, o, c in spans:
            entries.append(
                (o, _OPEN, symbol, Status(o, symbol, day, StatusKind.OPEN, name, c))
            )
            entries.append(
                (
                    c,
                    _CLOSE,
                    symbol,
                    Status(c, symbol, day, StatusKind.CLOSE, name, None),
                )
            )
        return entries, [(o, c) for _, o, c in spans]

    def _trades(
        self,
        reader: TradeReader,
        symbol: str,
        day: date,
        spans: list[tuple[datetime, datetime]],
    ) -> list[_Entry]:
        entries = []
        for t in reader.trades(symbol, day, spans):
            if not any(o <= t.dt <= c for o, c in spans):
                raise ValueError(f"{symbol} {t.dt} 的成交不在交易日 {day} 的任何一節裡")
            entries.append((t.dt, _TRADE, symbol, t))
        return entries


def _product_of(code: str) -> str:
    """`TAIFEX.TX.202607` -> `TAIFEX.TX`；本來就是商品原樣回傳。"""
    return ".".join(code.split(".")[:2])


def _section_spans(
    session: Session,
    day: date,
    calendar: TradingCalendar,
    changes: dict[str, dict[str, time]],
) -> list[tuple[str, datetime, datetime]]:
    """
    交易日 `day` 每一節的（名字, 開盤, 收盤）。開盤時間在交易日分界（含）之後的節（期貨夜盤 15:00）在前一個交易日開，
    其他在當天；收盤早於開盤就是跨過午夜。`changes` 是最後交易日換掉的時間。
    """
    spans = []
    for s in session.sections:
        s = _changed(s, changes.get(s.name, {}))
        if s.open == s.close:
            raise ValueError(f"{session.name} 的 {s.name} 是一整天的一節，還不支援")
        on_previous = session.day_boundary != time(0) and s.open >= session.day_boundary
        open_date = calendar.previous_trading_day(day) if on_previous else day
        close_date = open_date + timedelta(days=1) if s.close < s.open else open_date
        spans.append(
            (
                s.name,
                datetime.combine(open_date, s.open),
                datetime.combine(close_date, s.close),
            )
        )
    return spans


def _changed(section: Section, change: dict[str, time]) -> Section:
    return section._replace(**change) if change else section
