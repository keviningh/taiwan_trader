"""
期貨市場的資料（FuturesMarket）：只抓追蹤清單裡的商品，每種資料一個 update_* 方法，都透過 Storage 寫。

update_ticks：tick（TAIFEX.<商品>.<月份>_tick_<交易日>.dsb），一個交易日一個合約一個檔。要存哪些由規則決定：最近 _RETENTION_TRADING_DAYS 個交易日（期交所只留這麼久，更早的缺了也抓不回來），
每天存那天的近月往後數 `months` 個月份。減掉已經有的 (合約, 交易日)，缺的那天抓一次期交所的檔案、
只寫缺的合約；中間漏掉的日子、少了某個月份，只要還在期交所保留的範圍內，下次跑就會補上。
一天的檔案要等日盤進來才存，存了就不再動。
"""

import logging
from datetime import date, time, timedelta

from common.calendar import TradingCalendar
from common.contracts import ContractRules, add_months
from common.products import ProductCatalog
from sources.taiwan_server import TaiwanServer
from storage.records import Tick
from storage.store import Storage

EXCHANGE = "TAIFEX"
_RETENTION_TRADING_DAYS = 30

# 當天的檔案在日盤收盤（13:45）前只有夜盤，之後才重新公布整天的。近月最後一筆在這個時間之後，就當作日盤進來了
_DAY_SESSION_LIKELY_INCLUDED_TIME = time(13, 0)


class FuturesMarket:
    def __init__(
        self,
        server: TaiwanServer,
        storage: Storage,
        products: ProductCatalog,
        calendar: TradingCalendar,
        futures: list,
    ) -> None:
        self.server = server
        self.storage = storage
        self.products = products
        self.calendar = calendar
        self.futures = futures  # 追蹤清單，例如 ["TX"]

    def update_ticks(self, months: int) -> bool:
        """`months`：每天存近月往後數幾個月份，例如 2 = 近月與下個月。回傳有沒有寫入。"""
        logging.info("=============== Futures Ticks ===============")
        changed = False
        for product in self.futures:
            spec = self.products.get(EXCHANGE, product)
            rules = ContractRules(spec, self.products.expiry_of(spec), self.calendar)
            changed |= self._update_ticks(product, rules, months)
        return changed

    def _update_ticks(self, product: str, rules: ContractRules, months: int) -> bool:
        missing = self._missing_ticks(product, rules, months)
        if not missing:
            logging.info(f"[{product}] No update needed (all ticks on file)")
            return False

        changed = False

        for day, wanted in missing.items():
            by_symbol = self.server.fetch_futures_ticks(day, product)
            if not by_symbol:
                logging.info(f"[{product}] No tick data available for {day}")
                continue

            front = f"{product}{rules.front_month(day):%Y%m}"
            if not self._day_session_included(by_symbol.get(front, []), day):
                logging.info(f"[{product}] {day}'s archive doesn't complete yet")
                continue

            for month in wanted:
                symbol = f"{product}{month:%Y%m}"
                ticks = by_symbol.get(symbol)
                if not ticks:
                    logging.warning(f"[{product}] {symbol} has no trades on {day}")
                    continue
                self.storage.write_ticks(
                    f"{EXCHANGE}.{product}.{month:%Y%m}",
                    symbol,
                    day,
                    [
                        Tick(t["date"], t["time"], t["price"], t["volume"])
                        for t in ticks
                    ],
                )
                logging.info(f"[{product}] {symbol}: +{len(ticks)} ticks ({day})")
                changed = True
        return changed

    def _missing_ticks(self, product: str, rules: ContractRules, months: int) -> dict:
        """{交易日: [缺的月份]}，照日期排；只看最近 _RETENTION_TRADING_DAYS 個交易日到今天。"""
        today = date.today()
        window = self.calendar.trading_days(today - timedelta(days=60), today)
        on_disk = {
            (t.code, t.day) for t in self.storage.scan_ticks(f"{EXCHANGE}.{product}")
        }

        missing = {}
        for day in window[-_RETENTION_TRADING_DAYS:]:
            front = rules.front_month(day)
            want = [
                m
                for m in (add_months(front, i) for i in range(months))
                if (f"{EXCHANGE}.{product}.{m:%Y%m}", day) not in on_disk
            ]
            if want:
                missing[day] = want
        return missing

    @staticmethod
    def _day_session_included(front_ticks: list, trading_date: date) -> bool:
        """
        這天的檔案有沒有日盤：看**近月**的最後一筆是不是當天、13:00 之後。完整與否是整份期交所檔案的事，
        遠月 13:00 後可能剛好沒成交，不能每個合約都要求。不能看所有 tick 的最大時間 —— 前一晚夜盤的
        22:00 比日盤的 13:45 晚。
        """
        if not front_ticks:
            return False
        last = front_ticks[-1]
        return (
            last["date"] == trading_date
            and last["time"] >= _DAY_SESSION_LIKELY_INCLUDED_TIME
        )
