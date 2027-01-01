"""
股票市場的資料（StockMarket）：只抓追蹤清單裡的，每種資料一個 update_* 方法，都透過 Storage 寫。

update_daily_bars：股票日線（<交易所>.<商品>.<代號>_d）。商品（STK / ETF）從名冊查，所以要在名冊的
`update_stocks()` 之後跑。每次從檔案最後一列那個月的 1 號重抓（沒有檔案就從 _DEFAULT_START），照日期合併：新的加入、數字不同的
換成新的、這次沒抓到的留著。網站會在事後修正成交量（盤後定價、零股晚一點才算進當天），只往後接會留著舊數字。
只抓到日曆核對過的那天（confirmed_through），跟 1 分 K 一致。
"""

import logging
from datetime import date

from common.calendar import TradingCalendar
from common.symbol import Symbol
from reference.instruments import Instruments
from sources.taiwan_server import TaiwanServer
from storage.records import Bar
from storage.store import Storage

_DEFAULT_START = date(2021, 1, 1)
_VALUE_FIELDS = ("open", "high", "low", "close", "volume", "turnover", "open_interest")


class StockMarket:
    def __init__(
        self,
        server: TaiwanServer,
        storage: Storage,
        instruments: Instruments,
        calendar: TradingCalendar,
        stocks: list,
    ) -> None:
        self.server = server
        self.storage = storage
        self.instruments = instruments
        self.calendar = calendar
        self.stocks = stocks  # 追蹤清單，例如 ["TWSE.2330"]，跟名冊的鍵同格式

    def update_daily_bars(self) -> bool:
        """回傳有沒有寫入。"""
        logging.info("=============== Stock Daily Bars ===============")
        if self.calendar.confirmed_through is None:
            logging.error("[Stocks] Skipped: the calendar has no confirmed day yet")
            return False
        changed = False
        for inst_id in self.stocks:
            info = self.instruments.get(inst_id)
            if info is None:
                logging.error(f"[{inst_id}] Not in the instrument registry; skipped")
                continue

            exchange, code = inst_id.split(".")
            symbol = str(Symbol(exchange, info["product"], code))
            changed |= self._update_daily_bars(inst_id, symbol)
        return changed

    def _update_daily_bars(self, inst_id: str, symbol: str) -> bool:
        rows = self.storage.read_bars(symbol, "d")
        start_date = rows[-1].date.replace(day=1) if rows else _DEFAULT_START
        end_date = self.calendar.confirmed_through

        bars = [
            Bar(**b)
            for b in self.server.fetch_stock_bars(inst_id, start_date, end_date)
        ]
        if not bars:
            logging.info(f"[{inst_id}] No bars from {start_date}")
            return False

        by_date = {r.date: r for r in rows}
        added, revised = 0, []
        for bar in bars:
            old = by_date.get(bar.date)
            if old is None:
                added += 1
            else:
                changes = [
                    f"{f} {getattr(old, f)} -> {getattr(bar, f)}"
                    for f in _VALUE_FIELDS
                    if getattr(old, f) != getattr(bar, f)
                ]
                if not changes:
                    continue
                revised.append((bar.date, changes))
            by_date[bar.date] = bar

        unchanged = len(bars) - added - len(revised)
        logging.info(
            f"[{inst_id}] +{added} new, {len(revised)} revised, {unchanged} unchanged"
            f" (through {bars[-1].date})"
        )
        for bar_date, changes in revised:
            logging.info(f"[{inst_id}]   revised {bar_date}: " + ", ".join(changes))
        if not (added or revised):
            return False
        self.storage.write_bars(symbol, "d", [by_date[d] for d in sorted(by_date)])
        return True
