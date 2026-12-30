"""
用 WonderTrader 跑一個合約。資料、設定、結果全部放在這次的資料夾，不會讀到別次留下的快取。

    wt/common/        設定，見 `config.py`
    wt/storage/csv/   補好平盤的 1 分 K
    wt/outputs/wt/    WonderTrader 的結果

- 沒有成交的分鐘要補平盤 K：engine 每分鐘都會問策略，WonderTrader 沒有 K 就不問。
- 一個程序只能跑一次，而且會換掉工作目錄，所以每次都要在新的程序裡叫。
"""

import csv
import os
from datetime import date, timedelta
from pathlib import Path

from wt.config import write_config
from wt.strategy import WtAlternatingExit
from wtpy import EngineType, WtBtEngine

from common.sessions import DatedSection
from engine import Bar, BarReader, Instrument

RESULTS = Path("wt", "outputs", "wt")  # 結果在這次資料夾的哪裡
BARS = Path("wt", "storage", "csv")

_MINUTE = timedelta(minutes=1)


def run_wt(
    instrument: Instrument,
    reader: BarReader,
    first_day: date,
    last_day: date,
    intraday: bool,
    folder: Path,
) -> None:
    """`folder` 是這個合約的資料夾；日期是交易日，兩端都含。"""
    root = folder / "wt"
    config = write_config(instrument, root)
    _write_bars(instrument, reader, last_day, folder / BARS)

    sections = [
        section
        for day in instrument.calendar.trading_days(first_day, last_day)
        for section in instrument.sections_on(day)
    ]
    os.chdir(root)
    engine = WtBtEngine(EngineType.ET_CTA, outDir="outputs")
    engine.init_with_config(folder=str(root), config=config)
    engine.configBacktest(
        int(f"{sections[0].opens_at:%Y%m%d%H%M}"),
        int(f"{sections[-1].closes_at:%Y%m%d%H%M}"),
    )
    engine.configBTStorage(mode="csv", path="storage/")
    engine.commitBTConfig()
    engine.set_cta_strategy(
        WtAlternatingExit(RESULTS.name, instrument.symbol, intraday, sections)
    )
    engine.run_backtest()
    engine.release_backtest()


def _write_bars(
    instrument: Instrument, reader: BarReader, last_day: date, folder: Path
) -> None:
    """從有資料的第一天寫到 `last_day`，開始前的那段給策略湊滿最近幾根。"""
    symbol = instrument.symbol
    folder.mkdir(parents=True)
    with (folder / f"{symbol}_m1.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(("date", "time", "open", "high", "low", "close", "volume"))
        last = None
        for day in instrument.calendar.trading_days(reader.days(symbol)[0], last_day):
            sections = instrument.sections_on(day)
            traded = {b.dt: b for b in reader.bars(symbol, day, sections)}
            for section in sections:
                for bar in _every_minute(section, traded, last):
                    last = bar
                    prices = (bar.open, bar.high, bar.low, bar.close)
                    label = (f"{bar.dt:%Y%m%d}", f"{bar.dt:%H:%M:%S}")
                    writer.writerow((*label, *prices, bar.volume))


def _every_minute(section: DatedSection, traded: dict, last: Bar | None) -> list[Bar]:
    """這一節每分鐘一根，沒有成交的用前一根的收盤補；最前面還沒有成交過的不補。"""
    bars = []
    dt = section.opens_at + _MINUTE
    while dt <= section.closes_at:
        bar = traded.get(dt)
        if bar is None and last is not None:
            price = last.close
            bar = Bar(dt, last.trading_date, price, price, price, price, volume=0)
        if bar is not None:
            bars.append(bar)
            last = bar
        dt += _MINUTE
    return bars
