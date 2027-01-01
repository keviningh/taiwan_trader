"""寫進去的，讀出來一樣；檔名找得回來。"""

from datetime import date, time

import pytest
from storage.records import Bar, Tick
from storage.store import Storage
from storage.wt_dsb import WtDsb

AUG = "TAIFEX.TX.202608"
JUL_6, JUL_7 = date(2026, 7, 6), date(2026, 7, 7)


@pytest.fixture
def storage(tmp_path) -> Storage:
    return Storage(tmp_path, WtDsb())


def test_bars(storage):
    bars = [
        Bar(JUL_7, time(0, 0), 1.0, 2.5, 0.5, 2.0, 10.0, 0.0, 0.0, JUL_7),
        Bar(JUL_7, time(13, 45), 2.0, 2.0, 2.0, 2.0, 5.0, 99.0, 7.0, JUL_7),
    ]
    storage.write_bars(AUG, "m1", bars)
    assert storage.read_bars(AUG, "m1") == bars
    assert storage.read_bars(AUG, "d") == []


def test_bar_file_with_old_columns_raises(storage):
    path = storage.bar_file(AUG, "m1")
    path.parent.mkdir()
    path.write_text("date,open\n20260707,1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="delete it and rebuild"):
        storage.read_bars(AUG, "m1")


def test_ticks(storage):
    """同一秒的先後、夜盤是前一天，都要留著。"""
    ticks = [
        Tick(JUL_6, time(15, 0), 20_000.0, 1.0),
        Tick(JUL_7, time(13, 45), 20_010.0, 2.0),
        Tick(JUL_7, time(13, 45), 20_005.0, 3.0),
    ]
    storage.write_ticks(AUG, "TX202608", JUL_7, ticks)
    assert storage.read_ticks(AUG, JUL_7) == ticks


def test_scan_finds_the_files_of_one_product(storage):
    tick = [Tick(JUL_7, time(9, 0), 1.0, 1.0)]
    for symbol, code in [(AUG, "TX202608"), ("TAIFEX.TXX.202608", "TXX202608")]:
        storage.write_ticks(symbol, code, JUL_7, tick)
    found = storage.scan_ticks("TAIFEX.TX")
    assert [(f.symbol, f.day) for f in found] == [(AUG, JUL_7)]
    assert found[0].path == storage.tick_file(AUG, JUL_7)
    assert len(storage.scan_ticks("TAIFEX")) == 2
