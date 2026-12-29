"""
更新交易日曆 storage/reference/calendar.json 與核對到哪天 calendar_confirmed.json（格式與 TradingCalendar 在
common/calendar.py；這裡是唯一的寫入者）。後者不進 git，沒有的話就從日曆的 start 重新核對。
全部由程式寫，每次跑都更新：休市日表重抓今年和明年（公布後還會修改），實際交易日從 confirmed_through 那個月抓到這個月。
"""

import json
import logging
from datetime import date, timedelta
from pathlib import Path

from common.calendar import (
    CALENDAR_FILE,
    CONFIRMED_FILE,
    TradingCalendar,
    dump_calendar,
    dump_confirmed,
    parse_calendar,
    read_calendars,
    read_confirmed,
)
from common.contracts import add_months
from sources.taiwan_server import TaiwanServer

# 新日曆的初始值（檔案裡的字串格式）
_EMPTY_ENTRY = {
    "weekdays": ["monday", "tuesday", "wednesday", "thursday", "friday"],
    "start": "20210101",
    "scheduled_through": "",
    "holidays": {},
    "closures": {},
}
# 實際交易日只看得出沒開市，看不出原因
_UNSCHEDULED_NAME = "臨時停市"


class Calendars:
    """
    calendar.json，一份日曆一筆：load 讀檔，update 更新一份並寫回，get 用名字取出 TradingCalendar。
    只讀不更新（例如回測）就不用呼叫 update，也就不需要 server。
    """

    def __init__(
        self, reference_path: Path, data: dict, confirmed: dict[str, date]
    ) -> None:
        self.reference_path = reference_path
        self._data = data  # 跟 calendar.json 一樣的格式（日期是字串）
        self._confirmed = confirmed  # 日曆的名字 -> 核對到哪天

    @classmethod
    def load(cls, reference_path: Path) -> "Calendars":
        return cls(
            reference_path,
            read_calendars(reference_path),
            read_confirmed(reference_path),
        )

    def get(self, name: str) -> TradingCalendar:
        if name not in self._data:
            raise KeyError(f"{CALENDAR_FILE} has no {name}")
        return TradingCalendar(
            name, parse_calendar(self._data[name]), self._confirmed.get(name)
        )

    def update(self, name: str, server: TaiwanServer) -> bool:
        """抓最新的休市日表與實際交易日，有變的檔案才寫回；回傳有沒有變。"""
        logging.info("=============== Calendar Update ===============")
        raw = self._data.get(name)
        old_confirmed = self._confirmed.get(name)
        entry = parse_calendar({**_EMPTY_ENTRY, **(raw or {})})
        today = date.today()
        self._update_holidays(server, entry, today)
        confirmed = self._update_closures(server, entry, old_confirmed, today)

        # 先寫日曆再寫核對日期：中間斷掉的話下次會重新核對，不會漏掉臨時停市
        dumped = dump_calendar(entry)
        if dumped != raw:
            self._data[name] = dumped
            self._write(CALENDAR_FILE, self._data)
        if confirmed != old_confirmed:
            self._confirmed[name] = confirmed
            self._write(CONFIRMED_FILE, dump_confirmed(self._confirmed))
        if dumped == raw and confirmed == old_confirmed:
            logging.info("[Calendar] No update needed (unchanged)")
            return False
        logging.info(
            f"[Calendar] Updated ({len(entry['holidays'])} holidays, "
            f"{len(entry['closures'])} closures; confirmed through "
            f"{confirmed}, scheduled through {entry['scheduled_through']})"
        )
        return True

    def _write(self, file_name: str, data: dict) -> None:
        self.reference_path.mkdir(parents=True, exist_ok=True)
        (self.reference_path / file_name).write_text(
            json.dumps(data, indent=4, ensure_ascii=False) + "\n", encoding="utf-8"
        )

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
    def _update_closures(
        server: TaiwanServer, entry: dict, confirmed: date | None, today: date
    ) -> date | None:
        """
        從 `confirmed` 的隔天那個月抓到這個月，回傳新的核對日期：平日沒開市、又不在 holidays 的就是 closures。
        過去的月份整個月都算確認；這個月確認到最後一個有資料的交易日。
        """
        weekdays = set(entry["weekdays"])
        start = confirmed + timedelta(days=1) if confirmed else entry["start"]
        month = start.replace(day=1)
        while month <= today:
            try:
                traded = set(server.fetch_trading_days(month))
            except Exception as e:
                logging.error(f"[Calendar] Trading days {month:%Y-%m} failed: {e}")
                return confirmed

            next_month = add_months(month, 1)
            if next_month <= today:
                if not traded:
                    logging.error(
                        f"[Calendar] No trading days for past month {month:%Y-%m}"
                    )
                    return confirmed
                through = next_month - timedelta(days=1)
            elif traded:
                through = max(traded)
            else:
                return confirmed  # 這個月還沒有資料

            for d in traded:
                if d.weekday() not in weekdays:
                    logging.error(
                        f"[Calendar] {d} is a weekend but the market opened, weekdays cannot express it"
                    )
                    return confirmed
                if d in entry["holidays"]:
                    logging.warning(
                        f"[Calendar] {d} is listed as a holiday ({entry['holidays'][d]}) but the market opened, keeping it open"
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
            month = next_month
        return confirmed
