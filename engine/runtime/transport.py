"""
匯流排：行情來源、Gateway、策略端之間只透過它溝通。`publish` 通知訂閱這個頻道的每一個，`send` 把命令交給指定的目的地。

送達一律經過 clock，延遲 0 也一樣。延遲只套用在跟 Gateway 的往來，行情不延遲。
"""

from collections.abc import Callable
from datetime import timedelta
from functools import partial
from typing import Any

from engine.runtime.clock import Clock

Handler = Callable[[Any], None]

GATEWAY = "gateway"  # 目的地：委託、帳戶查詢送到這裡

# 頻道
TRADE = "md.trade"
BOOK = "md.book"
STATUS = "md.status"
REPORT = "exec.report"  # 委託回報
ACCOUNT = "account"  # 帳戶快照、到期結算
LOG = "log"  # 發生過的事，誰要記誰訂

_DELAYED = (REPORT, ACCOUNT)  # Gateway 發的，有延遲


class Bus:
    """程式內的匯流排。延遲固定，同一種訊息先送的先到。"""

    def __init__(self, clock: Clock, latency: timedelta) -> None:
        """`latency` 是跟 Gateway 往來的單程延遲。"""
        self._clock = clock
        self._latency = latency
        self._subscribers: dict[str, list[Handler]] = {}
        self._endpoints: dict[str, Handler] = {}

    def subscribe(self, topic: str, handler: Handler) -> None:
        self._subscribers.setdefault(topic, []).append(handler)

    def publish(self, topic: str, msg: Any) -> None:
        """沒人訂閱就沒人收，不算錯。"""
        dt = self._clock.now()
        if topic in _DELAYED:
            dt += self._latency
        for handler in self._subscribers.get(topic, ()):
            self._clock.post_message(dt, partial(handler, msg))

    def register(self, endpoint: str, handler: Handler) -> None:
        if endpoint in self._endpoints:
            raise ValueError(f"endpoint is already registered: {endpoint}")
        self._endpoints[endpoint] = handler

    def send(self, endpoint: str, msg: Any) -> None:
        handler = self._endpoints.get(endpoint)
        if handler is None:
            raise ValueError(f"endpoint is not registered: {endpoint}")
        self._clock.post_message(
            self._clock.now() + self._latency, partial(handler, msg)
        )
