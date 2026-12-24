"""
歷史 tick：WonderTrader 的 dsb 檔，`<合約>/<合約>_tick_<交易日>.dsb`。整個 engine 只有這裡 import wtpy；
之後換格式只換這個檔。
"""

from datetime import date, datetime
from pathlib import Path

from common.sessions import DatedSection
from engine.messages.market import Trade


class HistoryTicks:
    def __init__(self, tick_dir: Path) -> None:
        self._tick_dir = tick_dir

    def trades(
        self, symbol: str, day: date, sections: list[DatedSection]
    ) -> list[Trade]:
        """這個合約這一天的成交，照檔案順序（同一秒的先後就是檔案順序）；沒有檔就是沒有成交。"""
        path = self._tick_dir / symbol / f"{symbol}_tick_{day:%Y%m%d}.dsb"
        if not path.exists():
            return []
        # 用到才 import：只跑 1 分 K 的環境不用裝 wtpy
        from wtpy.wrapper.WtDtHelper import WtDataHelper  # noqa: PLC0415

        data = WtDataHelper().read_dsb_ticks(str(path))
        if data is None or len(data) == 0:
            return []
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
