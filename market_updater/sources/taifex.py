"""
臺灣期貨交易所（www.taifex.com.tw）：期貨日線、每日逐筆成交（Big5 CSV）、指數期貨最後結算價（HTML 表格）。
只管連線、解碼、解析成 dict；挑月份、換算成交量在 `taiwan_server.py`。
"""

import io
import re
import zipfile
from datetime import date

from sources.http import HttpClient, parse_csv

# 期貨日線下載，一次最多 31 天
_FUT_DATA_DOWN_URL = "https://www.taifex.com.tw/cht/3/futDataDown"
# 每個交易日一個 zip，含所有商品、所有月份。只留最近約 30 個交易日；
# 更早的日期會轉到 404 頁（HTTP 200、text/html），不是 HTTP 錯誤
_DAILY_TICKS_URL = "https://www.taifex.com.tw/file/taifex/Dailydownload/DailydownloadCSV/Daily_%Y_%m_%d.zip"
# 指數期貨的最後結算價，一個到期的合約（月、週）一列。平常不到一秒，偶爾會慢到幾十秒，timeout 放寬
_FINAL_SETTLEMENT_URL = "https://www.taifex.com.tw/cht/5/futIndxFSP"
# 頁面上的商品組（同一組共用最後結算價）
_FINAL_SETTLEMENT_GROUPS = {"TX": "1", "MTX": "1", "TMF": "1"}
# 一列：<TD>最後結算日</TD><TD>契約月份</TD><TD>最後結算價</TD>
_FINAL_SETTLEMENT_ROW = re.compile(
    r"<TD[^>]*>(\d{4}/\d\d/\d\d)</TD>\s*<TD[^>]*>([\dW]+)\s*</TD>\s*<TD[^>]*>([\d.,]+)</TD>"
)


class TaifexClient:
    def __init__(self, request_interval: float) -> None:
        self._http = HttpClient(request_interval=request_interval)

    def fetch_futures_daily_range(
        self, product: str, start_date: date, end_date: date
    ) -> list | None:
        """
        一個期貨商品 [start_date, end_date]（最多 31 天）的日線；拿不到回 None，否則是中文欄名的 dict，例如
        {"交易日期": "2026/08/03", "契約": "TX", "到期月份(週別)": "202608  ",
         "開盤價": "43186", ..., "成交量": "69550", "未沖銷契約數": "109589", "交易時段": "一般"}。
        所有月份（週、月）混在一起，一個 (日期, 月份) 一列。
        """
        body = self._http.post_bytes(
            _FUT_DATA_DOWN_URL,
            data={
                "down_type": "1",
                "commodity_id": product,
                "commodity_id2": "",
                "queryStartDate": start_date.strftime("%Y/%m/%d"),
                "queryEndDate": end_date.strftime("%Y/%m/%d"),
            },
        )
        text = body.decode("big5", errors="replace")
        if "DateTime error" in text or text.lstrip().lower().startswith("<html"):
            return None  # 查詢被拒時回 HTML 錯誤頁，不是 HTTP 錯誤

        header, data_rows = parse_csv(text)
        if header is None:
            return None

        min_cols = len(header) - 1
        data_rows = [r for r in data_rows if len(r) >= min_cols and r[0]]
        if not data_rows:
            return None

        return [dict(zip(header, row)) for row in data_rows]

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

    def fetch_final_settlements(self, product: str, year: int) -> list[dict]:
        """
        `product` 在 `year` 整年到期的合約的最後結算價，例如
        {"最後結算日": "2026/07/15", "契約月份": "202607", "最後結算價": "45830"}；週契約的月份像 "202610W2"。
        """
        if product not in _FINAL_SETTLEMENT_GROUPS:
            raise KeyError(f"no {product} on the final settlement price page")
        resp = self._http.request(
            "POST",
            _FINAL_SETTLEMENT_URL,
            timeout=180,
            data={
                "commodityIds": _FINAL_SETTLEMENT_GROUPS[product],
                "start_year": str(year),
                "start_month": "01",
                "end_year": str(year),
                "end_month": "12",
                "button": "送出查詢",
            },
        )
        resp.encoding = "utf-8"
        return [
            {"最後結算日": d, "契約月份": m, "最後結算價": price}
            for d, m, price in _FINAL_SETTLEMENT_ROW.findall(resp.text)
        ]
