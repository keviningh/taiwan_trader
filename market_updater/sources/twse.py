"""
臺灣證券交易所（www.twse.com.tw / openapi.twse.com.tw）：上市股票日線、上市代號清單、休市日、實際交易日。
只管連線與回傳原始內容；日期切段、欄位換算在 `taiwan_server.py`。
"""

from datetime import date

from sources.http import HttpClient

# 一檔上市股票一個月的日線，約 2010 年起
_STOCK_DAY_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY"
# 上市代號清單（含最近一個交易日的收盤）
_STOCK_DAY_ALL_URL = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
# 一年份的休市日與交易日說明
_HOLIDAY_SCHEDULE_URL = "https://www.twse.com.tw/rwd/zh/holidaySchedule/holidaySchedule"
# 一個月的市場成交資訊，一個實際有開市的日子一列（颱風停市也反映在這裡）
_MARKET_MONTHLY_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK"


class TwseClient:
    def __init__(self, request_interval: float) -> None:
        self._http = HttpClient(request_interval=request_interval)

    def fetch_stock_day(self, symbol: str, month: date) -> dict:
        """一檔上市股票 `month` 那個月的日線（日不管）。"""
        return self._http.get_json(
            _STOCK_DAY_URL,
            params={
                "response": "json",
                "stockNo": symbol,
                "date": month.strftime("%Y%m01"),
            },
        )

    def fetch_stock_day_all(self) -> list:
        return self._http.get_json(_STOCK_DAY_ALL_URL)

    def fetch_holiday_schedule(self, year: int) -> dict:
        """
        `year` 整年的休市日表，原樣回傳，例如
        {"stat": "ok", "fields": [...], "data": [["2021-01-01", 名稱, 說明], ...]}。
        網站沒有的年份（目前約 2021 年以前）`data` 是空的。
        """
        return self._http.get_json(
            _HOLIDAY_SCHEDULE_URL, params={"date": "%d0101" % year, "response": "json"}
        )

    def fetch_market_monthly(self, month: date) -> dict:
        """
        `month` 那個月（日不管）的市場成交資訊，原樣回傳。`data` 一個交易日一列，第一欄是民國日期；
        沒有資料的月份（還沒到）`stat` 不是 "OK"。
        """
        return self._http.get_json(
            _MARKET_MONTHLY_URL,
            params={"date": month.strftime("%Y%m01"), "response": "json"},
        )
