"""
更新交易日曆 storage/reference/calendar.json（格式與 TradingCalendar 在 common/calendar.py；這裡是唯一的寫入者）。
全部由程式寫，每次跑都更新：休市日表重抓今年和明年（公布後還會修改），實際交易日從 confirmed_through 那個月抓到這個月。
"""

import json
import logging
from datetime import date, timedelta
from pathlib import Path

from common.calendar import (
    CALENDAR_FILE,
    TradingCalendar,
    dump_entry,
    parse_entry,
    read_calendars,
)
from sources.taiwan_server import TaiwanServer

# 新市場的初始值（檔案裡的字串格式）
_EMPTY_ENTRY = {
    "weekdays": ["monday", "tuesday", "wednesday", "thursday", "friday"],
    "start": "20210101",
    "confirmed_through": "",
    "scheduled_through": "",
    "holidays": {},
    "closures": {},
}
# 實際交易日只看得出沒開市，看不出原因
_UNSCHEDULED_NAME = "臨時停市"


def _next_month(d: date) -> date:
    return (d.replace(day=1) + timedelta(days=32)).replace(day=1)


class Calendars:
    """
    calendar.json，一個市場一筆：load 讀檔，update 更新一個市場並寫回，get 取出某個市場的 TradingCalendar。
    只讀不更新（例如回測）就不用呼叫 update，也就不需要 server。
    """

    def __init__(self, path: Path, data: dict) -> None:
        self.path = path
        self._data = data  # 跟檔案一樣的格式（日期是字串）

    @classmethod
    def load(cls, reference_path: Path) -> "Calendars":
        return cls(reference_path / CALENDAR_FILE, read_calendars(reference_path))

    def get(self, market: str) -> TradingCalendar:
        if market not in self._data:
            raise KeyError(f"{CALENDAR_FILE} 沒有 {market}")
        return TradingCalendar(market, parse_entry(self._data[market]))

    def update(self, market: str, server: TaiwanServer) -> bool:
        """抓最新的休市日表與實際交易日，有變就寫回檔案；回傳有沒有變。"""
        logging.info("=============== Calendar Update ===============")
        raw = self._data.get(market)
        entry = parse_entry({**_EMPTY_ENTRY, **(raw or {})})
        today = date.today()
        self._update_holidays(server, entry, today)
        self._update_closures(server, entry, today)
        dumped = dump_entry(entry)
        if dumped == raw:
            logging.info("[Calendar] No update needed (unchanged)")
            return False

        self._data[market] = dumped
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(self._data, indent=4, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        logging.info(
            f"[Calendar] Updated ({len(entry['holidays'])} holidays, "
            f"{len(entry['closures'])} closures; confirmed through "
            f"{entry['confirmed_through']}, scheduled through {entry['scheduled_through']})"
        )
        return True

    @staticmethod
    def _update_holidays(server: TaiwanServer, entry: dict, today: date) -> None:
        """
        今年、明年每次重抓，更早而還沒有的年份補抓；一年整個覆蓋，網站改了就跟著改。
        一年失敗就停：scheduled_through 之前的年份要連續。
        """
        weekdays = set(entry["weekdays"])
        for year in range(entry["start"].year, today.year + 2):
            scheduled = entry["scheduled_through"]
            if year < today.year and scheduled and scheduled >= date(year, 12, 31):
                continue

            try:
                fetched = server.fetch_holiday_schedule(year)
            except Exception as e:
                logging.error(f"[Calendar] Holiday schedule {year} failed: {e}")
                return
            if not fetched:
                if year <= today.year:
                    logging.error(f"[Calendar] Holiday schedule {year} is empty")
                return  # 明年的還沒公布

            holidays = {d: n for d, n in entry["holidays"].items() if d.year != year}
            for d, name in fetched.items():
                if d.weekday() in weekdays:
                    holidays[d] = name
                    entry["closures"].pop(d, None)  # 事後才公布的休市，從臨時改成事先
            entry["holidays"] = holidays
            year_end = date(year, 12, 31)
            entry["scheduled_through"] = (
                max(scheduled, year_end) if scheduled else year_end
            )

    @staticmethod
    def _update_closures(server: TaiwanServer, entry: dict, today: date) -> None:
        """
        從 confirmed_through 的隔天那個月抓到這個月：平日沒開市、又不在 holidays 的就是 closures。
        過去的月份整個月都算確認；這個月確認到最後一個有資料的交易日。
        """
        weekdays = set(entry["weekdays"])
        confirmed = entry["confirmed_through"]
        start = confirmed + timedelta(days=1) if confirmed else entry["start"]
        month = start.replace(day=1)
        while month <= today:
            try:
                traded = set(server.fetch_trading_days(month))
            except Exception as e:
                logging.error(f"[Calendar] Trading days {month:%Y-%m} failed: {e}")
                return

            next_month = _next_month(month)
            if next_month <= today:
                if not traded:
                    logging.error(
                        f"[Calendar] No trading days for past month {month:%Y-%m}"
                    )
                    return
                through = next_month - timedelta(days=1)
            elif traded:
                through = max(traded)
            else:
                return  # 這個月還沒有資料

            for d in traded:
                if d.weekday() not in weekdays:
                    logging.error(f"[Calendar] {d} 是週末卻有開市，weekdays 表達不了")
                    return
                if d in entry["holidays"]:
                    logging.warning(
                        f"[Calendar] {d} 在休市日表（{entry['holidays'][d]}）但實際有開市，以實際為準"
                    )
                    del entry["holidays"][d]
                entry["closures"].pop(d, None)

            d = max(month, entry["start"])
            while d <= through:
                if (
                    d.weekday() in weekdays
                    and d not in traded
                    and d not in entry["holidays"]
                ):
                    entry["closures"].setdefault(d, _UNSCHEDULED_NAME)
                d += timedelta(days=1)

            # 只往前不往後：這個月最後一天的資料偶爾時有時無（剛收盤時的快取），確認過的不收回
            confirmed = max(through, confirmed) if confirmed else through
            entry["confirmed_through"] = confirmed
            month = next_month
