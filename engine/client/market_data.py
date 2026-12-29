"""
一支策略看到的市場資料：照宣告建每一種 K，K 收完算指標、叫策略。策略只讀 `series`，拿到的都是收完的。

啟動期：外面照 `required` 去拿開始前的資料，用 `load` 放進來；不夠的，開始後自己累積。
盤中：
1. 開收盤、成交交給每一種 K（`BarSeries`），什麼時候收由它決定。
2. 收完一根，吃它的指標跟著算。
3. 同一刻要收的都收完，`main` 有收、而且全部湊滿了，才叫策略。
"""

from collections import deque
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from typing import Any

from engine.data_series.bars.bar_series import BarSeries
from engine.data_series.inputs import Bars, Indicator, Input
from engine.messages.market import Status, Trade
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
        self._inputs = inputs
        self._main = main
        self._on_ready = on_ready

        # 指標要算出 count 個值，K 就要多留幾根
        keep = {name: spec.count for name, spec in inputs.items()}
        for spec in inputs.values():
            if isinstance(spec, Indicator):
                keep[spec.on] = max(keep[spec.on], spec.window + spec.count - 1)
        self._bars = {
            name: BarSeries(
                clock,
                instrument,
                kind=replace(spec, count=keep[name]),
                on_bar=partial(self._on_bar, name),
            )
            for name, spec in inputs.items()
            if isinstance(spec, Bars)
        }
        # 名字 -> 最近幾筆：K 就是 `BarSeries` 的那一份，指標另外放
        self._items: dict[str, deque[Any]] = {
            name: self._bars[name].bars if name in self._bars else deque(maxlen=n)
            for name, n in keep.items()
        }

    @staticmethod
    def _check(inputs: dict[str, Input], main: str) -> None:
        kinds = [replace(s, count=1) for s in inputs.values() if isinstance(s, Bars)]
        if len(set(kinds)) != len(kinds):
            raise ValueError(f"the same kind of bars is declared twice: {list(inputs)}")
        for name, spec in inputs.items():
            if isinstance(spec, Indicator) and not isinstance(
                inputs.get(spec.on), Bars
            ):
                raise ValueError(
                    f"{name}: on={spec.on!r} is not a declared kind of bars"
                )
        if not isinstance(inputs.get(main), Bars):
            raise ValueError(f"main={main!r} is not a declared kind of bars")

    # ---- 啟動期 ----

    def required(self) -> dict[str, Bars]:
        """要從外面拿的資料，連指標需要的根數都算進去了。指標自己算，不在裡面。"""
        return {
            name: replace(self._inputs[name], count=self._items[name].maxlen)
            for name in self._bars
        }

    def load(self, name: str, items: list[Any]) -> None:
        """放進開始之前的資料：收完的，從舊到新。比要求的少可以，順序不對報錯。"""
        if name not in self._bars:
            raise ValueError(
                f"{name!r} is not loaded from outside, only {list(self._bars)} are"
            )
        for item in items:
            self._bars[name].append(item)
            self._calculate(name, is_new=True)

    def missing(self) -> dict[str, int]:
        """還沒湊滿的名字，各差幾筆；空的就是都湊滿了。"""
        short = {n: s.count - len(self._items[n]) for n, s in self._inputs.items()}
        return {name: n for name, n in short.items() if n > 0}

    # ---- 盤中 ----

    def on_status(self, status: Status) -> None:
        for bars in self._bars.values():
            bars.on_status(status)

    def on_trade(self, trade: Trade) -> list[str]:
        """每種 K 各處理一次。回傳時間不對的地方，平常是空的。"""
        issues = {name: bars.on_trade(trade) for name, bars in self._bars.items()}
        return [f"{name}: {issue}" for name, issue in issues.items() if issue]

    def _on_bar(self, name: str, is_new: bool) -> None:
        """`name` 這種 K 收完一根，或剛收掉的那一根補了晚到的成交（`is_new` 是 False，不重新叫策略）。"""
        self._calculate(name, is_new)
        if is_new and name == self._main:  # 排在這一刻其他要收的 K 後面
            self._clock.set_timer(self._clock.now(), self._notify)

    def _calculate(self, name: str, is_new: bool) -> None:
        """吃這種 K 的指標各算一個值；不是新的一根，就換掉最後一個。"""
        bars = self._items[name]
        for key, spec in self._inputs.items():
            if (
                isinstance(spec, Indicator)
                and spec.on == name
                and len(bars) >= spec.window
            ):
                value = spec.fn(list(bars)[-spec.window :])
                if is_new:
                    self._items[key].append(value)
                else:
                    self._items[key][-1] = value

    def _notify(self) -> None:
        if not self.missing():
            self._on_ready()

    # ---- 策略讀 ----

    def series(self, name: str) -> list[Any]:
        """這個名字最近 `count` 筆，最新的在最後。K 是 `Bar`，指標是函式算出來的值。"""
        if name not in self._inputs:
            raise KeyError(f"{name!r} is not declared, only {list(self._inputs)} are")
        return list(self._items[name])[-self._inputs[name].count :]
