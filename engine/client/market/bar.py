"""K 棒：收完的一根、週期、從成交一筆一筆合出來。不認得時鐘，什麼時候收由用的人決定。"""

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from common.sessions import DatedSection
from engine.messages.market import Trade


@dataclass(frozen=True, slots=True)
class Bar:
    """一根收完的 K。"""

    dt: datetime  # 收完的時刻；時間 K 跟 CSV 的標籤一樣
    trading_date: date
    open: float
    high: float
    low: float
    close: float
    volume: float


# ---- 週期 ----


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
            raise ValueError(f"{text} 還沒做")
        raise ValueError(f"看不懂的週期 {text!r}（支援 mN 與 day）")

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
        raise ValueError(f"{dt} 不在任何一節裡")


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


# ---- 合 K ----


class BarBuilder(ABC):
    """把成交合成 K，只管進行中的那一根。兩種 K 只差在什麼時候收。"""

    def __init__(self) -> None:
        self.ends_at: datetime | None = None  # 最晚幾點收；沒有進行中的是 None
        self._trading_date: date | None = None
        self._open = self._high = self._low = self._close = 0.0
        self._volume = 0.0  # 0 就是這一根還沒有成交

    @property
    def is_full(self) -> bool:
        """量夠了，不用等到 `ends_at` 就該收。"""
        return False

    def begin(
        self, dt: datetime, trading_date: date, sections: list[DatedSection]
    ) -> None:
        """一節開盤，或上一根剛收完：時間 K 從 `dt` 開始下一根。量 K 等第一筆成交，這裡不用做事。"""

    @abstractmethod
    def label(self, dt: datetime, sections: list[DatedSection]) -> datetime:
        """`dt` 的成交屬於最晚幾點收的那一根，跟 `ends_at` 比就知道是不是進行中的這一根。"""

    @abstractmethod
    def add(self, trade: Trade, sections: list[DatedSection]) -> None:
        """加一筆成交。`sections` 是那個交易日的每一節。"""

    @abstractmethod
    def finish(self) -> Bar | None:
        """收掉進行中的那一根；整根沒有成交是 None。"""

    def _update(self, trade: Trade) -> None:
        if self._volume == 0:
            self._open = self._high = self._low = trade.price
        self._high = max(self._high, trade.price)
        self._low = min(self._low, trade.price)
        self._close = trade.price
        self._volume += trade.volume

    def _take(self, dt: datetime) -> Bar:
        bar = Bar(
            dt=dt,
            trading_date=self._trading_date,
            open=self._open,
            high=self._high,
            low=self._low,
            close=self._close,
            volume=self._volume,
        )
        self.ends_at = None
        self._volume = 0.0
        return bar


class TimeBarBuilder(BarBuilder):
    """時間 K：一根接一根，時間到了收。"""

    def __init__(self, period: Period) -> None:
        super().__init__()
        self._period = period

    def begin(
        self, dt: datetime, trading_date: date, sections: list[DatedSection]
    ) -> None:
        if self.ends_at is None:  # 日 K 跨好幾節，後面幾節開盤時已經在進行
            self.ends_at = self.label(dt, sections)
            self._trading_date = trading_date

    def label(self, dt: datetime, sections: list[DatedSection]) -> datetime:
        return self._period.window(dt, sections)[1]

    def add(self, trade: Trade, sections: list[DatedSection]) -> None:
        self._update(trade)

    def finish(self) -> Bar | None:
        if self._volume == 0:
            self.ends_at = None
            return None
        return self._take(self.ends_at)


class VolumeBarBuilder(BarBuilder):
    """量 K：累積到 `size` 口就收，跨過去的那一筆整筆算進去。不跨交易日，沒滿的在當天最後一節收盤時收。"""

    def __init__(self, size: float) -> None:
        super().__init__()
        self._size = size
        self._last_dt = datetime.min  # 最晚一筆成交的時間，晚到的不會讓它倒退

    @property
    def is_full(self) -> bool:
        return self.ends_at is not None and self._volume >= self._size

    def label(self, dt: datetime, sections: list[DatedSection]) -> datetime:
        return sections[-1].closes_at

    def add(self, trade: Trade, sections: list[DatedSection]) -> None:
        if self.ends_at is None:
            self.ends_at = self.label(trade.dt, sections)
            self._trading_date = trade.trading_date
        self._last_dt = max(self._last_dt, trade.dt)
        self._update(trade)

    def finish(self) -> Bar:
        return self._take(self._last_dt if self.is_full else self.ends_at)
