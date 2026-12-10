"""
tick 封存：WonderTrader 的 dsb 檔，一個交易日一個檔 —— 找檔、讀取、快取、依時間查。

跟 bar（`history.py`）分開，因為兩者是不同的來源：bar 是我們自己產生的 CSV、零依賴、
一次載入；tick 是 dsb、要 `wtpy`、太大不能全留（全部約 0.9 GB），而且有缺天。
只讀不彙總 —— tick 合成 bar 在 `aggregator.py`。
"""

import bisect
from datetime import date, datetime
from pathlib import Path

from core.instrument import Instrument
from model.market import Tick

PROJECT_ROOT = Path(__file__).resolve().parents[3]
TICKS_DIR = PROJECT_ROOT / "storage" / "bin" / "ticks"


class TickArchive:
    def __init__(self, instrument: Instrument) -> None:
        self._instrument = instrument
        # 只快取最近用過的那一個交易日。引擎按時間順序跑，命中率接近 100%；一天約 18MB。
        # 一併存排序好的時間，`between` 才能二分定位而不是逐筆掃。
        self._cache: tuple[date, list[Tick], list[datetime]] | None = None

    def path(self, trading_date: date) -> Path | None:
        """
        某個**交易日**的 dsb 檔，沒有就回 None。檔名是**實際的月份合約**：連續合約取
        當天的主力（換月排程），特定月份就只取那個月份 —— 不用萬用字元碰運氣。
        """
        contract = self._instrument.contract_on(trading_date)
        if contract is None:
            return None
        # 一個合約一個資料夾：TAIFEX.TX.202611/TAIFEX.TX.202611_tick_20261022.dsb
        code = f"{self._instrument.key}.{contract}"
        path = TICKS_DIR / code / f"{code}_tick_{trading_date:%Y%m%d}.dsb"
        return path if path.exists() else None

    def has_any(self) -> bool:
        """這個商品有沒有任何一天的封存。"""
        return bool(self.trading_dates())

    def trading_dates(self) -> list[date]:
        """有封存的交易日，依序排列 —— 只算 `path` 找得到的那幾天（連續合約要是當天的主力）。"""
        prefix = f"{self._instrument.key}."
        found = set()
        for p in TICKS_DIR.glob(f"{prefix}*/*_tick_*.dsb"):
            td = datetime.strptime(p.stem.rsplit("_", 1)[1], "%Y%m%d").date()
            if self.path(td) == p:
                found.add(td)
        return sorted(found)

    def day(self, trading_date: date) -> list[Tick] | None:
        """
        某個交易日的全部成交，依時間排序，價格是 **RAW**；沒有封存回 `None`。
        `None` 與空 list 是兩件事：前者是「沒有這天的封存」，後者是封存裡沒有成交。
        """
        if self._cache and self._cache[0] == trading_date:
            return self._cache[1]
        path = self.path(trading_date)
        if path is None:
            return None
        ticks = _read(path, trading_date)
        self._check_calendar(ticks, trading_date)
        self._cache = (trading_date, ticks, [t.dt for t in ticks])
        return ticks

    def _check_calendar(self, ticks: list[Tick], trading_date: date) -> None:
        """
        檔名的交易日是交易所給的，跟日曆算的要一致。頭尾各驗一筆：夜盤與日盤各一筆，
        某一盤缺資料時另一筆還驗得到。
        """
        for t in ticks[:1] + ticks[-1:]:
            computed = self._instrument.trading_date(t.dt)
            if computed != trading_date:
                raise ValueError(
                    f"{t.dt} 的 tick 在 {trading_date} 的檔裡，日曆卻算成 {computed}"
                    " —— calendar.json 可能少了或多了休市日"
                )

    def between(
        self, trading_date: date, start: datetime, end: datetime, *, include_end: bool
    ) -> list[Tick] | None:
        """某個交易日裡 `[start, end)` 的成交；`include_end` 時右端是閉的。沒有封存回 `None`。"""
        ticks = self.day(trading_date)
        if ticks is None:
            return None
        # tick 已依時間排序，只要找兩個端點 —— 中間必然全部落在區間內。
        _, _, dts = self._cache
        stop = (bisect.bisect_right if include_end else bisect.bisect_left)(dts, end)
        return ticks[bisect.bisect_left(dts, start) : stop]


def _read(path: Path, trading_date: date) -> list[Tick]:
    # 讀 dsb 需要 `wtpy`，所以在這裡才 import —— 沒有它的環境照樣能跑 bar
    from wtpy.wrapper.WtDtHelper import WtDataHelper  # noqa: PLC0415

    data = WtDataHelper().read_dsb_ticks(str(path))
    if data is None or len(data) == 0:
        return []
    df = data.to_df()
    return [
        # `time` 是完整的 YYYYMMDDHHMMSSmmm；`action_date` 只有日期、
        # `action_time` 只有 HHMMSSmmm，兩者都不夠。
        Tick(
            trading_date=trading_date,
            dt=_parse_tick_dt(int(t)),
            price=float(p),
            volume=float(v),
        )
        for t, p, v in zip(df["time"], df["price"], df["volume"])
    ]


def _parse_tick_dt(action_time: int) -> datetime:
    """
    dsb 的 `time` 欄位是 `YYYYMMDDHHMMSSmmm`。毫秒位實測恆為 000
    （資料來源只到秒），而且 72.6% 的相鄰 tick 同一秒 —— 同秒內的先後看檔案順序。
    """
    text = str(action_time)
    return datetime.strptime(text[:14], "%Y%m%d%H%M%S")
