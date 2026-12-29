"""
一種 K 的整條：進行中的那一根，和最近收完的幾根。決定什麼時候開始、什麼時候收。

- 時間 K 到了時間就收，不等下一筆成交：一節中間的由計時器收，收在收盤的（每一節最後一根、日 K）等收盤狀態。
  量 K 夠量就收，當天最後一節收盤時沒滿的也收。
- 分鐘 K 整根沒有成交時補一根平盤：用上一根的收盤價，量 0。日 K 不補。
- 晚到的成交補回剛收掉的那一根；時間不對的不報錯，丟掉並回傳說明。
"""

from collections import deque
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime

from common.sessions import DatedSection
from engine.data_series.inputs import Bars, TimeBars
from engine.messages.market import Bar, Status, StatusKind, Trade
from engine.reference.instrument import Instrument
from engine.runtime.clock import Clock


class BarSeries:
    def __init__(
        self,
        clock: Clock,
        instrument: Instrument,
        kind: Bars,
        on_bar: Callable[[bool], None],
    ) -> None:
        """留最近 `kind.count` 根。`on_bar` 在收完一根時叫，參數是 True；補回剛收掉的那一根時是 False。"""
        self._clock = clock
        self._instrument = instrument
        self._kind = kind
        self._on_bar = on_bar
        self._builder = kind.builder()
        self.bars: deque[Bar] = deque(maxlen=kind.count)  # 收完的，最新的在最後

        self._trading_date: date | None = None  # 第一節開盤前是 None
        self._sections: list[DatedSection] = []  # 這個交易日的每一節
        self._closes_at: datetime | None = None  # 現在這一節幾點收；收著是 None

    def on_status(self, status: Status) -> None:
        if status.kind is StatusKind.OPEN:
            self._trading_date = status.trading_date
            self._sections = self._instrument.sections_on(status.trading_date)
            self._closes_at = status.closes_at
            # 盤中才收到開盤，就從現在這一根開始
            self._begin(max(status.dt, self._clock.now()))
        elif status.kind is StatusKind.CLOSE:
            self._closes_at = None
            ends_at = self._builder.ends_at
            if ends_at is not None and ends_at <= status.dt:
                bar = self._finish()
                # 另外排一個，這種 K 的指標算錯不影響其他種
                self._clock.set_timer(self._clock.now(), lambda: self._add(bar))

    def on_trade(self, trade: Trade) -> str:
        """最近開盤的那一節裡的一筆成交，收盤後才到的也可以。回傳時間不對時怎麼處理的，平常是空字串。"""
        builder = self._builder
        ends_at = builder.ends_at
        label = builder.label(trade.dt, self._sections)
        if ends_at is None:
            is_late = self._closes_at is None  # 開盤中是量 K 在等第一筆
        else:
            is_late = label < ends_at
        if is_late:
            return self._correct(label, trade)
        if ends_at is not None and label > ends_at:
            if label > builder.label(ends_at, self._sections):
                return "more than one bar ahead, dropped"
            self._on_time(ends_at)  # 已經是下一根的成交，不等時鐘
        builder.add(trade, self._sections)
        if builder.is_full:
            self._add(self._finish())
        return ""

    def append(self, bar: Bar) -> None:
        """放進收完的一根，不叫 `on_bar`。順序不對報錯。"""
        bars = self.bars
        # 同一秒可能收好幾根量 K，時間 K 不會
        if bars and (
            bar.dt < bars[-1].dt
            or (bar.dt == bars[-1].dt and isinstance(self._kind, TimeBars))
        ):
            raise ValueError(f"{self._kind}: bar {bar.dt} came after {bars[-1].dt}")
        bars.append(bar)

    def _begin(self, dt: datetime) -> None:
        """從 `dt` 開始下一根。收在一節中間的排計時器；收在收盤的等收盤狀態，那一刻的成交要先併進來。"""
        self._builder.begin(dt, self._trading_date, self._sections)
        ends_at = self._builder.ends_at
        if ends_at is not None and ends_at < self._closes_at:
            self._clock.set_timer(ends_at, lambda: self._on_time(ends_at))

    def _on_time(self, ends_at: datetime) -> None:
        """收掉 `ends_at` 的那一根，開始下一根。"""
        if self._builder.ends_at != ends_at:  # 下一根的成交先到，已經收了
            return
        bar = self._finish()
        self._begin(ends_at)  # 排在通知前面，外面算錯了下一根也已經開始
        self._add(bar)

    def _finish(self) -> Bar | None:
        """收掉進行中的那一根，沒有成交就補平盤；不用補的是 None。"""
        ends_at = self._builder.ends_at
        return self._builder.finish() or self._flat_bar(ends_at)

    def _add(self, bar: Bar | None) -> None:
        if bar is not None:
            self.append(bar)
            self._on_bar(True)

    def _flat_bar(self, dt: datetime) -> Bar | None:
        """整根沒有成交：用上一根的收盤價補平盤。日 K 不補；還沒有過任何一根時，沒有價格可以補。"""
        if self._kind.period == "day" or not self.bars:
            return None
        price = self.bars[-1].close
        return Bar(dt, self._trading_date, price, price, price, price, volume=0.0)

    def _correct(self, label: datetime, trade: Trade) -> str:
        """晚到的成交：補回剛收掉的那一根，更早的不改。"""
        bars = self.bars
        if not bars or bars[-1].dt != label:
            return f"late, bar {label} is no longer the last one, dropped"
        bar, price = bars[-1], trade.price
        if bar.volume == 0:  # 補的平盤，換成真的
            bar = replace(bar, open=price, high=price, low=price)
        bars[-1] = replace(
            bar,
            high=max(bar.high, price),
            low=min(bar.low, price),
            close=price,
            volume=bar.volume + trade.volume,
        )
        self._on_bar(False)
        return f"late, merged into bar {label}"
