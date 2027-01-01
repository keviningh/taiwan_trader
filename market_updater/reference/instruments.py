"""
標的名冊 -> storage/reference/instruments.json：{代號: 條目}，代號是「交易所.交易所自己的代號」（TWSE.2330、TAIFEX.TX202611）。
只有身分（名稱、屬於哪個商品），規格在 products.json。欄位只放在有意義的地方：
- 股票、ETF：{name, product, last_listed}。從證交所、櫃買中心的清單來；逐檔合併、不刪除，清單裡沒出現的留著，
  `last_listed` 停在最後一次出現在清單上的那天。同一個交易所最大的 last_listed 就是上次抓清單的日期，
  等於它的就是還在。跨月了、或追蹤清單裡有名冊沒有的股票才抓（要連網）
- 期貨：{name, product}。由合約規則產生，跟 tick 存的是同一批合約（每個交易日的近月往後數 months 個月份）；
  到期日、還在不在用規則算，不存。每次都算（不用連網），有新合約才寫檔

load 讀檔，update_* 更新並寫回（回傳有沒有變），get 取一筆。只讀不更新就不用呼叫 update_*。
之後加別的市場（例如幣圈）的更新程式時，這份會有兩個寫入者，到時候照市場拆檔。
"""

import json
import logging
from datetime import date
from pathlib import Path

from common.calendar import TradingCalendar
from common.contracts import ContractRules, add_months
from common.products import ProductCatalog
from sources.taiwan_server import TaiwanServer

STOCK_EXCHANGES = ("TWSE", "TPEX")
FUTURES_EXCHANGE = "TAIFEX"
# 以外幣交易的 ETF，看代號第 6 碼
_FOREIGN_ETF_MARKS = {"TWSE": "KMSC", "TPEX": "KC"}
# 這次的檔數不到上次的這個比例就不寫入（網站出錯只回部分清單時，不要把其他的都當成下市）
_MIN_COUNT_RATIO = 0.9


class Instruments:
    def __init__(self, path: Path, data: dict) -> None:
        self.path = path
        self._data = data  # {代號: 條目}，跟檔案一樣

    @classmethod
    def load(cls, reference_path: Path) -> "Instruments":
        path = reference_path / "instruments.json"
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        return cls(path, data)

    def get(self, inst_id: str) -> dict | None:
        """例如 get("TWSE.2330") -> {"name": "台積電", "product": "STK", "last_listed": "20261021"}；沒有回 None。"""
        return self._data.get(inst_id)

    # ---- 股票 ----

    def update_stocks(self, server: TaiwanServer, stocks: list) -> bool:
        """`stocks` 是追蹤清單（例如 ["TWSE.2330"]），有名冊沒有的就當次抓，不等跨月。"""
        logging.info("=============== Instrument Update (stocks) ===============")
        month = date.today().strftime("%Y%m")
        stale = [ex for ex in STOCK_EXCHANGES if self._last_listed(ex)[:6] != month]
        unknown = [s for s in stocks if s not in self._data]
        if not stale and not unknown:
            logging.info("[Stocks] No update needed (refreshed this month)")
            return False
        if unknown:
            logging.info(f"[Stocks] Not in the registry yet: {', '.join(unknown)}")

        today = date.today().strftime("%Y%m%d")
        try:
            listed = server.fetch_stock_list()
        except Exception as e:
            logging.error(f"[Stocks] Stock list failed: {e}")
            return False  # 名冊照舊，下次再抓
        changed = False
        for exchange in STOCK_EXCHANGES:
            found = {}
            for code, name in listed[exchange].items():
                product = self._classify_stock(exchange, code)
                if product:
                    found[f"{exchange}.{code}"] = {
                        "name": name,
                        "product": product,
                        "last_listed": today,
                    }

            alive = self._alive_count(exchange)
            if len(found) < alive * _MIN_COUNT_RATIO:
                logging.error(
                    f"[{exchange}] Got {len(found)} symbols, last time {alive}; not written"
                )
                continue
            self._data.update(found)
            changed = True
            logging.info(f"[{exchange}] Updated ({len(found)} symbols)")

        if changed:
            self._save()
        return changed

    def _last_listed(self, exchange: str) -> str:
        """這個交易所上次抓清單的日期 = 最大的 last_listed；還沒有回 ""。"""
        prefix = exchange + "."
        return max(
            (v["last_listed"] for k, v in self._data.items() if k.startswith(prefix)),
            default="",
        )

    def _alive_count(self, exchange: str) -> int:
        last = self._last_listed(exchange)
        prefix = exchange + "."
        return sum(
            1
            for k, v in self._data.items()
            if k.startswith(prefix) and v["last_listed"] == last
        )

    @staticmethod
    def _classify_stock(exchange: str, code: str) -> str | None:
        """只收 ETF（00 開頭，外幣的不收）與 STK（4 碼數字）；REIT、ETN、特別股、DR、權證回 None。"""
        if code.startswith("00"):
            if len(code) >= 6 and code[5] in _FOREIGN_ETF_MARKS[exchange]:
                return None
            return "ETF"
        if len(code) == 4 and code.isdigit():
            return "STK"
        return None

    # ---- 期貨 ----

    def update_futures(
        self,
        catalog: ProductCatalog,
        calendar: TradingCalendar,
        futures: list,
        start: date,
        months: int,
    ) -> bool:
        """
        `futures` 例如 ["TX"]；從 `start` 到今天每個交易日的近月往後數 `months` 個月份（跟 tick 同一條規則）。
        只新增、不刪除；有新合約或名稱變了才寫檔。
        """
        logging.info("=============== Instrument Update (futures) ===============")
        found = {}
        for product in futures:
            spec = catalog.get(FUTURES_EXCHANGE, product)
            rules = ContractRules(spec, calendar)
            for day in calendar.trading_days(start, date.today()):
                front = rules.front_month(day)
                for i in range(months):
                    month = add_months(front, i)
                    found[f"{FUTURES_EXCHANGE}.{rules.symbol(month).future_code}"] = {
                        "name": f"{spec.name} {month:%Y/%m}",
                        "product": product,
                    }

        new = {k: v for k, v in found.items() if self._data.get(k) != v}
        if not new:
            logging.info(f"[{FUTURES_EXCHANGE}] No update needed (unchanged)")
            return False
        self._data.update(new)
        self._save()
        logging.info(
            f"[{FUTURES_EXCHANGE}] Updated (+{len(new)}: {', '.join(sorted(new))})"
        )
        return True

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(dict(sorted(self._data.items())), indent=4, ensure_ascii=False)
            + "\n",
            encoding="utf-8",
        )
