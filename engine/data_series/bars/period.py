"""時間 K 怎麼切：一筆成交屬於哪一根，從幾點到幾點。"""

import re
from abc import ABC, abstractmethod
from datetime import datetime, timedelta

from common.sessions import DatedSection


class Period(ABC):
    """時間 K 的週期：知道一筆成交屬於哪一根。"""

    @classmethod
    def parse(cls, text: str) -> "Period":
        """m1、m5、m60…，或 day。"""
        if re.fullmatch(r"m[1-9]\d*", text):
            return IntradayPeriod(timedelta(minutes=int(text[1:])))
        if text == "day":
            return DayPeriod()
        if text in ("week", "month"):
            raise ValueError(f"period {text} is not supported yet")
        raise ValueError(f"unknown period {text!r} (mN or day)")

    @abstractmethod
    def window(
        self, dt: datetime, sections: list[DatedSection]
    ) -> tuple[datetime, datetime]:
        """`dt` 那筆成交屬於哪一根：（起點, 收完的時刻）。`sections` 是那個交易日的每一節。"""

    @staticmethod
    def _section_at(dt: datetime, sections: list[DatedSection]) -> DatedSection:
        for s in sections:
            if s.opens_at <= dt <= s.closes_at:
                return s
        raise ValueError(f"{dt} is not in any section")


class IntradayPeriod(Period):
    """一節裡面的 K：從開盤起算，每 `length` 一根，最後一根截在收盤。"""

    def __init__(self, length: timedelta) -> None:
        self._length = length

    def window(
        self, dt: datetime, sections: list[DatedSection]
    ) -> tuple[datetime, datetime]:
        section = self._section_at(dt, sections)
        start = dt - (dt - section.opens_at) % self._length
        if start == section.closes_at:  # 收盤那一刻併進最後一根
            start -= self._length
        return start, min(start + self._length, section.closes_at)


class DayPeriod(Period):
    """日 K：一個交易日一根，從第一節開盤到最後一節收盤。"""

    def window(
        self, dt: datetime, sections: list[DatedSection]
    ) -> tuple[datetime, datetime]:
        self._section_at(dt, sections)
        return sections[0].opens_at, sections[-1].closes_at
