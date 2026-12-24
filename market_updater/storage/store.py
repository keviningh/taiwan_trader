"""
行情資料（storage/）的讀寫：放在哪、叫什麼名字、什麼格式都只在這裡。外面送進來、拿出去的都是 Bar / Tick
（records.py）。檔名照 WT 的命名（`symbol` 是完整代號，見 common/symbol.py，例如 TAIFEX.TX.202611、
TWSE.STK.2330、TAIFEX.TX.HOT），回測端與 WT 都靠它讀檔。tick 存成 WT 的 dsb（WtDsb），bar 存成 CSV。
"""

from datetime import date, time
from pathlib import Path

from common.symbol import Symbol
from storage.records import Bar, Tick, TickFile
from storage.wt_dsb import WtDsb

# 資料根目錄：專案根目錄的 storage/，底下是 reference/、csv/、bin/ticks/
DATA_ROOT = Path(__file__).resolve().parents[2] / "storage"

_BAR_FIELDS = (
    "date",
    "time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "turnover",
    "open_interest",
)


class Storage:
    def __init__(self, root: Path, dsb: WtDsb) -> None:
        self.root = root
        self.tick_dir = root / "bin" / "ticks"
        self.csv_dir = root / "csv"
        self._dsb = dsb

    # ---- tick：<symbol>/<symbol>_tick_<交易日>.dsb，一個 symbol 一個資料夾、一個交易日一個檔 ----

    def tick_file(self, symbol: str, day: date) -> Path:
        """一個 symbol 一個資料夾，例如 ticks/TAIFEX.TX.202611/TAIFEX.TX.202611_tick_20261022.dsb。"""
        return self.tick_dir / symbol / f"{symbol}_tick_{day:%Y%m%d}.dsb"

    def scan_ticks(self, prefix: str) -> list[TickFile]:
        """`prefix` 開頭的 tick 檔，例如 "TAIFEX.TX"（這個商品所有合約）或 "TAIFEX"（整個交易所）。"""
        found = []
        for path in self.tick_dir.glob(f"{prefix}.*/*_tick_*.dsb"):
            symbol, day = path.stem.rsplit("_tick_", 1)
            found.append(TickFile(symbol, date.fromisoformat(day), path))
        return found

    def read_ticks(self, symbol: str, day: date) -> list[Tick]:
        return self._dsb.read_ticks(self.tick_file(symbol, day))

    def write_ticks(
        self, symbol: str, exchange_code: str, day: date, ticks: list[Tick]
    ) -> None:
        """`exchange_code` 是交易所自己的寫法（例如 TX202611），WT 的檔案裡要存。"""
        self._dsb.write_ticks(
            self.tick_file(symbol, day),
            Symbol.parse(symbol).exchange,
            exchange_code,
            day,
            ticks,
        )

    # ---- bar：<symbol>_<週期>.csv ----

    def bar_file(self, symbol: str, period: str) -> Path:
        return self.csv_dir / f"{symbol}_{period}.csv"

    def read_bars(
        self, symbol: str, period: str, with_trading_date: bool = False
    ) -> list[Bar]:
        """檔案不存在回 []。`with_trading_date=True` 是多一欄交易日的檔（各月份的 1 分 K）。"""
        path = self.bar_file(symbol, period)
        if not path.exists():
            return []
        bars = []
        for line in path.read_text(encoding="utf-8").splitlines()[1:]:
            f = line.split(",")
            bars.append(
                Bar(
                    date.fromisoformat(f[0]),
                    time.fromisoformat(f[1]),
                    *(float(x) for x in f[2:9]),
                    trading_date=date.fromisoformat(f[9])
                    if with_trading_date
                    else None,
                )
            )
        return bars

    def write_bars(
        self, symbol: str, period: str, bars: list[Bar], with_trading_date: bool = False
    ) -> None:
        """整份重寫。`with_trading_date=True` 時每根都要有 trading_date。"""
        header = ",".join(_BAR_FIELDS) + (",trading_date" if with_trading_date else "")
        lines = [header]
        for b in bars:
            line = (
                f"{b.date:%Y%m%d},{b.time:%H:%M:%S},{b.open},{b.high},{b.low},{b.close},"
                f"{b.volume},{b.turnover},{b.open_interest}"
            )
            if with_trading_date:
                if b.trading_date is None:
                    raise ValueError(
                        f"{symbol}_{period}：{b.date} {b.time} 沒有 trading_date"
                    )
                line += f",{b.trading_date:%Y%m%d}"
            lines.append(line)

        path = self.bar_file(symbol, period)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
