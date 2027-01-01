"""從檔案讀成交：K 棒怎麼拆、逐筆檔讀不到怎麼辦。"""

import random
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from engine.messages.market import Trade
from engine.source.replay.trade_reader import BarReader, TickReader
from tests.engine.samples import TX

DAY = date(2026, 7, 7)
SECTIONS = TX.sections_on(DAY)
HEADER = "date,time,open,high,low,close,volume,turnover,open_interest,trading_date"


def write_bars(folder: Path, period: str, rows: list[tuple]) -> None:
    """一列是（收完的時刻, 開, 高, 低, 收, 量）。"""
    lines = [HEADER]
    for dt, *values in rows:
        cells = ",".join(str(v) for v in values)
        lines.append(f"{dt:%Y%m%d,%H:%M:%S},{cells},0.0,0.0,{DAY:%Y%m%d}")
    path = folder / f"{TX.symbol}_{period}.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---- K 棒 ----


@pytest.mark.parametrize(
    "ohlc, prices",
    [
        ((100, 110, 90, 105), [100, 90, 110, 105]),  # 收比開高：先低後高
        ((105, 110, 90, 100), [105, 110, 90, 100]),  # 收比開低：先高後低
        ((100, 110, 90, 100), [100, 110, 90, 100]),
        ((100, 110, 100, 110), [100, 110]),  # 相鄰同價合成一筆
        ((100, 100, 100, 100), [100]),
    ],
)
def test_path_inside_a_bar(tmp_path, ohlc, prices):
    label = datetime(2026, 7, 7, 9, 1)
    write_bars(tmp_path, "m1", [(label, *ohlc, 10)])
    trades = BarReader(tmp_path, "m1").trades(TX.symbol, DAY, SECTIONS)
    assert [t.price for t in trades] == prices
    assert sum(t.volume for t in trades) == 10
    assert {t.dt for t in trades} == {label - timedelta(seconds=1)}


def test_split_bars_merge_back_to_the_same_bars(tmp_path):
    rng = random.Random(0)
    rows = []
    for i in range(300):
        low, high = sorted(rng.choices(range(100, 120), k=2))
        o, c = rng.randint(low, high), rng.randint(low, high)
        label = datetime(2026, 7, 7, 8, 46) + timedelta(minutes=i)
        rows.append((label, o, high, low, c, rng.randint(4, 50)))
    write_bars(tmp_path, "m1", rows)

    by_bar: dict[datetime, list[Trade]] = {}
    for t in BarReader(tmp_path, "m1").trades(TX.symbol, DAY, SECTIONS):
        by_bar.setdefault(t.dt + timedelta(seconds=1), []).append(t)
    merged = [
        (
            label,
            ts[0].price,
            max(t.price for t in ts),
            min(t.price for t in ts),
            ts[-1].price,
            sum(t.volume for t in ts),
        )
        for label, ts in by_bar.items()
    ]
    assert merged == rows


def test_daily_bar_is_placed_before_the_last_close(tmp_path):
    write_bars(tmp_path, "d", [(datetime(2026, 7, 7, 13, 45), 1, 1, 1, 1, 5)])
    [trade] = BarReader(tmp_path, "d").trades(TX.symbol, DAY, SECTIONS)
    assert trade.dt == datetime(2026, 7, 7, 13, 44, 59)


def test_bar_file_days(tmp_path):
    reader = BarReader(tmp_path, "m1")
    assert reader.days(TX.symbol) == []
    with pytest.raises(FileNotFoundError, match="run market_updater first"):
        reader.trades(TX.symbol, DAY, SECTIONS)
    write_bars(tmp_path, "m1", [(datetime(2026, 7, 7, 9, 1), 1, 1, 1, 1, 5)])
    reader = BarReader(tmp_path, "m1")
    assert reader.days(TX.symbol) == [DAY]
    assert reader.trades(TX.symbol, date(2026, 7, 8), SECTIONS) == []


def test_bar_with_less_volume_than_trades_raises(tmp_path):
    write_bars(tmp_path, "m1", [(datetime(2026, 7, 7, 9, 1), 100, 110, 90, 105, 3)])
    with pytest.raises(ValueError, match="less than its 4 trades"):
        BarReader(tmp_path, "m1").trades(TX.symbol, DAY, SECTIONS)


def test_only_minute_and_daily_files_are_read(tmp_path):
    with pytest.raises(ValueError, match="m1 or d"):
        BarReader(tmp_path, "m5")


# ---- 逐筆 ----


def test_ticks_written_by_the_updater_are_read_back(tmp_path):
    """夜盤的日期是前一天；同一秒照寫進去的先後。"""
    pytest.importorskip("wtpy")
    from storage.records import Tick  # noqa: PLC0415
    from storage.store import Storage  # noqa: PLC0415
    from storage.wt_dsb import WtDsb  # noqa: PLC0415

    moments = [
        (datetime(2026, 7, 6, 15), 20_000.0, 3.0),
        (datetime(2026, 7, 7, 0, 0, 5), 20_010.0, 1.0),
        (datetime(2026, 7, 7, 13, 45), 20_020.0, 2.0),
        (datetime(2026, 7, 7, 13, 45), 20_015.0, 4.0),
    ]
    ticks = [Tick(dt.date(), dt.time(), price, qty) for dt, price, qty in moments]
    Storage(tmp_path, WtDsb()).write_ticks(TX.symbol, "TX202608", DAY, ticks)

    reader = TickReader(tmp_path / "bin" / "ticks")
    assert reader.days(TX.symbol) == [DAY]
    assert reader.trades(TX.symbol, DAY, SECTIONS) == [
        Trade(dt, TX.symbol, DAY, price, qty) for dt, price, qty in moments
    ]


def test_missing_or_broken_tick_file_raises(tmp_path):
    reader = TickReader(tmp_path)
    assert reader.days(TX.symbol) == []
    with pytest.raises(FileNotFoundError, match="run market_updater first"):
        reader.trades(TX.symbol, DAY, SECTIONS)

    pytest.importorskip("wtpy")
    path = tmp_path / TX.symbol / f"{TX.symbol}_tick_20260707.dsb"
    path.parent.mkdir()
    path.write_bytes(b"broken")
    with pytest.raises(ValueError, match="broken or empty"):
        reader.trades(TX.symbol, DAY, SECTIONS)
