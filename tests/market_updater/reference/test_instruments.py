"""標的名冊：收哪些股票、什麼時候重抓、抓到一半的清單不寫。"""

from datetime import date
from pathlib import Path

import pytest
from reference import instruments
from reference.instruments import Instruments

from tests.samples import CALENDAR, CATALOG

TODAY = date(2026, 7, 14)
TSMC = {"name": "台積電", "product": "STK", "last_listed": "20260714"}


class FakeServer:
    def __init__(self, twse: dict[str, str], tpex: dict[str, str]) -> None:
        self._listed = {"TWSE": twse, "TPEX": tpex}
        self.times = 0

    def fetch_stock_list(self) -> dict:
        self.times += 1
        return self._listed


@pytest.fixture(autouse=True)
def today(set_today):
    set_today(instruments, TODAY)


def saved(folder: Path) -> dict:
    return Instruments.load(folder)._data


def test_new_registry(tmp_path):
    server = FakeServer({"2330": "台積電", "030001": "權證"}, {"6488": "環球晶"})
    folder = tmp_path / "reference"  # 還沒有的資料夾會建
    assert Instruments.load(folder).update_stocks(server, ["TWSE.2330"]) is True
    assert saved(folder) == {
        "TPEX.6488": {"name": "環球晶", "product": "STK", "last_listed": "20260714"},
        "TWSE.2330": TSMC,
    }


@pytest.mark.parametrize(
    "exchange, code, product",
    [
        ("TWSE", "2330", "STK"),
        ("TWSE", "0050", "ETF"),
        ("TWSE", "00631L", "ETF"),
        ("TWSE", "00625K", None),  # 外幣交易的 ETF
        ("TPEX", "00679B", "ETF"),
        ("TPEX", "00687C", None),
        ("TWSE", "2881A", None),  # 特別股
        ("TWSE", "01001T", None),  # REIT
        ("TWSE", "030001", None),  # 權證
    ],
)
def test_which_codes_are_kept(exchange, code, product):
    assert Instruments._classify_stock(exchange, code) == product


def registry(folder: Path, last_listed: str, count: int) -> Instruments:
    """上市 `count` 檔、上櫃 1 檔。"""
    entry = {"name": "-", "product": "STK", "last_listed": last_listed}
    data = {f"TWSE.{1101 + i}": entry for i in range(count)}
    return Instruments(folder / "instruments.json", {**data, "TPEX.6488": entry})


def test_fetched_once_a_month_unless_a_tracked_stock_is_missing(tmp_path):
    server = FakeServer({"1101": "台泥", "2330": "台積電"}, {"6488": "環球晶"})
    this_month = registry(tmp_path, "20260701", count=1)
    assert this_month.update_stocks(server, ["TWSE.1101"]) is False
    assert server.times == 0
    assert this_month.update_stocks(server, ["TWSE.2330"]) is True
    assert this_month.get("TWSE.2330") == TSMC
    last_month = registry(tmp_path, "20260630", count=1)
    assert last_month.update_stocks(server, ["TWSE.1101"]) is True


@pytest.mark.parametrize("found, is_written", [(9, True), (8, False)])
def test_list_that_shrinks_too_much_is_not_written(tmp_path, found, is_written):
    """10 檔剩 9 檔是下市，那一檔留著；剩 8 檔當成網站出錯。"""
    book = registry(tmp_path, "20260630", count=10)
    server = FakeServer({str(1101 + i): "-" for i in range(found)}, {"6488": "-"})
    book.update_stocks(server, [])
    today = "20260714" if is_written else "20260630"
    assert book.get("TWSE.1101")["last_listed"] == today
    assert book.get("TWSE.1110")["last_listed"] == "20260630"


def test_failed_download_keeps_the_registry(tmp_path):
    class Down:
        def fetch_stock_list(self):
            raise ConnectionError("no answer")

    assert Instruments.load(tmp_path).update_stocks(Down(), []) is False
    assert saved(tmp_path) == {}


def test_futures_contracts_come_from_the_expiry_rule(tmp_path):
    """07-15 到期：之前的近月是 07，之後是 08，各往後數一個月。"""
    book = Instruments.load(tmp_path)
    args = CATALOG, CALENDAR, ["TX"]
    assert book.update_futures(*args, start=date(2026, 7, 13), months=2) is True
    assert saved(tmp_path) == {
        "TAIFEX.TX202607": {"name": "臺股期貨 2026/07", "product": "TX"},
        "TAIFEX.TX202608": {"name": "臺股期貨 2026/08", "product": "TX"},
    }
    assert book.update_futures(*args, start=date(2026, 7, 13), months=2) is False
