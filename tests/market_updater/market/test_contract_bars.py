"""每個合約的 1 分 K：只補新的交易日，日曆還沒核對的先不建。"""

from datetime import date, time
from pathlib import Path

import pytest
from market.contract_bars import ContractBars
from storage.records import Tick
from storage.store import Storage
from storage.wt_dsb import WtDsb

from common.calendar import TradingCalendar
from tests.samples import CALENDAR_ENTRY, CATALOG

JUL_7, JUL_8 = date(2026, 7, 7), date(2026, 7, 8)
AUG = "TAIFEX.TX.202608"


@pytest.fixture
def storage(tmp_path: Path) -> Storage:
    """07-07、07-08 各有一筆逐筆。"""
    storage = Storage(tmp_path, WtDsb())
    for day, price in [(JUL_7, 20_000), (JUL_8, 20_100)]:
        ticks = [Tick(day, time(9, 0), price, 1)]
        storage.write_ticks(AUG, "TX202608", day, ticks)
    return storage


def confirmed(through: date | None) -> TradingCalendar:
    return TradingCalendar("TAIWAN", CALENDAR_ENTRY, confirmed_through=through)


def built(storage: Storage) -> list[tuple[date, float]]:
    """從檔案重讀。"""
    return [(b.trading_date, b.close) for b in ContractBars(storage).get(AUG)]


def test_only_confirmed_days_are_built(storage):
    assert ContractBars(storage).update(CATALOG, confirmed(JUL_7), ["TX"]) is True
    assert built(storage) == [(JUL_7, 20_000)]
    assert ContractBars(storage).update(CATALOG, confirmed(JUL_7), ["TX"]) is False
    assert ContractBars(storage).update(CATALOG, confirmed(JUL_8), ["TX"]) is True
    assert built(storage) == [(JUL_7, 20_000), (JUL_8, 20_100)]


def test_earlier_day_that_comes_later_is_put_in_place(storage):
    update = ContractBars(storage).update
    path = storage.tick_file(AUG, JUL_7)
    content = path.read_bytes()
    path.unlink()
    update(CATALOG, confirmed(JUL_8), ["TX"])
    path.write_bytes(content)
    update(CATALOG, confirmed(JUL_8), ["TX"])
    assert built(storage) == [(JUL_7, 20_000), (JUL_8, 20_100)]


def test_nothing_is_built_without_a_confirmed_day(storage):
    assert ContractBars(storage).update(CATALOG, confirmed(None), ["TX"]) is False
    assert built(storage) == []


def test_bad_tick_names_the_contract(storage):
    storage.write_ticks(AUG, "TX202608", JUL_8, [Tick(JUL_8, time(6, 0), 1, 1)])
    with pytest.raises(ValueError, match=rf"\[{AUG}\] trade at 2026-07-08 06:00"):
        ContractBars(storage).update(CATALOG, confirmed(JUL_8), ["TX"])
