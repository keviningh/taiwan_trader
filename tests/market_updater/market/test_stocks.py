"""股票日線：從哪天抓起、新的加上去、改過的蓋掉。"""

from datetime import date, time
from pathlib import Path

from market.stocks import StockMarket
from reference.instruments import Instruments
from storage.store import Storage
from storage.wt_dsb import WtDsb

from common.calendar import TradingCalendar
from tests.samples import CALENDAR_ENTRY

TSMC, SYMBOL = "TWSE.2330", "TWSE.STK.2330"
JUN_30, JUL_1, JUL_2 = date(2026, 6, 30), date(2026, 7, 1), date(2026, 7, 2)


def row(day: date, volume: float) -> dict:
    return {
        "date": day,
        "time": time(13, 30),
        **dict.fromkeys(("open", "high", "low", "close"), 500.0),
        "volume": volume,
        "turnover": 0.0,
        "open_interest": 0.0,
        "trading_date": day,
    }


class FakeServer:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.asked: list[tuple[date, date]] = []

    def fetch_stock_bars(self, inst_id: str, start: date, end: date) -> list[dict]:
        self.asked.append((start, end))
        return self.rows


def update(
    root: Path, rows: list[dict], through: date | None, known: dict
) -> tuple[bool, list, FakeServer]:
    """跑一次，回傳（有沒有寫入, 檔案裡的（日期, 成交量）, 伺服器）。"""
    server = FakeServer(rows)
    storage = Storage(root, WtDsb())
    calendar = TradingCalendar("TAIWAN", CALENDAR_ENTRY, confirmed_through=through)
    instruments = Instruments(root / "instruments.json", known)
    market = StockMarket(server, storage, instruments, calendar, [TSMC])
    changed = market.update_daily_bars()
    return changed, [(b.date, b.volume) for b in storage.read_bars(SYMBOL, "d")], server


KNOWN = {TSMC: {"name": "台積電", "product": "STK", "last_listed": "20260701"}}


def test_first_run_fetches_from_the_beginning(tmp_path):
    rows = [row(JUN_30, 10), row(JUL_1, 20)]
    changed, bars, server = update(tmp_path, rows, JUL_1, KNOWN)
    assert changed is True
    assert bars == [(JUN_30, 10), (JUL_1, 20)]
    assert server.asked == [(date(2021, 1, 1), JUL_1)]


def test_later_runs_fetch_the_last_month_again(tmp_path):
    """07-01 事後改過、07-02 是新的；06-30 這次沒抓到，留著。"""
    update(tmp_path, [row(JUN_30, 10), row(JUL_1, 20)], JUL_1, KNOWN)
    rows = [row(JUL_1, 25), row(JUL_2, 30)]
    changed, bars, server = update(tmp_path, rows, JUL_2, KNOWN)
    assert changed is True
    assert bars == [(JUN_30, 10), (JUL_1, 25), (JUL_2, 30)]
    assert server.asked == [(JUL_1, JUL_2)]
    assert update(tmp_path, rows, JUL_2, KNOWN)[0] is False


def test_skipped_without_data_a_registry_entry_or_a_confirmed_day(tmp_path):
    rows = [row(JUL_1, 20)]
    for args in [([], JUL_1, KNOWN), (rows, JUL_1, {}), (rows, None, KNOWN)]:
        changed, bars, _ = update(tmp_path, *args)
        assert (changed, bars) == (False, [])
