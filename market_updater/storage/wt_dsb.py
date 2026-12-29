"""
WT 的 dsb 二進位 tick 檔。整個 market_updater 只有這裡 import wtpy，不用 WT 的格式時只換這個 class。
"""

from datetime import date, time
from pathlib import Path

from storage.records import Tick
from wtpy.wrapper.WtDtHelper import WtDataHelper
from wtpy.WtCoreDefs import WTSTickStruct


class WtDsb:
    def __init__(self) -> None:
        self._helper = WtDataHelper()

    def write_ticks(
        self,
        path: Path,
        exchange: str,
        exchange_code: str,
        trading_date: date,
        ticks: list,
    ) -> None:
        """
        `ticks`（list[Tick]，照時間排）寫成一個 dsb 檔；`exchange_code` 是交易所自己的寫法（例如 TX202611）。
        WT 每一筆還要當天累計的開、高、低、總成交量，這裡從第一筆開始累算。寫失敗丟 OSError。
        """
        arr = (WTSTickStruct * len(ticks))()
        day_open = day_high = day_low = None
        total_volume = 0.0
        for item, t in zip(arr, ticks):
            if day_open is None:
                day_open = day_high = day_low = t.price
            day_high = max(day_high, t.price)
            day_low = min(day_low, t.price)
            total_volume += t.volume

            item.exchg = exchange.encode()
            item.code = exchange_code.encode()
            item.price = t.price
            item.volume = t.volume
            item.open = day_open
            item.high = day_high
            item.low = day_low
            item.total_volume = total_volume
            item.action_date = int(t.date.strftime("%Y%m%d"))
            item.trading_date = int(trading_date.strftime("%Y%m%d"))
            # HHMMSSmmm
            item.action_time = (
                t.time.hour * 10000 + t.time.minute * 100 + t.time.second
            ) * 1000 + t.time.microsecond // 1000

        path.parent.mkdir(parents=True, exist_ok=True)
        if not self._helper.store_ticks(str(path), arr, len(ticks)):
            raise OSError(f"cannot write {path}")

    def read_ticks(self, path: Path) -> list:
        """dsb 檔 -> list[Tick]；空的或讀不到回 []。"""
        data = self._helper.read_dsb_ticks(str(path))
        if data is None or len(data) == 0:
            return []
        df = data.to_df()
        dates = {}  # 同一個 action_date 只轉一次
        ticks = []
        for row in df.itertuples():
            d = dates.get(row.action_date)
            if d is None:
                d = dates[row.action_date] = date.fromisoformat(
                    str(int(row.action_date))
                )
            hhmmssmmm = int(row.action_time)
            hhmmss, ms = divmod(hhmmssmmm, 1000)
            hh, rest = divmod(hhmmss, 10000)
            mm, ss = divmod(rest, 100)
            ticks.append(
                Tick(
                    d, time(hh, mm, ss, ms * 1000), float(row.price), float(row.volume)
                )
            )
        return ticks
