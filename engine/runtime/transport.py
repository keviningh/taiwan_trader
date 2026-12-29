"""
匯流排：整個引擎一條，行情來源、Gateway、策略端之間只透過它溝通。`publish` 通知訂閱這個頻道的每一個，
`send` 把命令交給指定的目的地。

送達一律經過 clock（延遲 0 也一樣），一筆資料引起的反應才會照順序做完。訂閱者在發布的當下決定。
延遲只套用在跟 Gateway 的往來：委託、回報、帳戶快照。行情不延遲 —— K 照時間準時收，成交晚到就進不了那一根。
現在只有程式內傳送；網路的橋之後再加。
"""

from collections.abc import Callable
from datetime import timedelta
from functools import partial
from typing import Any

from engine.runtime.clock import Clock

Handler = Callable[[Any], None]

GATEWAY = "gateway"  # 委託、帳戶查詢送到這裡
LOG = "log"  # 發生過的事，誰要記誰訂

_REPORT, _ACCOUNT = "exec.report.", "account."  # Gateway 發的，有延遲


def trade_topic(symbol: str) -> str:
    return f"md.trade.{symbol}"


def book_topic(symbol: str) -> str:
    return f"md.book.{symbol}"


def status_topic(symbol: str) -> str:
    return f"md.status.{symbol}"


def report_topic(account: str) -> str:
    return f"{_REPORT}{account}"


def account_topic(account: str) -> str:
    return f"{_ACCOUNT}{account}"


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
        if topic.startswith((_REPORT, _ACCOUNT)):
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
