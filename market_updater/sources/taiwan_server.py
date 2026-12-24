"""
台灣市場的管理層：解析代號、切日期段、呼叫各網站（twse / tpex / taifex），把回應整理成
通用的 bar dict / 代號清單。不碰檔案、不做增量更新 —— 那是 `reference/`、`market/` 的事。
"""

import logging
from datetime import date, time

from common.contracts import add_months
from sources.taifex import TaifexClient
from sources.tpex import TpexClient
from sources.twse import TwseClient


# 休市日表裡標示「連假前最後交易 / 連假後開始交易」的列，那天其實有開市。但 2021、2022 年把連假前
# 只辦結算交割的日子也叫「最後交易日」，只有說明寫「2月8日市場無交易」：說明提到自己那天又寫無交易才算休市
_NON_HOLIDAY_MARKERS = ("開始交易", "最後交易")
_NO_TRADING_MARK = "無交易"
_NO_TRADING_NAME = "市場無交易，僅辦理結算交割作業"


class TaiwanServer:
    """
    代號格式：
    - 上市股票 "TWSE.2330"、上櫃股票 "TPEX.6488"
    - 期貨近月（每天取最近的月份）"TAIFEX.TX"、指定月份 "TAIFEX.TX.202609"
    公開網頁只有日線歷史，所以 bar 只有日線。
    """

    def __init__(
        self, twse: TwseClient, tpex: TpexClient, taifex: TaifexClient
    ) -> None:
        self.twse = twse
        self.tpex = tpex
        self.taifex = taifex

    def parse_inst_id(self, inst_id: str) -> tuple:
        """代號 -> (exchange, code, month)；只有指定月份的期貨才有 month。"""
        items = inst_id.split(".")
        exchange = items[0].upper()
        if exchange in ("TWSE", "TPEX"):
            return exchange, items[1], None
        elif exchange == "TAIFEX":
            month = items[2].strip() if len(items) > 2 and items[2].strip() else None
            return exchange, items[1].upper(), month
        else:
            raise Exception(
                "Unsupported exchange in %s, only TWSE/TPEX/TAIFEX are supported"
                % (inst_id)
            )

    def fetch_holiday_schedule(self, year: int) -> dict[date, str]:
        """
        `year` 整年事先公布的休市日，{date: 名稱}（含週末）；還沒公布回 {}。
        只標示交易日的列（連假前最後交易、連假後開始交易）不算。連線失敗直接丟例外。
        """
        logging.info("Fetching TWSE holiday schedule for %d..." % year)
        resp = self.twse.fetch_holiday_schedule(year)
        holidays = {}
        for date_str, name, desc in resp.get("data", []):
            d = date.fromisoformat(date_str)
            if any(marker in name for marker in _NON_HOLIDAY_MARKERS):
                own_day = f"{d.month}月{d.day}日{_NO_TRADING_MARK}"
                if own_day not in desc.replace("市場", ""):
                    continue
                name = _NO_TRADING_NAME
            holidays[d] = name.strip()
        return holidays

    def fetch_trading_days(self, month: date) -> list[date]:
        """
        `month` 那個月（日不管）實際有開市的日子，照日期排；還沒有資料的月份回 []。
        連線失敗直接丟例外。
        """
        logging.info("Fetching TWSE trading days for %s..." % month.strftime("%Y-%m"))
        resp = self.twse.fetch_market_monthly(month)
        if resp.get("stat") != "OK":
            return []
        return sorted(
            date.fromisoformat(self._roc_to_ad(row[0])) for row in resp["data"]
        )

    def fetch_stock_list(self) -> dict:
        """
        上市、上櫃最近一個交易日的清單，{"TWSE": {代號: 名稱}, "TPEX": {代號: 名稱}}。
        沒有過濾：權證、REIT、ETN 等都在裡面，要收哪些由呼叫端決定。
        """
        logging.info("Fetching TWSE listed stock list...")
        twse = {}
        for row in self.twse.fetch_stock_day_all():
            code = row.get("Code") or row.get("證券代號")
            name = row.get("Name") or row.get("證券名稱")
            if code and name:
                twse[code] = name

        logging.info("Fetching TPEX OTC stock list...")
        tpex = {}
        for row in self.tpex.fetch_stock_day_all():
            code = row.get("SecuritiesCompanyCode")
            name = row.get("CompanyName")
            if code and name:
                tpex[code] = name

        return {"TWSE": twse, "TPEX": tpex}

    def fetch_stock_bars(self, inst_id: str, start_date: date, end_date: date) -> list:
        """上市或上櫃股票（"TWSE.2330"）的日線；兩邊的網址、日期格式、欄位單位都不同。"""
        exchange, code, _month = self.parse_inst_id(inst_id)

        bars = []
        months = self._month_starts(start_date, end_date)
        for i, m in enumerate(months):
            try:
                if exchange == "TWSE":
                    resp = self.twse.fetch_stock_day(code, m)
                    rows = (
                        resp.get("data", [])
                        if resp and resp.get("stat") == "OK"
                        else []
                    )
                else:
                    resp = self.tpex.fetch_stock_day(code, m)
                    tables = resp.get("tables") if resp else None
                    rows = tables[0].get("data", []) if tables else []
            except Exception as e:
                logging.error(
                    "Error occured fetching %s %s %s: %s" % (exchange, code, m, e)
                )
                return []

            for row in rows:
                # TWSE：[日期, 成交股數, 成交金額(元), 開, 高, 低, 收, 漲跌, 筆數]
                # TPEX：[日期, 成交張數, 成交金額(仟元), 開, 高, 低, 收, 漲跌, 筆數]
                ad_date = self._roc_to_ad(row[0])
                bdate = date.fromisoformat(ad_date)
                if bdate < start_date or bdate > end_date:
                    continue

                if exchange == "TWSE":
                    volume = self._to_float(row[1])
                    turnover = self._to_float(row[2])
                else:
                    volume = self._to_float(row[1]) * 1000  # 張 -> 股
                    turnover = self._to_float(row[2]) * 1000  # 仟元 -> 元

                bars.append(
                    {
                        "date": bdate,
                        "time": time(13, 30),  # 收完的時刻
                        "open": self._to_float(row[3]),
                        "high": self._to_float(row[4]),
                        "low": self._to_float(row[5]),
                        "close": self._to_float(row[6]),
                        "volume": volume,
                        "turnover": turnover,
                        "open_interest": 0.0,
                        "trading_date": bdate,
                    }
                )

        bars.sort(key=lambda b: b["date"])
        return bars

    def fetch_futures_ticks(
        self, trading_date: date, product: str
    ) -> dict[date, list[dict]]:
        """
        一個交易日裡 `product`（例如 "TX"）所有月契約的逐筆成交，依月份分組；要存哪幾個月份由呼叫端決定。
        回傳 {月份: [{"date": date, "time": time, "price", "volume"}, ...]}，照時間排；
        抓不到回 {}，不丟例外，一天失敗不會中斷整個更新。
        """
        try:
            rows = self.taifex.fetch_daily_ticks(trading_date)
        except Exception as e:
            logging.error(
                "Error occured fetching TAIFEX ticks for %s: %s" % (trading_date, e)
            )
            return {}
        if not rows:
            return {}

        by_month = {}
        for row in rows:
            if row.get("商品代號") != product:
                continue

            month = row.get("到期月份(週別)", "")
            if not month.isdigit() or len(month) != 6:
                continue

            hhmmss = row["成交時間"].zfill(6)
            by_month.setdefault(date(int(month[:4]), int(month[4:]), 1), []).append(
                {
                    "date": date.fromisoformat(row["成交日期"]),
                    "time": time(int(hhmmss[:2]), int(hhmmss[2:4]), int(hhmmss[4:])),
                    "price": self._to_float(row.get("成交價格")),
                    # 買賣兩邊加總，除 2 才是口數
                    "volume": self._to_float(row.get("成交數量(B+S)")) / 2,
                }
            )

        return by_month

    def fetch_futures_settlements(self, product: str, d: date) -> dict[date, float]:
        """
        `d` 那天 `product` 各月份（只有月契約）一般時段的每日結算價，{月份: 價格}。
        到期合約在到期日當天沒有每日結算價，值是 0（改看 fetch_final_settlements）。連線失敗直接丟例外。
        """
        rows = self.taifex.fetch_futures_daily_range(product, d, d) or []
        settlements = {}
        for r in rows:
            month = r.get("到期月份(週別)", "").strip()
            if r.get("交易時段", "").strip() != "一般" or not (
                month.isdigit() and len(month) == 6
            ):
                continue
            settlements[date(int(month[:4]), int(month[4:]), 1)] = self._to_float(
                r["結算價"]
            )
        return settlements

    def fetch_final_settlements(self, product: str, year: int) -> dict[date, tuple]:
        """
        `product` 在 `year` 到期的月契約的最後結算日與最後結算價，{月份: (最後結算日, 價格)}。
        連線失敗直接丟例外。
        """
        result = {}
        for row in self.taifex.fetch_final_settlements(product, year):
            month = row["契約月份"]
            if not (month.isdigit() and len(month) == 6):
                continue  # 週契約
            settle_day = date.fromisoformat(row["最後結算日"].replace("/", "-"))
            result[date(int(month[:4]), int(month[4:]), 1)] = (
                settle_day,
                self._to_float(row["最後結算價"]),
            )
        return result

    # ---- 網站格式的轉換 ----

    @staticmethod
    def _to_float(v, default: float = 0.0) -> float:
        if v is None:
            return default
        v = str(v).replace(",", "").strip()
        if v in ("", "--", "X"):
            return default
        try:
            return float(v)
        except ValueError:
            return default

    @staticmethod
    def _roc_to_ad(roc_date: str) -> str:
        """民國日期 "114/01/05" -> "2025-01-05"。"""
        parts = roc_date.strip().split("/")
        year = int(parts[0]) + 1911
        return "%04d-%02d-%02d" % (year, int(parts[1]), int(parts[2]))

    @staticmethod
    def _month_starts(start_date: date, end_date: date) -> list[date]:
        """[start_date, end_date] 每個月的 1 號（股票日線一次查一個月）。"""
        months = [start_date.replace(day=1)]
        while (month := add_months(months[-1], 1)) <= end_date:
            months.append(month)
        return months
