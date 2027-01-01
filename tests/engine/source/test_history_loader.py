"""開始之前的 K 從哪個檔來、拿到幾根。"""

from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from engine.data_series.inputs import TimeBars, VolumeBars
from engine.source.history_loader import HistoryLoader
from tests.engine.samples import TX

HEADER = "date,time,open,high,low,close,volume,turnover,open_interest,trading_date"
MON, TUE, WED = date(2026, 7, 6), date(2026, 7, 7), date(2026, 7, 8)


def write(storage: Path, period: str, days: list[date], price: float) -> None:
    """每個交易日日盤最後 10 分鐘各一根，價格都一樣；日 K 就一根。"""
    lines = [HEADER]
    for day in days:
        close = datetime(day.year, day.month, day.day, 13, 45)
        minutes = range(9, -1, -1) if period == "m1" else [0]
        for m in minutes:
            dt = close - timedelta(minutes=m)
            lines.append(
                f"{dt:%Y%m%d,%H:%M:%S},{price},{price},{price},{price},5,0,0,{day:%Y%m%d}"
            )
    folder = storage / "csv"
    folder.mkdir(exist_ok=True)
    path = folder / f"{TX.symbol}_{period}.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_the_latest_bars_before_the_start(tmp_path):
    """週二只合得出兩根有成交的，再往前播週一，13:35 就是補的平盤。"""
    write(tmp_path, "m1", [MON, TUE, WED], price=100)
    bars = HistoryLoader(tmp_path).fetch(
        TX, {"m5": TimeBars("m5", count=3)}, before=WED
    )["m5"]
    assert [b.dt for b in bars] == [
        datetime(2026, 7, 7, 13, 35),
        datetime(2026, 7, 7, 13, 40),
        datetime(2026, 7, 7, 13, 45),
    ]


def test_goes_further_back_until_there_are_enough(tmp_path):
    write(tmp_path, "m1", [MON, TUE], price=100)
    loader = HistoryLoader(tmp_path)
    days = {"day": TimeBars("day", count=2)}
    assert [b.trading_date for b in loader.fetch(TX, days, before=WED)["day"]] == [
        MON,
        TUE,
    ]


def test_not_enough_data_gives_what_there_is(tmp_path):
    write(tmp_path, "m1", [TUE], price=100)
    loader = HistoryLoader(tmp_path)
    days = {"day": TimeBars("day", count=20)}
    assert len(loader.fetch(TX, days, before=WED)["day"]) == 1
    assert loader.fetch(TX, days, before=TUE)["day"] == []  # 開始日之前沒有資料


@pytest.mark.parametrize(
    "daily_days, price",
    [([MON, TUE], 200), ([MON], 100)],
    ids=["daily file first", "daily file is behind"],
)
def test_which_file_daily_bars_come_from(tmp_path, daily_days, price):
    """先用日 K 檔；沒有前一個交易日的話，改用 1 分 K 合。"""
    write(tmp_path, "d", daily_days, price=200)
    write(tmp_path, "m1", [MON, TUE], price=100)
    days = {"day": TimeBars("day", count=1)}
    [bar] = HistoryLoader(tmp_path).fetch(TX, days, before=WED)["day"]
    assert (bar.trading_date, bar.close) == (TUE, price)


def test_bars_that_no_file_can_build_are_empty(tmp_path):
    write(tmp_path, "d", [MON, TUE], price=100)
    required = {"m5": TimeBars("m5", count=3), "v10": VolumeBars(size=10, count=3)}
    fetched = HistoryLoader(tmp_path).fetch(TX, required, before=WED)
    assert fetched == {"m5": [], "v10": []}


def test_folder_without_any_data_raises(tmp_path):
    with pytest.raises(FileNotFoundError, match="neither csv/ nor bin/ticks/"):
        HistoryLoader(tmp_path)
