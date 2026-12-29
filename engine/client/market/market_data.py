"""
一支策略看到的市場資料：收成交與交易狀態，合 K、算指標，收完了叫策略。策略只讀 `series`，拿到的都是收完的。

啟動期：外面照 `required` 去拿開始前的資料，用 `load` 放進來；不夠的，開始後自己累積。
盤中：
1. 成交進來，每條 K 更新進行中的那一根。
2. 時間 K 到了時間就收，不等下一筆成交：一節中間的由計時器收，收在收盤的（每一節最後一根、日 K）等收盤狀態。
   量 K 夠量就收，當天最後一節收盤時沒滿的也收。
3. 收完一根，吃它的指標跟著算。
4. 同一刻要收的都收完，`main` 有收、而且全部湊滿了，才叫策略。

分鐘 K 整根沒有成交時補一根平盤：用上一根的收盤價，量 0，照樣叫策略。日 K 不補。
晚到的成交補回剛收掉的那一根；時間不對的不報錯，丟掉並回傳說明。
"""

from collections import deque
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime
from functools import partial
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

        self._trading_date: date | None = None  # 第一節開盤前是 None
        self._sections: list[DatedSection] = []  # 這個交易日的每一節
        self._closes_at: datetime | None = None  # 現在這一節幾點收；收著是 None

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
            self._trading_date = status.trading_date
            self._sections = self._instrument.sections_on(status.trading_date)
            self._closes_at = status.closes_at
            # 盤中才收到開盤，就從現在這一根開始
            dt = max(status.dt, self._clock.now())
            for name in self._builders:
                self._begin(name, dt)
        elif status.kind is StatusKind.CLOSE:
            self._closes_at = None
            for name, builder in self._builders.items():
                if builder.ends_at is not None and builder.ends_at <= status.dt:
                    # 各自排一個，一種 K 的指標算錯不影響其他種
                    add = partial(self._add, name, self._finish(name))
                    self._clock.set_timer(self._clock.now(), add)

    def on_trade(self, trade: Trade) -> list[str]:
        """最近開盤的那一節裡的一筆成交，收盤後才到的也可以。回傳時間不對的地方，平常是空的。"""
        issues = []
        for name, builder in self._builders.items():
            ends_at = builder.ends_at
            label = builder.label(trade.dt, self._sections)
            if ends_at is None:
                is_late = self._closes_at is None  # 開盤中是量 K 在等第一筆
            else:
                is_late = label < ends_at
            if is_late:
                issues.append(self._correct(name, label, trade))
                continue
            if ends_at is not None and label > ends_at:
                if label > builder.label(ends_at, self._sections):
                    issues.append(f"{name}：時間超前不只一根，丟掉")
                    continue
                self._on_time(name, ends_at)  # 已經是下一根的成交，不等時鐘
            builder.add(trade, self._sections)
            if builder.is_full:
                self._add(name, self._finish(name))
        return issues

    def _correct(self, name: str, label: datetime, trade: Trade) -> str:
        """晚到的成交：補回剛收掉的那一根，指標重算，不重新叫策略。更早的不改。"""
        bars = self._items[name]
        if not bars or bars[-1].dt != label:
            return f"{name}：補不回標 {label} 的 K，丟掉"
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
        for key, value in self._indicators(name):
            self._items[key][-1] = value
        return f"{name}：補回標 {label} 的 K"

    def _begin(self, name: str, dt: datetime) -> None:
        """從 `dt` 開始下一根。收在一節中間的排計時器；收在收盤的等收盤狀態，那一刻的成交要先併進來。"""
        builder = self._builders[name]
        builder.begin(dt, self._trading_date, self._sections)
        if builder.ends_at is not None and builder.ends_at < self._closes_at:
            ends_at = builder.ends_at
            self._clock.set_timer(ends_at, lambda: self._on_time(name, ends_at))

    def _on_time(self, name: str, ends_at: datetime) -> None:
        """收掉 `ends_at` 的那一根，開始下一根。"""
        if self._builders[name].ends_at != ends_at:  # 下一根的成交先到，已經收了
            return
        bar = self._finish(name)
        self._begin(name, ends_at)  # 排在算指標前面，算錯了下一根也已經開始
        self._add(name, bar)

    def _finish(self, name: str) -> Bar | None:
        """收掉進行中的那一根，沒有成交就補平盤；不用補的是 None。"""
        builder = self._builders[name]
        ends_at = builder.ends_at
        return builder.finish() or self._flat_bar(name, ends_at)

    def _add(self, name: str, bar: Bar | None) -> None:
        """盤中收完的一根：放進去，是 `main` 就排叫策略。"""
        if bar is None:
            return
        self._append(name, bar)
        if name == self._main:  # 排在這一刻其他要收的 K 後面
            self._clock.set_timer(self._clock.now(), self._notify)

    def _flat_bar(self, name: str, dt: datetime) -> Bar | None:
        """整根沒有成交：用上一根的收盤價補平盤。日 K 不補；還沒有過任何一根時，沒有價格可以補。"""
        bars = self._items[name]
        if self._inputs[name].period == "day" or not bars:
            return None
        price = bars[-1].close
        return Bar(dt, self._trading_date, price, price, price, price, volume=0.0)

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
        for key, value in self._indicators(name):
            self._items[key].append(value)

    def _indicators(self, name: str) -> list[tuple[str, Any]]:
        """吃這種 K 的指標，用現在的 K 各算一個值。"""
        bars = self._items[name]
        return [
            (key, spec.fn(list(bars)[-spec.window :]))
            for key, spec in self._inputs.items()
            if isinstance(spec, Indicator)
            and spec.on == name
            and len(bars) >= spec.window
        ]

    def _notify(self) -> None:
        if not self.missing():
            self._on_ready()

    # ---- 策略讀 ----

    def series(self, name: str) -> list[Any]:
        """這個名字最近 `count` 筆，最新的在最後。K 是 `Bar`，指標是函式算出來的值。"""
        if name not in self._inputs:
            raise KeyError(f"沒有宣告 {name!r}，宣告過的是 {list(self._inputs)}")
        return list(self._items[name])[-self._inputs[name].count :]
