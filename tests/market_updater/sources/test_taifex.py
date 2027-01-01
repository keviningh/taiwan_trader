"""期交所的回應解成一列一個 dict；查不到的時候它回 HTML，不是 HTTP 錯誤。"""

import io
import zipfile
from datetime import date
from types import SimpleNamespace

import pytest
from sources.taifex import TaifexClient

DAY = date(2026, 7, 7)
TICKS = "成交日期,商品代號,成交價格\n20260707,TX     ,20000\n"


def client(content: bytes, content_type: str) -> TaifexClient:
    """不管問什麼，都回這一份。"""
    response = SimpleNamespace(
        content=content,
        text=content.decode("utf-8", errors="replace"),
        headers={"Content-Type": content_type},
    )
    taifex = TaifexClient(request_interval=0)
    taifex._http = SimpleNamespace(
        request=lambda method, url, **kwargs: response,
        post_bytes=lambda url, data: content,
    )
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


def test_daily_range():
    text = "交易日期,契約,結算價\n2026/07/07,TX,20000\n"
    rows = client(text.encode("big5"), "text/csv").fetch_futures_daily_range(
        "TX", DAY, DAY
    )
    assert rows == [{"交易日期": "2026/07/07", "契約": "TX", "結算價": "20000"}]


@pytest.mark.parametrize("body", [" <html>error</html>", "DateTime error", ""])
def test_refused_query_gives_none(body):
    refused = client(body.encode("big5"), "text/html")
    assert refused.fetch_futures_daily_range("TX", DAY, DAY) is None


def test_final_settlement_table():
    """月契約和週契約都在同一張表。"""
    page = """
      <TR><TD align="center">2026/07/15</TD>
          <TD align="center">202607 </TD><TD align="right">45,830</TD></TR>
      <TR><TD align="center">2026/07/08</TD>
          <TD align="center">202607W2</TD><TD align="right">45,100.5</TD></TR>
    """
    rows = client(page.encode(), "text/html").fetch_final_settlements("TX", 2026)
    assert [tuple(row.values()) for row in rows] == [
        ("2026/07/15", "202607", "45,830"),
        ("2026/07/08", "202607W2", "45,100.5"),
    ]


def test_product_without_a_settlement_page_raises():
    with pytest.raises(KeyError, match="no XX"):
        client(b"", "text/html").fetch_final_settlements("XX", 2026)
