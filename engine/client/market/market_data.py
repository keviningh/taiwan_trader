"""
一支策略看到的市場資料：收成交與交易狀態，合 K、算指標，收完了叫策略。策略只讀 `series`，拿到的都是收完的。

啟動期：外面照 `required` 去拿開始前的資料，用 `load` 放進來；不夠的，開始後自己累積。
盤中：
1. 成交進來，每條 K 更新進行中的那一根。
2. 時間 K 到了時間就收，不等下一筆成交：一節中間的由計時器收，收在收盤的（每一節最後一根、日 K）等收盤狀態。
   量 K 夠量就收，當天最後一節收盤時沒滿的也收。
3. 收完一根，吃它的指標跟著算。
4. 同一刻要收的都收完，`main` 有收、而且全部湊滿了，才叫策略。

整段沒有成交就沒有那根 K，也不叫策略。
"""

from collections import deque
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from common.sessions import DatedSection
from engine.client.market.bar import Bar
from engine.client.market.inputs import Bars, Indicator, Input, TimeBars
from engine.messages.market import Status, StatusKind, Trade
from engine.reference.instrument import Instrument
from engine.runtime.clock import Clock


class MarketData:
    def __init__(
        self,
        clock: Clock,
        instrument: Instrument,
        inputs: dict[str, Input],
        main: str,
        on_ready: Callable[[], None],
    ) -> None:
        """`main` 是哪個名字的 K 收完要叫策略；叫的方式是 `on_ready`。"""
        self._check(inputs, main)
        self._clock = clock
        self._instrument = instrument
        self._inputs = inputs
        self._main = main
        self._on_ready = on_ready

        self._builders = {
            name: spec.builder()
            for name, spec in inputs.items()
            if isinstance(spec, Bars)
        }
        # 名字 -> 最近幾筆。指標要算出 count 個值，K 就要多留幾根
        keep = {name: spec.count for name, spec in inputs.items()}
        for spec in inputs.values():
            if isinstance(spec, Indicator):
                keep[spec.on] = max(keep[spec.on], spec.window + spec.count - 1)
        self._items: dict[str, deque[Any]] = {
            n: deque(maxlen=k) for n, k in keep.items()
        }

        self._sections: list[DatedSection] = []  # 這個交易日的每一節
        self._section: DatedSection | None = None  # 現在開著的；收著是 None

    @staticmethod
    def _check(inputs: dict[str, Input], main: str) -> None:
        kinds = [replace(s, count=1) for s in inputs.values() if isinstance(s, Bars)]
        if len(set(kinds)) != len(kinds):
            raise ValueError(f"同一種 K 宣告了兩次：{list(inputs)}")
        for name, spec in inputs.items():
            if isinstance(spec, Indicator) and not isinstance(
                inputs.get(spec.on), Bars
            ):
                raise ValueError(f"{name} 的 on={spec.on!r} 不是宣告過的 K")
        if not isinstance(inputs.get(main), Bars):
            raise ValueError(f"main={main!r} 不是宣告過的 K")

    # ---- 啟動期 ----

    def required(self) -> dict[str, Input]:
        """要從外面拿的資料，連指標需要的根數都算進去了。指標自己算，不在裡面。"""
        return {
            name: replace(self._inputs[name], count=self._items[name].maxlen)
            for name in self._builders
        }

    def load(self, name: str, items: list[Any]) -> None:
        """放進開始之前的資料：收完的，從舊到新。比要求的少可以，順序不對報錯。"""
        if name not in self._builders:
            raise ValueError(f"{name!r} 不用從外面拿，要的是 {list(self._builders)}")
        for item in items:
            self._append(name, item)

    def missing(self) -> dict[str, int]:
        """還沒湊滿的名字，各差幾筆；空的就是都湊滿了。"""
        short = {n: s.count - len(self._items[n]) for n, s in self._inputs.items()}
        return {name: n for name, n in short.items() if n > 0}

    # ---- 盤中 ----

    def on_status(self, status: Status) -> None:
        if status.kind is StatusKind.OPEN:
            self._sections = self._instrument.sections_on(status.trading_date)
            self._section = next(s for s in self._sections if s.name == status.section)
        elif status.kind is StatusKind.CLOSE:
            self._section = None
            for name, builder in self._builders.items():
                if builder.ends_at is not None and builder.ends_at <= status.dt:
                    self._close(name)

    def on_trade(self, trade: Trade) -> None:
        if self._section is None:
            raise ValueError(f"{trade.symbol} {trade.dt} 的成交不在開盤中")
        for name, builder in self._builders.items():
            started = builder.add(trade, self._sections)
            if builder.is_full:
                self._close(name)
            elif started and builder.ends_at < self._section.closes_at:
                self._clock.set_timer(builder.ends_at, lambda n=name: self._close(n))

    def _close(self, name: str) -> None:
        self._append(name, self._builders[name].finish())
        if name == self._main:  # 排在這一刻其他要收的 K 後面
            self._clock.set_timer(self._clock.now(), self._notify)

    def _append(self, name: str, bar: Bar) -> None:
        """放進收完的一根，吃它的指標跟著算。"""
        bars = self._items[name]
        # 同一秒可能收好幾根量 K，時間 K 不會
        if bars and (
            bar.dt < bars[-1].dt
            or (bar.dt == bars[-1].dt and isinstance(self._inputs[name], TimeBars))
        ):
            raise ValueError(f"{name}：{bars[-1].dt} 之後又來了 {bar.dt} 的")
        bars.append(bar)
        for key, spec in self._inputs.items():
            if (
                isinstance(spec, Indicator)
                and spec.on == name
                and len(bars) >= spec.window
            ):
                self._items[key].append(spec.fn(list(bars)[-spec.window :]))

    def _notify(self) -> None:
        if not self.missing():
            self._on_ready()

    # ---- 策略讀 ----

    def series(self, name: str) -> list[Any]:
        """這個名字最近 `count` 筆，最新的在最後。K 是 `Bar`，指標是函式算出來的值。"""
        if name not in self._inputs:
            raise KeyError(f"沒有宣告 {name!r}，宣告過的是 {list(self._inputs)}")
        return list(self._items[name])[-self._inputs[name].count :]
