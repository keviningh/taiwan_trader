"""
交易日曆 storage/reference/calendar.json，一份日曆一筆，鍵是它的名字（例如 TAIWAN）：
- weekdays：每週固定開市的星期，寫名稱（"monday" … "sunday"）；讀進來是 date.weekday()（週一 = 0）
- start：日曆從哪天開始，更早的日子不知道有沒有開市
- holidays：事先公布的休市日（證交所休市日表），只留落在 weekdays 的
- closures：事先沒公布、實際卻沒開市的日子（颱風停市），比對證交所每月的實際交易日找出來
- scheduled_through：休市日表涵蓋到哪一天，之後的日子不知道有沒有開市

實際交易日核對到哪一天（confirmed_through，在這之前的 closures 是確定的）另外放 calendar_confirmed.json：{"TAIWAN": "20261224"}。
它講的是這台電腦的資料更新到哪，每次更新都會變，所以不進 git；跑過 market_updater 才有。

日期一律 "YYYYMMDD"。這裡只有格式、讀取與規則；寫檔、什麼時候更新、怎麼找出 closures 在 market_updater（一份檔案一個寫入者）。
"""

import json
from datetime import date, datetime, time, timedelta
from pathlib import Path


CALENDAR_FILE = "calendar.json"
CONFIRMED_FILE = "calendar_confirmed.json"

# 星期的名稱，位置就是 date.weekday()。不用 calendar.day_name / strptime("%A")：它們跟著系統語系變
WEEKDAYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)


def parse_weekday(name: str) -> int:
    """星期名稱 -> date.weekday()（週一 = 0）。"""
    if name not in WEEKDAYS:
        raise ValueError(f"unknown weekday {name!r}, must be one of {WEEKDAYS}")
    return WEEKDAYS.index(name)


def _to_str(d: date | None) -> str:
    return d.strftime("%Y%m%d") if d else ""


def _to_date(s: str) -> date | None:
    return date.fromisoformat(s) if s else None


def read_calendars(reference_path: Path) -> dict:
    """整份 calendar.json（日期是字串）；還沒有檔案回 {}。"""
    path = reference_path / CALENDAR_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def read_confirmed(reference_path: Path) -> dict[str, date]:
    """calendar_confirmed.json：每份日曆核對到哪天；還沒有檔案回 {}。"""
    path = reference_path / CONFIRMED_FILE
    if not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {name: _to_date(d) for name, d in raw.items()}


def dump_confirmed(confirmed: dict[str, date]) -> dict:
    """read_confirmed 的反向。"""
    return {name: _to_str(d) for name, d in confirmed.items()}


def parse_calendar(raw: dict) -> dict:
    """calendar.json 的一份日曆 -> 日期都換成 date（還沒有的日期是 None）。"""
    return {
        "weekdays": [parse_weekday(name) for name in raw["weekdays"]],
        "start": _to_date(raw["start"]),
        "scheduled_through": _to_date(raw["scheduled_through"]),
        "holidays": {_to_date(d): n for d, n in raw["holidays"].items()},
        "closures": {_to_date(d): n for d, n in raw["closures"].items()},
    }


def dump_calendar(entry: dict) -> dict:
    """parse_calendar 的反向，日期照順序排。"""
    return {
        "weekdays": [WEEKDAYS[i] for i in sorted(entry["weekdays"])],
        "start": _to_str(entry["start"]),
        "scheduled_through": _to_str(entry["scheduled_through"]),
        "holidays": {_to_str(d): n for d, n in sorted(entry["holidays"].items())},
        "closures": {_to_str(d): n for d, n in sorted(entry["closures"].items())},
    }


class TradingCalendar:
    """calendar.json 的一份日曆，回答交易日的問題；進出都是 date。"""

    def __init__(self, name: str, entry: dict, confirmed_through: date | None) -> None:
        """`entry` 是 parse_calendar 的結果；從檔案讀用 load。"""
        self.name = name
        self.weekdays = frozenset(entry["weekdays"])
        self.start = entry["start"]
        self.scheduled_through = entry["scheduled_through"]
        # 實際交易日核對到哪天（在這之前的臨時停市都已經知道）；還沒核對過是 None
        self.confirmed_through = confirmed_through
        # 平日卻不開市的日子：休市日表加上臨時停市。週末不在這裡，看 weekdays
        self.closed_days = frozenset(entry["holidays"]) | frozenset(entry["closures"])

    @classmethod
    def load(cls, reference_path: Path, name: str) -> "TradingCalendar":
        data = read_calendars(reference_path)
        if name not in data:
            raise KeyError(f"{CALENDAR_FILE} has no {name}")
        confirmed = read_confirmed(reference_path).get(name)
        return cls(name, parse_calendar(data[name]), confirmed)

    def is_trading_day(self, d: date) -> bool:
        if not self.start <= d <= self.scheduled_through:
            raise ValueError(
                f"{d} is outside the calendar ({self.start} ~ {self.scheduled_through})"
            )
        return d.weekday() in self.weekdays and d not in self.closed_days

    def trading_days(self, start: date, end: date) -> list[date]:
        """[start, end] 的交易日。"""
        days = []
        d = start
        while d <= end:
            if self.is_trading_day(d):
                days.append(d)
            d += timedelta(days=1)
        return days

    def next_trading_day(self, d: date) -> date:
        """d 之後（不含 d）的第一個交易日。"""
        d += timedelta(days=1)
        while not self.is_trading_day(d):
            d += timedelta(days=1)
        return d

    def previous_trading_day(self, d: date) -> date:
        """d 之前（不含 d）的最後一個交易日。"""
        d -= timedelta(days=1)
        while not self.is_trading_day(d):
            d -= timedelta(days=1)
        return d

    def trading_date(self, dt: datetime, day_boundary: time) -> date:
        """
        `dt` 這個時間點屬於哪個交易日：`day_boundary`（交易時段的分界，期貨是夜盤開盤 15:00；00:00 是交易日
        就是日曆日）（含）之後算隔天，其他算當天，再往後滾到交易日。
        週五 15:00 的夜盤算到週六、週六凌晨的後半段也是週六，週六不開市，都滾到下週一；連假前的夜盤同理。
        直接比時間，所以剛好在開盤那一刻也不會落在分界上。超出日曆涵蓋的範圍會報錯（is_trading_day）。
        """
        d = dt.date()
        if day_boundary != time(0) and dt.time() >= day_boundary:
            d += timedelta(days=1)
        while not self.is_trading_day(d):
            d += timedelta(days=1)
        return d
