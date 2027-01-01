"""
tick -> 每個合約的 1 分 K（例如 TAIFEX.TX.202607_m1），透過 Storage。期貨 bar 的源頭：連續合約從這裡接，
之後的引擎照合約播。update 寫檔並回傳有沒有變、get 拿結果。

已經建過的交易日不再從 tick 重算（tick 存了就是定案的）。只建到日曆核對過的那天（confirmed_through）：之後的日子
可能是還沒發現的臨時停市（颱風），等日曆確認了再建。
"""

import logging
from collections import defaultdict
from datetime import date

from common.calendar import TradingCalendar
from common.products import ProductCatalog
from common.sessions import ProductSessions
from common.symbol import Symbol
from market.bars import ticks_to_bars
from storage.records import Bar
from storage.store import Storage

EXCHANGE = "TAIFEX"
_BASE_SECONDS = 60  # 1 分 K


class ContractBars:
    def __init__(self, storage: Storage) -> None:
        self.storage = storage
        self._bars = {}  # symbol -> list[Bar]，讀過或建過就留著

    def get(self, symbol: str) -> list[Bar]:
        """一個合約的 1 分 K（照時間排，有 trading_date），例如 TAIFEX.TX.202608；還沒有回 []。"""
        if symbol not in self._bars:
            self._bars[symbol] = self.storage.read_bars(symbol, "m1")
        return self._bars[symbol]

    def update(
        self, catalog: ProductCatalog, calendar: TradingCalendar, futures: list
    ) -> bool:
        """補上新的交易日並寫回；回傳有沒有變。`futures` 例如 ["TX"]。"""
        logging.info("=============== Contract Bar Update ===============")
        changed = False
        for product in futures:
            sessions = ProductSessions(catalog.get(EXCHANGE, product), calendar)
            changed |= self._update_product(
                product, sessions, calendar.confirmed_through
            )
        return changed

    def _update_product(
        self, product: str, sessions: ProductSessions, confirmed: date | None
    ) -> bool:
        if confirmed is None:
            logging.error(f"[{product}] Skipped: the calendar has no confirmed day yet")
            return False
        days: dict[str, list[date]] = defaultdict(list)  # symbol -> 有 tick 的交易日
        waiting = False
        for t in self.storage.scan_ticks(f"{EXCHANGE}.{product}"):
            if t.day <= confirmed:
                days[t.symbol].append(t.day)
            else:
                waiting = True
        if waiting:
            logging.info(
                f"[{product}] ticks after {confirmed} wait until the calendar confirms them"
            )

        changed = False
        for symbol in sorted(days):
            bars = self.get(symbol)
            built = {b.trading_date for b in bars}
            new_days = sorted(d for d in days[symbol] if d not in built)
            if not new_days:
                continue
            for day in new_days:
                bars.extend(self._build_day(symbol, day, sessions))
            bars.sort(key=lambda b: b.trading_date)  # 同一天內照時間，sort 是穩定的
            self.storage.write_bars(symbol, "m1", bars)
            logging.info(
                f"[{symbol}] m1: +{len(new_days)} days (through {new_days[-1]})"
            )
            changed = True
        if not changed:
            logging.info(
                f"[{product}] contract m1: No update needed (no new tick data)"
            )
        return changed

    def _build_day(
        self, symbol: str, day: date, sessions: ProductSessions
    ) -> list[Bar]:
        sections = sessions.sections_on(Symbol.parse(symbol), day)
        ticks = self.storage.read_ticks(symbol, day)
        try:
            return ticks_to_bars(ticks, day, _BASE_SECONDS, sections)
        except ValueError as e:
            raise ValueError(f"[{symbol}] {e}") from e
