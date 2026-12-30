"""
接好的引擎：啟動的順序、行情怎麼分給 Gateway 和策略端。每種模式共用；選哪些零件在各模式自己的檔（`backtest.py`）。
"""

from typing import NamedTuple

from engine.account import Account, RoundTrip
from engine.client.client import Client, LogItem, TradeIssue
from engine.gateway.sim_gateway import SimGateway
from engine.messages.market import Status, Trade
from engine.runtime.clock import SimulatedClock
from engine.runtime.transport import LOG, STATUS, TRADE, Bus
from engine.source.market_cleaner import MarketCleaner
from engine.source.replay.replay_source import ReplaySource


class RunResult(NamedTuple):
    account: Account  # 跑完時的帳戶
    log: list[LogItem]

    @property
    def round_trips(self) -> list[RoundTrip]:
        """每一趟來回，照平倉先後。"""
        return [x for x in self.log if isinstance(x, RoundTrip)]


class Engine:
    """接好的零件，和啟動的順序。"""

    def __init__(
        self,
        clock: SimulatedClock,
        bus: Bus,
        source: ReplaySource,
        gateway: SimGateway,
        client: Client,
    ) -> None:
        self._clock = clock
        self._bus = bus
        self._source = source
        self._cleaner = MarketCleaner()
        self._gateway = gateway
        self._client = client
        self._log: list[LogItem] = []
        bus.subscribe(LOG, self._log.append)

    def run(self) -> RunResult:
        if missing := self._client.market.missing():
            print(
                f"still short of data, the strategy is asked once it is full: {missing}"
            )

        self._source.start(self._on_data)
        self._clock.run()
        return RunResult(self._client.account, self._log)

    def _on_data(self, item: Status | Trade) -> None:
        """行情先整理過；整理好的每一則先給 Gateway，再上匯流排給策略端。"""
        items, dropped = self._cleaner.clean(item)
        if dropped:
            self._bus.publish(LOG, TradeIssue(item, dropped))
        for x in items:
            self._gateway.on_data(x)
            self._bus.publish(TRADE if isinstance(x, Trade) else STATUS, x)
