"""
證券櫃檯買賣中心（www.tpex.org.tw）：上櫃股票日線、上櫃代號清單。
只管連線與回傳原始內容；日期切段、欄位換算在 `taiwan_server.py`。
"""

from datetime import date

from sources.http import HttpClient

# 一檔上櫃股票一個月的日線
_STOCK_DAY_URL = "https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingStock"
# 上櫃主板代號清單（含最近一個交易日的收盤）
_STOCK_DAY_ALL_URL = (
    "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"
)


class TpexClient:
    def __init__(self, request_interval: float) -> None:
        self._http = HttpClient(request_interval=request_interval)

    def fetch_stock_day(self, symbol: str, month: date) -> dict:
        """一檔上櫃股票 `month` 那個月的日線（日不管）。"""
        return self._http.get_json(
            _STOCK_DAY_URL,
            params={
                "code": symbol,
                "date": month.strftime("%Y/%m/01"),
                "id": "",
                "response": "json",
            },
        )

    def fetch_stock_day_all(self) -> list:
        return self._http.get_json(_STOCK_DAY_ALL_URL)
