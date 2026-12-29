"""正在合的那一根 K：成交一筆一筆加進來，收掉就是一根 `Bar`。不認得時鐘，什麼時候收由 `BarSeries` 決定。"""

from abc import ABC, abstractmethod
from datetime import date, datetime

from common.sessions import DatedSection
from engine.data_series.bars.period import Period
from engine.messages.market import Bar, Trade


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
