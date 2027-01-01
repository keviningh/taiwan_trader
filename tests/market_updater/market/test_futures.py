"""期貨逐筆：缺哪幾天、存哪幾個合約、還沒有日盤的先不存。"""

from datetime import date, time, timedelta
from pathlib import Path

import pytest
from market import futures
from market.futures import FuturesMarket
from storage.store import Storage
from storage.wt_dsb import WtDsb

from tests.samples import CALENDAR, CATALOG

JUL, AUG, SEP = (date(2026, m, 1) for m in (7, 8, 9))
TODAY = date(2026, 7, 14)
WINDOW = [date(2026, 7, 9), date(2026, 7, 13), TODAY]  # 10 號停市、11 和 12 是週末


def full_day(day: date) -> list[dict]:
    """前一晚一筆、日盤收盤一筆。"""
    return [
        {"date": day - timedelta(days=1), "time": time(22), "price": 1.0, "volume": 1},
        {"date": day, "time": time(13, 45), "price": 2.0, "volume": 3.0},
    ]


class FakeServer:
    """`days` 是期交所現在有的：交易日 -> {月份: 成交}。"""

    def __init__(self, days: dict[date, dict[date, list[dict]]]) -> None:
        self.days = days
        self.asked: list[date] = []

    def fetch_futures_ticks(self, day: date, product: str) -> dict:
        self.asked.append(day)
        return self.days.get(day, {})


@pytest.fixture(autouse=True)
def three_day_window(monkeypatch, set_today):
    set_today(futures, TODAY)
    monkeypatch.setattr(futures, "_RETENTION_TRADING_DAYS", 3)


def update(server: FakeServer, root: Path, months: int) -> bool:
    storage = Storage(root, WtDsb())
    market = FuturesMarket(server, storage, CATALOG, CALENDAR, ["TX"])
    return market.update_ticks(months)


def on_disk(root: Path) -> set[tuple[str, date]]:
    files = Storage(root, WtDsb()).scan_ticks("TAIFEX.TX")
    return {(f.symbol.rsplit(".", 1)[1], f.day) for f in files}


def test_front_month_and_the_ones_after_it_are_stored(tmp_path):
    days = {d: {JUL: full_day(d), AUG: full_day(d), SEP: full_day(d)} for d in WINDOW}
    server = FakeServer(days)
    assert update(server, tmp_path, months=2) is True
    assert server.asked == WINDOW
    assert on_disk(tmp_path) == {(m, d) for m in ("202607", "202608") for d in WINDOW}
    ticks = Storage(tmp_path, WtDsb()).read_ticks("TAIFEX.TX.202607", TODAY)
    assert [(t.date, t.time, t.price, t.volume) for t in ticks] == [
        (date(2026, 7, 13), time(22), 1, 1),
        (TODAY, time(13, 45), 2, 3),
    ]


def test_stored_days_are_not_fetched_again(tmp_path):
    days = {d: {JUL: full_day(d)} for d in WINDOW[:2]}
    update(FakeServer(days), tmp_path, months=1)
    server = FakeServer({TODAY: {JUL: full_day(TODAY)}})
    assert update(server, tmp_path, months=1) is True
    assert server.asked == [TODAY]
    assert update(server, tmp_path, months=1) is False


@pytest.mark.parametrize(
    "front",
    [
        [],
        full_day(TODAY)[:1],  # 只有前一晚
        [{"date": TODAY, "time": time(4, 59), "price": 1.0, "volume": 1}],
    ],
)
def test_day_without_the_day_session_waits(tmp_path, front):
    """遠月有日盤也不行，看的是近月。"""
    server = FakeServer({TODAY: {JUL: front, AUG: full_day(TODAY)}})
    assert update(server, tmp_path, months=2) is False
    assert on_disk(tmp_path) == set()


def test_far_month_without_trades_is_skipped(tmp_path):
    server = FakeServer({TODAY: {JUL: full_day(TODAY)}})
    assert update(server, tmp_path, months=2) is True
    assert on_disk(tmp_path) == {("202607", TODAY)}


def test_front_month_changes_after_expiry(tmp_path, set_today):
    """202607 的到期日是 07-15，那天還是近月。"""
    set_today(futures, date(2026, 7, 16))
    days = [TODAY, date(2026, 7, 15), date(2026, 7, 16)]
    server = FakeServer({d: {JUL: full_day(d), AUG: full_day(d)} for d in days})
    update(server, tmp_path, months=1)
    assert on_disk(tmp_path) == {
        ("202607", days[0]),
        ("202607", days[1]),
        ("202608", days[2]),
    }
