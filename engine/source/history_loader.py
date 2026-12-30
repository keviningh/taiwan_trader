"""
開始之前的歷史資料：看 `MarketData` 要哪幾種 K、幾根，自己挑檔案、合出來。

- 挑檔案：日 K 先找日 K 檔，再來 1 分 K、tick；分鐘 K 先找 1 分 K 檔，再來 tick；量 K 只用 tick。
  檔案要有開始日的前一個交易日才用，不然中間會空一段。都沒有就不補。
- 合 K 跟盤中一樣用 `BarSeries`，不直接拿檔案裡的 K：檔案沒有平盤。
- 資料不夠就有幾根給幾根，開始後由 `MarketData` 自己累積。
"""

from datetime import date
from math import ceil
from pathlib import Path

from engine.data_series.bars.bar_series import BarSeries
from engine.data_series.inputs import Bars, VolumeBars
from engine.messages.market import Bar, Status, Trade
from engine.reference.instrument import Instrument
from engine.runtime.clock import SimulatedClock
from engine.source.replay.replay_source import ReplaySource
from engine.source.replay.trade_reader import BarReader, TickReader, TradeReader


class HistoryLoader:
    def __init__(self, storage: Path) -> None:
        """`storage` 是放資料的資料夾，裡面的 `csv/`、`bin/ticks/` 由 market_updater 建。"""
        csv_dir, tick_dir = storage / "csv", storage / "bin" / "ticks"
        if not csv_dir.is_dir() and not tick_dir.is_dir():
            raise FileNotFoundError(f"neither csv/ nor bin/ticks/ found in {storage}")
        self._readers: dict[str, TradeReader] = {
            "day_bars": BarReader(csv_dir, "d"),
            "m1_bars": BarReader(csv_dir, "m1"),
            "ticks": TickReader(tick_dir),
        }

    def fetch(
        self, instrument: Instrument, required: dict[str, Bars], before: date
    ) -> dict[str, list[Bar]]:
        """`before` 這個交易日之前最近的幾根，從舊到新。`required` 是 `MarketData.required` 給的。"""
        fetched = {}
        for name, kind in required.items():
            file = self._choose(instrument, kind, before)
            bars: list[Bar] = []
            if file is not None:
                reader = self._readers[file]
                days = [d for d in reader.days(instrument.symbol) if d < before]
                n = 0
                while len(bars) < kind.count and n < len(days):
                    # 先播 1 天，不夠就照差的比例加
                    n = max(n + 1, ceil(n * kind.count / max(len(bars), 1)))
                    bars = self._replay(instrument, kind, reader, days[-n:])
            print(f"history {name}: {len(bars)}/{kind.count} bars from {file}")
            fetched[name] = bars
        return fetched

    def _choose(self, instrument: Instrument, kind: Bars, before: date) -> str | None:
        """用哪一種檔；都沒有是 None。"""
        if isinstance(kind, VolumeBars):
            files = ["ticks"]
        elif kind.period == "day":
            files = ["day_bars", "m1_bars", "ticks"]
        else:
            files = ["m1_bars", "ticks"]
        for file in files:
            days = self._readers[file].days(instrument.symbol)
            if not days or days[0] >= before:  # 開始日之前沒有資料
                continue
            if instrument.calendar.previous_trading_day(before) <= days[-1]:
                return file
        return None

    @staticmethod
    def _replay(
        instrument: Instrument, kind: Bars, reader: TradeReader, days: list[date]
    ) -> list[Bar]:
        """用自己的時鐘把這幾天播一遍，合出來的 K。"""
        clock = SimulatedClock()
        series = BarSeries(clock, instrument, kind, on_bar=lambda is_new: None)

        def on_data(item: Status | Trade) -> None:
            if isinstance(item, Trade):
                series.on_trade(item)
            else:
                series.on_status(item)

        ReplaySource(clock, instrument, reader, days[0], days[-1]).start(on_data)
        clock.run()
        return list(series.bars)
