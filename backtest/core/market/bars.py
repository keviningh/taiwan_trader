"""
bar 檔：`storage/csv/` 裡我們自己產生的 CSV —— 找檔、驗欄位、讀取、檢查週期與日曆。

跟 tick（`ticks.py`）分開，因為兩者是不同的來源：bar 是純文字、零依賴、一次載入；
tick 是 dsb、要 `wtpy`、一次一天。只讀不彙總 —— 彙總在 `aggregator.py`。
"""

from collections import Counter
from datetime import datetime, timedelta
from functools import cached_property
from pathlib import Path

from core.instrument import Instrument
from model.market import Bar, Period

PROJECT_ROOT = Path(__file__).resolve().parents[3]
CSV_DIR = PROJECT_ROOT / "storage" / "csv"

# csv 的欄位。日線的 time 跟分鐘線一樣是開盤那一分鐘（股票 09:00、台指期前一個營業日 15:00）。
BAR_COLUMNS = "date,time,open,high,low,close,volume,turnover,open_interest"


class BarArchive:
    """
    建構時只讀 csv 的第一行驗欄位；bar 很大（數萬列），第一次存取才載入。

    `period` **刻意不設白名單** —— 打錯就是 FileNotFoundError 並指出預期路徑，白名單
    擋不到額外的東西，反而會擋住之後的彙總（同 `future_bar_updater` 的理由）。
    """

    def __init__(self, instrument: Instrument, period: Period) -> None:
        self._instrument = instrument
        self.period = period
        self._check()

    @property
    def path(self) -> Path:
        inst = self._instrument
        return CSV_DIR / f"{inst.key}.{inst.contract}_{self.period.label}.csv"

    def _check(self) -> None:
        """檔案在不在、格式對不對 —— 只讀一行，逐列解析維持 lazy。"""
        if not self.path.exists():
            raise FileNotFoundError(
                f"{self._instrument.code} 找不到 bar 檔：{self.path}"
            )
        with self.path.open(encoding="utf-8") as f:
            header = f.readline().strip()
        if header != BAR_COLUMNS:
            raise NotImplementedError(
                f"{self.path.name} 的欄位是 `{header}`，只認得 `{BAR_COLUMNS}`"
            )

    @cached_property
    def bars(self) -> list[Bar]:
        """這個商品在 `contract` / `period` 之下的 bar 序列。第一次存取才載入。"""
        lines = self.path.read_text(encoding="utf-8").splitlines()
        bars = []
        # 相鄰 bar 幾乎都落在同一個交易日，所以只在「日期、有沒有過 day_boundary」變了才重算 ——
        # trading_date 要往後滾過週末與假日，逐根算是多餘的。
        day_boundary = self._instrument.session.day_boundary
        last_key = last_td = None
        for line in lines[1:]:
            if not line:
                continue
            d, t, o, h, low, c, vol, _turnover, _oi = line.split(",")
            dt = _parse_bar_dt(d, t)
            # 分界 00:00 時第二項恆為 True，只看日期
            key = (dt.date(), dt.time() >= day_boundary)
            if key != last_key:
                last_key, last_td = key, self._instrument.trading_date(dt)
            if self.period.minutes is None:
                end_dt = self._instrument.day_end(
                    last_td
                )  # 交易日最後一節的收盤（結算日 13:30）
            else:
                end_dt = dt + timedelta(minutes=self.period.minutes)
            bars.append(
                Bar(
                    trading_date=last_td,
                    dt=dt,
                    end_dt=end_dt,
                    open=float(o),
                    high=float(h),
                    low=float(low),
                    close=float(c),
                    volume=float(vol),
                )
            )
        if not bars:
            raise ValueError(f"{self.path} 沒有資料")
        self._check_period_matches(bars)
        return bars

    def _check_period_matches(self, bars: list[Bar]) -> None:
        """
        檔名說這是什麼週期，資料本身也要說得通 —— 把一個安靜的假設變成有檢查的。
        """
        if len(bars) < 2:
            return
        if self.period.minutes is None:
            # 日線的不變式不是「間隔幾分鐘」，而是「一個交易日剛好一根、而且遞增」。
            tds = [b.trading_date for b in bars]
            if len(set(tds)) != len(tds) or tds != sorted(tds):
                raise ValueError(f"{self.path.name} 標成日線，但交易日有重複或沒有遞增")
            return

        # 分鐘級：取相鄰間隔的**眾數**。換盤與資料缺口會造成大間隔，
        # 所以不能用最小值（會被缺口外的假象拉低）或平均（會被大間隔拉高）。
        gaps = Counter(
            (b.dt - a.dt).total_seconds() / 60 for a, b in zip(bars, bars[1:])
        )
        common, n = gaps.most_common(1)[0]
        if common != self.period.minutes:
            raise ValueError(
                f"{self.path.name} 標成 {self.period.label}，"
                f"但相鄰間隔的眾數是 {common:.0f} 分鐘（{n / (len(bars) - 1):.1%}）"
            )


def _parse_bar_dt(d: str, time_: str) -> datetime:
    if ":" not in time_:
        return datetime.strptime(d, "%Y%m%d")
    return datetime.strptime(f"{d} {time_}", "%Y%m%d %H:%M:%S")
