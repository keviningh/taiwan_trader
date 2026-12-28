"""
策略端，一個帳戶一個：接匯流排和時鐘，自己只轉送。每支策略一個 `StrategyRunner` 和一個 `MarketData`。

- 成交先給 `StrategyRunner`（停損先看到這個價格），再給 `MarketData` 合 K；K 收完了再叫 `StrategyRunner` 問策略。
- `StrategyRunner` 交出來的請求送 Gateway，其他的發到 `log`；然後照它說的時間排計時器。
- 收到帳戶快照就跟各策略的部位加總核對。
"""

from collections import defaultdict
from functools import partial
from typing import NamedTuple

from engine.client.execution.order_manager import Blocked, Stuck
from engine.client.market.market_data import MarketData
from engine.client.strategy.strategy_account import RoundTrip
from engine.client.strategy.strategy_runner import (
    Output,
    StrategyConfig,
    StrategyRunner,
)
from engine.messages.market import Status, Trade
from engine.messages.report import AccountSnapshot, Report
from engine.messages.request import NewOrder, Request
from engine.reference.fees import Fees
from engine.runtime.clock import Clock, Timer
from engine.runtime.transport import (
    GATEWAY,
    LOG,
    Bus,
    account_topic,
    report_topic,
    status_topic,
    trade_topic,
)


class LogEntry(NamedTuple):
    """發到 `log` 的一件事。"""

    strategy: str
    item: RoundTrip | Blocked | Stuck


class Client:
    def __init__(
        self,
        clock: Clock,
        bus: Bus,
        account_name: str,
        configs: list[StrategyConfig],
        fees: dict[str, Fees],
    ) -> None:
        """`account_name` 是下單用的券商帳戶。`fees`：合約代號 -> 那個合約的費用。"""
        self._clock = clock
        self._bus = bus
        # 以下都是 策略名字 -> 它的東西
        self.runners: dict[str, StrategyRunner] = {}
        self.markets: dict[str, MarketData] = {}
        self._timers: dict[str, Timer] = {}  # 下一次叫 review
        self._names: dict[str, list[str]] = defaultdict(list)  # 合約 -> 做它的策略
        self._owners: dict[str, str] = {}  # 單號 -> 哪支策略的

        for c in configs:
            if c.name in self.runners:
                raise ValueError(f"策略名字重複：{c.name}")
            symbol = c.instrument.symbol
            self.runners[c.name] = StrategyRunner(c, account_name, fees[symbol])
            self.markets[c.name] = MarketData(
                clock,
                c.instrument,
                c.strategy.inputs,
                c.strategy.main,
                on_ready=partial(self._decide, c.name),
            )
            self._names[symbol].append(c.name)

        for symbol in self._names:
            bus.subscribe(trade_topic(symbol), self._on_trade)
            bus.subscribe(status_topic(symbol), self._on_status)
        bus.subscribe(report_topic(account_name), self._on_report)
        bus.subscribe(account_topic(account_name), self._on_account)

    # ---- 匯流排、時鐘來的 ----

    def _on_status(self, status: Status) -> None:
        for name in self._names[status.symbol]:
            self._emit(name, self.runners[name].on_status(status, self._clock.now()))
            self.markets[name].on_status(status)

    def _on_trade(self, trade: Trade) -> None:
        for name in self._names[trade.symbol]:
            self._emit(name, self.runners[name].on_trade(trade, self._clock.now()))
            self.markets[name].on_trade(trade)

    def _decide(self, name: str) -> None:
        """這支策略的 `main` 收完了。"""
        out = self.runners[name].decide(self.markets[name], self._clock.now())
        self._emit(name, out)

    def _on_report(self, report: Report) -> None:
        name = self._owners[report.order_id]
        self._emit(name, self.runners[name].on_report(report, self._clock.now()))

    def _on_account(self, snapshot: AccountSnapshot) -> None:
        """成交回報比快照先到，所以這時候部位應該一樣；不一樣就是程式有錯。"""
        theirs = {p.symbol: p.qty for p in snapshot.positions}
        for symbol, names in self._names.items():
            ours = sum(self.runners[name].account.position for name in names)
            if ours != theirs.get(symbol, 0):
                raise RuntimeError(
                    f"{snapshot.dt} {symbol} 對帳不符：券商 {theirs.get(symbol, 0)} 口，策略加總 {ours} 口"
                )

    def _on_time(self, name: str) -> None:
        del self._timers[name]
        self._emit(name, self.runners[name].review(self._clock.now()))

    # ---- 送出去 ----

    def _emit(self, name: str, outputs: list[Output]) -> None:
        for x in outputs:
            if isinstance(x, Request):
                if isinstance(x, NewOrder):
                    self._owners[x.order_id] = name
                self._bus.send(GATEWAY, x)
            else:
                self._bus.publish(LOG, LogEntry(name, x))
        self._schedule(name)

    def _schedule(self, name: str) -> None:
        """照 `next_check` 排計時器；時間沒變就不動。"""
        at = self.runners[name].next_check(self._clock.now())
        timer = self._timers.get(name)
        if timer is not None:
            if timer.dt == at:
                return
            timer.cancel()
            del self._timers[name]
        if at is not None:
            self._timers[name] = self._clock.set_timer(at, partial(self._on_time, name))
