"""歷史資料怎麼讀：某個合約某個交易日的成交。什麼時候放出去由 `ReplaySource` 決定。"""

import csv
from abc import ABC, abstractmethod
from datetime import date, datetime, timedelta
from pathlib import Path

from common.sessions import DatedSection
from engine.messages.market import Bar, Trade

_BEFORE_END = timedelta(seconds=1)


class TradeReader(ABC):
    @abstractmethod
    def trades(
        self, symbol: str, day: date, sections: list[DatedSection]
    ) -> list[Trade]:
        """照時間排；沒有成交就是空的，檔案不存在要報錯。`sections` 是那天的每一節，用不到的忽略。"""

    @abstractmethod
    def days(self, symbol: str) -> list[date]:
        """有資料的交易日，從舊到新；沒有檔就是空的。"""


class TickReader(TradeReader):
    """真的 tick：WonderTrader 的 dsb 檔。整個 engine 只有這裡 import wtpy。"""

    def __init__(self, tick_dir: Path) -> None:
        self._tick_dir = tick_dir

    def trades(
        self, symbol: str, day: date, sections: list[DatedSection]
    ) -> list[Trade]:
        """這個合約這一天的成交，照檔案順序（同一秒的先後就是檔案順序）。沒有檔、讀不出來都報錯。"""
        path = self._tick_dir / symbol / f"{symbol}_tick_{day:%Y%m%d}.dsb"
        if not path.exists():
            raise FileNotFoundError(
                f"{path.name} does not exist, run market_updater first"
            )
        # 用到才 import：只跑 K 棒不用裝 wtpy
        from wtpy.wrapper.WtDtHelper import WtDataHelper  # noqa: PLC0415

        data = WtDataHelper().read_dsb_ticks(str(path))
        # 檔案壞掉時 wtpy 不報錯，只回 None；market_updater 不會寫空檔
        if data is None or len(data) == 0:
            raise ValueError(f"no trades in {path}: broken or empty file")
        df = data.to_df()
        # `time` 是完整的 YYYYMMDDHHMMSSmmm；資料只到秒，毫秒恆為 000
        return [
            Trade(
                datetime.strptime(str(int(t))[:14], "%Y%m%d%H%M%S"),
                symbol,
                day,
                float(p),
                float(v),
            )
            for t, p, v in zip(df["time"], df["price"], df["volume"])
        ]

    def days(self, symbol: str) -> list[date]:
        files = (self._tick_dir / symbol).glob(f"{symbol}_tick_*.dsb")
        return sorted(datetime.strptime(f.stem[-8:], "%Y%m%d").date() for f in files)


class BarReader(TradeReader):
    """
    歷史 K 棒（CSV），拆成近似的 tick，都放在收完前 1 秒：要在收 K 的計時器之前到。

    收比開高走 開→低→高→收，否則 開→高→低→收，相鄰同價合併；量平均分。合回來的開高低收量跟原本一樣。
    """

    def __init__(self, csv_dir: Path, period: str) -> None:
        """`period` 是 "m1" 或 "d"。"""
        if period not in ("m1", "d"):
            raise ValueError(f"period must be m1 or d: {period!r}")
        self._csv_dir = csv_dir
        self.period = period
        self._rows: dict[str, dict[date, list[dict]]] = {}  # 代號 -> 交易日 -> CSV 的列

    def trades(
        self, symbol: str, day: date, sections: list[DatedSection]
    ) -> list[Trade]:
        """這一天的 K 棒拆成的 tick；沒有那天的 K 棒就是沒有成交。"""
        bars = self.bars(symbol, day, sections)
        return [trade for bar in bars for trade in self._split(symbol, bar)]

    def bars(self, symbol: str, day: date, sections: list[DatedSection]) -> list[Bar]:
        """檔案裡這一天的 K，從舊到新。沒有成交的分鐘檔案裡沒有，這裡也不補。"""
        bars = []
        for row in self._rows_of(symbol).get(day, []):
            if self.period == "m1":
                dt = datetime.strptime(
                    f"{row['date']} {row['time']}", "%Y%m%d %H:%M:%S"
                )
            else:
                dt = sections[-1].closes_at
            values = (float(row[k]) for k in ("open", "high", "low", "close", "volume"))
            bars.append(Bar(dt, day, *values))
        return bars

    def days(self, symbol: str) -> list[date]:
        return sorted(self._rows_of(symbol)) if self._path(symbol).exists() else []

    def _path(self, symbol: str) -> Path:
        return self._csv_dir / f"{symbol}_{self.period}.csv"

    def _rows_of(self, symbol: str) -> dict[date, list[dict]]:
        """一個代號的 CSV 照交易日分好；一個代號讀一次。"""
        if symbol not in self._rows:
            path = self._path(symbol)
            if not path.exists():
                raise FileNotFoundError(
                    f"{path.name} does not exist, run market_updater first"
                )
            by_day: dict[date, list[dict]] = {}
            with path.open(encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    td = row["trading_date"]
                    by_day.setdefault(
                        datetime.strptime(td, "%Y%m%d").date(), []
                    ).append(row)
            self._rows[symbol] = by_day
        return self._rows[symbol]

    @staticmethod
    def _split(symbol: str, bar: Bar) -> list[Trade]:
        """一根 K 裡面怎麼走是假設的，檔案裡沒有真的順序。"""
        o, h, low, c = bar.open, bar.high, bar.low, bar.close
        path = [o, low, h, c] if c > o else [o, h, low, c]
        prices = [path[0]]
        for p in path[1:]:
            if p != prices[-1]:
                prices.append(p)
        n = len(prices)
        if bar.volume < n:
            raise ValueError(
                f"{symbol} {bar.dt}: volume {bar.volume} is less than its {n} trades"
            )
        each, extra = divmod(bar.volume, n)
        at = bar.dt - _BEFORE_END
        return [
            Trade(at, symbol, bar.trading_date, p, each + 1 if i < extra else each)
            for i, p in enumerate(prices)
        ]
