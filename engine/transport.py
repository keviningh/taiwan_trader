"""
匯流排：各層之間只透過它溝通。`publish` 通知訂閱這個頻道的每一個，`send` 把命令交給指定的目的地。

送達一律經過 clock（延遲 0 也一樣），一筆資料引起的反應才會照順序做完。訂閱者在發布的當下決定。
訂閱可以照完整的頻道，或照開頭（`md.` 收全部行情）。
現在只有程式內傳送；網路的橋之後再加。
"""

from collections.abc import Callable
from datetime import timedelta
from functools import partial
from typing import Any

from engine.clock import Clock

Handler = Callable[[Any], None]

BROKER = "broker"
EXCHANGE = "exchange"


MARKET_DATA = "md."  # 全部行情的開頭


def trade_topic(symbol: str) -> str:
    return f"md.trade.{symbol}"


def book_topic(symbol: str) -> str:
    return f"md.book.{symbol}"


def status_topic(symbol: str) -> str:
    return f"md.status.{symbol}"


def bar_topic(symbol: str) -> str:
    """原始的 K 棒，只在交易所那一側。"""
    return f"md.bar.{symbol}"


def report_topic(account: str) -> str:
    return f"exec.report.{account}"


def account_topic(account: str) -> str:
    return f"account.{account}"


class Bus:
    """程式內的匯流排。同一條的延遲都一樣，先送的先到。"""

    def __init__(self, clock: Clock, latency: timedelta) -> None:
        self._clock = clock
        self._latency = latency
        self._subscribers: dict[str, list[Handler]] = {}
        self._prefix_subscribers: list[tuple[str, Handler]] = []
        self._endpoints: dict[str, Handler] = {}

    def subscribe(self, topic: str, handler: Handler) -> None:
        self._subscribers.setdefault(topic, []).append(handler)

    def subscribe_prefix(self, prefix: str, handler: Handler) -> None:
        """頻道開頭是 `prefix` 的都收。"""
        self._prefix_subscribers.append((prefix, handler))

    def publish(self, topic: str, msg: Any) -> None:
        """沒人訂閱就沒人收，不算錯。完整頻道的訂閱者先收，再來是照開頭的。"""
        dt = self._clock.now() + self._latency
        for handler in self._subscribers.get(topic, ()):
            self._clock.post_message(dt, partial(handler, msg))
        for prefix, handler in self._prefix_subscribers:
            if topic.startswith(prefix):
                self._clock.post_message(dt, partial(handler, msg))

    def register(self, endpoint: str, handler: Handler) -> None:
        if endpoint in self._endpoints:
            raise ValueError(f"目的地已經登記過：{endpoint}")
        self._endpoints[endpoint] = handler

    def send(self, endpoint: str, msg: Any) -> None:
        handler = self._endpoints.get(endpoint)
        if handler is None:
            raise ValueError(f"沒有登記的目的地：{endpoint}")
        self._clock.post_message(
            self._clock.now() + self._latency, partial(handler, msg)
        )
