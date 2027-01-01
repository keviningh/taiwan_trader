"""期交所的回應解成一列一個 dict；查不到的時候它回 HTML，不是 HTTP 錯誤。"""

import io
import zipfile
from datetime import date
from types import SimpleNamespace

from sources.taifex import TaifexClient

DAY = date(2026, 7, 7)
TICKS = "成交日期,商品代號,成交價格\n20260707,TX     ,20000\n"


def client(content: bytes, content_type: str) -> TaifexClient:
    """不管問什麼，都回這一份。"""
    response = SimpleNamespace(
        content=content,
        headers={"Content-Type": content_type},
    )
    taifex = TaifexClient(request_interval=0)
    taifex._http = SimpleNamespace(request=lambda method, url, **kwargs: response)
    return taifex


def test_daily_ticks_come_from_a_big5_zip():
    file = io.BytesIO()
    with zipfile.ZipFile(file, "w") as zf:
        zf.writestr("Daily.csv", TICKS.encode("big5"))
    rows = client(file.getvalue(), "application/zip").fetch_daily_ticks(DAY)
    assert rows == [{"成交日期": "20260707", "商品代號": "TX", "成交價格": "20000"}]


def test_days_without_a_file_give_none():
    page = client(b"<html>404</html>", "text/html; charset=utf-8")
    assert page.fetch_daily_ticks(DAY) is None
