"""
事件佇列與時鐘：一直取出最早的事件交給該收的人；收到的人處理完，可能再放新事件進來。

同一時間的順序：匯流排的訊息 → 計時器 → 資料，同一類照放進來的先後。一筆資料引起的零延遲反應全部做完，
才輪到下一筆資料；計時器排在同時間的資料前面（時間到了 = 這個時間點的資料還沒來）。

各層只透過 `Clock` 問時間、放事件、排計時器，迴圈由 `run` 跑。時間一律是沒有時區的台灣時間。
"""

import heapq
import itertools
from collections.abc import Callable
from datetime import datetime
from enum import IntEnum
from typing import Protocol

Action = Callable[[], None]


class _Kind(IntEnum):
    """同一時間的順位，小的先。"""

    MESSAGE = 0
    TIMER = 1
    DATA = 2


class Timer:
    """排好的計時器，只叫醒排它的那一方。取消後到了時間也不叫。"""

    __slots__ = ("dt", "_action", "_canceled")

    def __init__(self, dt: datetime, action: Action) -> None:
        self.dt = dt
        self._action = action
        self._canceled = False

    def cancel(self) -> None:
        self._canceled = True

    def _fire(self) -> None:
        if not self._canceled:
            self._action()


class Clock(Protocol):
    """各層看到的時鐘。"""

    def now(self) -> datetime: ...

    def post_message(self, dt: datetime, action: Action) -> None:
        """匯流排的訊息在 dt 送達。"""
        ...

    def post_data(self, dt: datetime, action: Action) -> None:
        """資料源的下一筆。同一時間內的先後由資料源排好（開盤 → 五檔 → 成交 → 收盤）。"""
        ...

    def set_timer(self, dt: datetime, action: Action) -> Timer: ...


class SimulatedClock:
    """模擬時間：直接跳到最早的事件，現在 = 正在處理的事件的時間。"""

    def __init__(self) -> None:
        self._queue: list[tuple[datetime, _Kind, int, Action]] = []
        self._seq = itertools.count()
        self._now: datetime | None = None

    def now(self) -> datetime:
        if self._now is None:
            raise RuntimeError("the clock has not started")
        return self._now

    def post_message(self, dt: datetime, action: Action) -> None:
        self._push(dt, _Kind.MESSAGE, action)

    def post_data(self, dt: datetime, action: Action) -> None:
        self._push(dt, _Kind.DATA, action)

    def set_timer(self, dt: datetime, action: Action) -> Timer:
        timer = Timer(dt, action)
        self._push(dt, _Kind.TIMER, timer._fire)
        return timer

    def run(self) -> None:
        """跑到佇列空了為止。"""
        while self._queue:
            dt, _, _, action = heapq.heappop(self._queue)
            self._now = dt
            action()

    def _push(self, dt: datetime, kind: _Kind, action: Action) -> None:
        if dt.tzinfo is not None:
            raise ValueError(f"time must not carry a time zone: {dt}")
        if self._now is not None and dt < self._now:
            raise ValueError(f"{dt} is earlier than now {self._now}")
        heapq.heappush(self._queue, (dt, kind, next(self._seq), action))
