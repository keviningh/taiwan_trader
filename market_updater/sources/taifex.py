"""
臺灣期貨交易所（www.taifex.com.tw）：每日逐筆成交（Big5 CSV）。
只管連線、解碼、解析成 dict；挑月份、換算成交量在 `taiwan_server.py`。
"""

import io
import zipfile
from datetime import date

from sources.http import HttpClient, parse_csv

# 每個交易日一個 zip，含所有商品、所有月份。只留最近約 30 個交易日；
# 更早的日期會轉到 404 頁（HTTP 200、text/html），不是 HTTP 錯誤
_DAILY_TICKS_URL = "https://www.taifex.com.tw/file/taifex/Dailydownload/DailydownloadCSV/Daily_%Y_%m_%d.zip"


class TaifexClient:
    def __init__(self, request_interval: float) -> None:
        self._http = HttpClient(request_interval=request_interval)

    def fetch_daily_ticks(self, trading_date: date) -> list | None:
        """
        一個交易日的逐筆成交（所有商品、所有月份）；拿不到（太舊、非交易日、還沒公布）回 None，
        否則是中文欄名的 dict，例如
        {"成交日期": "20260804", "商品代號": "TX", "到期月份(週別)": "202608",
         "成交時間": "150000", "成交價格": "43453", "成交數量(B+S)": "148"}。
        - 「成交日期」是實際的日曆日，夜盤會是 `trading_date` 的前一天；整份檔案屬於 `trading_date` 這個交易日。
        - 「成交數量(B+S)」是買賣兩邊加總，等於實際口數的兩倍。
        """
        resp = self._http.request(
            "GET", trading_date.strftime(_DAILY_TICKS_URL), timeout=60
        )

        if resp.headers.get("Content-Type", "").startswith("text/html"):
            return None  # 沒有的日期轉到 404 頁

        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            raw = zf.read(zf.namelist()[0])
        text = raw.decode("big5", errors="replace")

        header, data_rows = parse_csv(text)
        if header is None:
            return None
        return [dict(zip(header, row)) for row in data_rows]
