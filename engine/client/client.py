"""
策略端：一支策略，和它的 OMS、條件單、執行器、策略帳戶、市場資料。零件之間互不認得，執行順序都寫在這裡。

- 成交：條件單有沒有碰到 → 照新的價格再看一次規則 → 合 K，K 收完了問策略。
- 回報：先記帳 → 再給 OMS，它才看得到新的部位。
- OMS 要做的事經過條件單、執行器變成請求，送去 Gateway；平掉的來回、擋下的單、平不掉的通知發到 `log`。
- 每次都照 `next_check` 排計時器：到了時間，沒有行情也會再看一次規則。
"""

from datetime import date
from typing import NamedTuple

from common.sessions import DatedSection
from engine.client.execution.conditional_book import ConditionalBook
from engine.client.execution.executor import Executor
from engine.client.execution.order_manager import Blocked, OrderManager, Output, Stuck
from engine.client.market.market_data import MarketData
from engine.client.order import Submit
from engine.client.rules.rule import Limit, Rule, RuleSet
from engine.client.situation import Situation
from engine.client.strategy.strategy import Strategy
from engine.client.strategy.strategy_account import RoundTrip, StrategyAccount
from engine.messages.market import Status, StatusKind, Trade
from engine.messages.report import AccountSnapshot, OrderFilled, Report
from engine.reference.fees import Fees
from engine.reference.instrument import Instrument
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

LogItem = RoundTrip | Blocked | Stuck  # 發到 `log` 的


class StrategyConfig(NamedTuple):
    """跑一支策略要給的東西。"""

    name: str  # 單號用它開頭
    strategy: Strategy
    instrument: Instrument
    initial_capital: float
    strategy_rules: list[Rule]  # 這支策略的交易規則，沒有就寫 []
    risk_rules: list[Rule]  # 風控


class Client:
    def __init__(
        self,
        clock: Clock,
        bus: Bus,
        account_name: str,
        config: StrategyConfig,
        fees: Fees,
    ) -> None:
        """`account_name` 是下單用的券商帳戶。"""
        instrument = config.instrument
        self._clock = clock
        self._bus = bus
        self._symbol = instrument.symbol
        self._strategy = config.strategy
        self._oms = OrderManager(
            config.name,
            instrument,
            strategy_rules=RuleSet(config.strategy_rules),
            risk_rules=RuleSet(config.risk_rules),
        )
        self._book = ConditionalBook()
        self._executor = Executor(account_name, instrument.symbol)
        self.account = StrategyAccount(config.initial_capital, instrument, fees)
        self.market = MarketData(
            clock,
            instrument,
            config.strategy.inputs,
            config.strategy.main,
            on_ready=self._decide,
        )

        self._trading_date: date | None = None  # 第一節開盤前是 None
        self._section: DatedSection | None = None  # 現在開著的；收著是 None
        self._price: float | None = None  # 最新成交價
        self._tags: dict[str, str] = {}  # 這一節送出的單號 -> 標記，成交回報沒有帶
        self._timer: Timer | None = None  # 下一次再看規則

        bus.subscribe(trade_topic(self._symbol), self._on_trade)
        bus.subscribe(status_topic(self._symbol), self._on_status)
        bus.subscribe(report_topic(account_name), self._on_report)
        bus.subscribe(account_topic(account_name), self._on_account)

    # ---- 匯流排來的 ----

    def _on_status(self, status: Status) -> None:
        if status.kind is StatusKind.DAY_CHANGE:
            self._trading_date = status.trading_date
        elif status.kind is StatusKind.OPEN:
            self._section = DatedSection(status.section, status.dt, status.closes_at)
            self._tags.clear()  # 上一節的單都結束了
        elif status.kind is StatusKind.CLOSE:
            self._section = None
        self._review()
        self.market.on_status(status)

    def _on_trade(self, trade: Trade) -> None:
        self._price = trade.price
        for triggered in self._book.on_trade(trade, self._situation()):
            self._send(self._oms.on_triggered(triggered))
        self._review()
        self.market.on_trade(trade)

    def _on_report(self, report: Report) -> None:
        if isinstance(report, OrderFilled):
            tag = self._tags[report.order_id]
            for closed in self.account.apply_fill(report, self._trading_date, tag):
                self._bus.publish(LOG, closed)
        self._send(self._oms.on_report(report, self._situation()))
        self._schedule()

    def _on_account(self, snapshot: AccountSnapshot) -> None:
        """跟券商對帳。成交回報比快照先到，所以這時候部位應該一樣；不一樣就是程式有錯。"""
        positions = {p.symbol: p.qty for p in snapshot.positions}
        theirs, ours = positions.get(self._symbol, 0), self.account.position
        if ours != theirs:
            raise RuntimeError(
                f"{snapshot.dt} {self._symbol} 對帳不符：券商 {theirs} 口，策略 {ours} 口"
            )

    # ---- 做決定 ----

    def _decide(self) -> None:
        """`main` 收完了：問策略想要哪些單。收盤了、或規則說停，就不問。"""
        s = self._situation()
        if not s.is_open:
            return
        restriction = self._oms.restriction(s)
        if restriction is not None and restriction.limit is Limit.HALT:
            return
        orders = self._strategy.decide(self.market, self.account)
        self._send(self._oms.declare(orders, s))
        self._schedule()

    def _review(self) -> None:
        """照現在的狀況再看一次規則和在外的單。"""
        self._send(self._oms.review(self._situation()))
        self._schedule()

    def _situation(self) -> Situation:
        account = self.account
        return Situation(
            now=self._clock.now(),
            trading_date=self._trading_date,
            section=self._section,
            position=account.position,
            equity=account.cash if self._price is None else account.equity(self._price),
        )

    # ---- 送出去、排計時器 ----

    def _send(self, outputs: list[Output]) -> None:
        """OMS 要做的事經過條件單、執行器，送去 Gateway；擋下的單和平不掉的通知拿去記。"""
        for x in outputs:
            if isinstance(x, Blocked | Stuck):
                self._bus.publish(LOG, x)
                continue
            for action in self._book.on_action(x):
                if isinstance(action, Submit):
                    self._tags[action.order_id] = action.order.tag
                for request in self._executor.on_action(action, self._clock.now()):
                    self._bus.send(GATEWAY, request)

    def _schedule(self) -> None:
        """照 `next_check` 排下一次 `_review`；時間沒變就不動。"""
        at = self._oms.next_check(self._situation())
        if self._timer is not None:
            if self._timer.dt == at:
                return
            self._timer.cancel()
            self._timer = None
        if at is not None:
            self._timer = self._clock.set_timer(at, self._on_time)

    def _on_time(self) -> None:
        self._timer = None
        self._review()
