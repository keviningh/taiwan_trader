"""
外部來源共用的 HTTP 工具：節流、送出請求、檢查狀態、解碼。不知道任何網站的網址或欄位 ——
那是 `sources/<市場>/` 底下各網站的事。

每個網站各自持有一個 `HttpClient`，節流因此各算各的（網站的限速本來就分開）。
"""

import csv
import io
import time

import requests

_DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
}


class HttpClient:
    def __init__(self, request_interval: float = 0.5) -> None:
        self._last_request = 0.0
        self._request_interval = request_interval  # 兩次請求之間至少隔幾秒

    def request(
        self, method: str, url: str, timeout: float = 30, **kwargs
    ) -> requests.Response:
        """節流 -> 送出 -> 記下時間 -> 檢查 HTTP 狀態。"""
        self._throttle()
        send = requests.get if method == "GET" else requests.post
        resp = send(
            url, headers=_DEFAULT_HEADERS, timeout=timeout, verify=True, **kwargs
        )
        self._last_request = time.time()
        resp.raise_for_status()
        return resp

    def get_json(self, url: str, params: dict | None = None):
        resp = self.request("GET", url, params=params)
        resp.encoding = "utf-8"
        return resp.json()

    def post_bytes(self, url: str, data: dict | None = None) -> bytes:
        return self.request("POST", url, data=data).content

    def _throttle(self) -> None:
        elapsed = time.time() - self._last_request
        if elapsed < self._request_interval:
            time.sleep(self._request_interval - elapsed)


def parse_csv(text: str) -> tuple:
    """
    已經解碼好的 CSV 文字 -> (表頭, 資料列)，每一格去頭尾空白、空行丟掉。資料不到兩列回 (None, None)。
    """
    rows = list(csv.reader(io.StringIO(text)))
    if len(rows) < 2:
        return None, None

    header = [h.strip() for h in rows[0]]
    data_rows = [[c.strip() for c in row] for row in rows[1:] if row]
    return header, data_rows
