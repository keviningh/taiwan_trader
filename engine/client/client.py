"""
策略端：一支策略，和它的 OMS、條件單、執行器、帳戶、市場資料。零件之間互不認得，執行順序都寫在這裡。

- 成交：條件單有沒有碰到 → 照新的價格再看一次規則 → 合 K，K 收完了問策略。
- 回報：執行器先看，子單換回母單，它自己處理的不往上報 → 記帳 → 再給 OMS，它才看得到新的部位。
- OMS 要做的事經過條件單、執行器變成請求，送去 Gateway；平掉的來回、擋下的單、平不掉的通知發到 `log`。
- 行情有問題不停：重複的開盤不理，漏掉的收盤補上，用不了的成交丟掉；成交的問題發到 `log`。
- 每次都照 `next_check` 排計時器：到了時間，沒有行情也會再看一次規則。
"""

from dataclasses import replace
from datetime import date
from typing import NamedTuple

from common.sessions import DatedSection
from engine.client.client_account import ClientAccount, RoundTrip
from engine.client.executor.conditional_book import ConditionalBook
from engine.client.executor.executor import Executor, ExecutorOutput, Stuck
from engine.client.market_data import MarketData
from engine.client.oms.order_manager import Blocked, OrderManager, Output
from engine.client.rules.rule import Rule, RuleSet
from engine.client.shared.action import Submit
from engine.client.shared.restriction import Limit
from engine.client.shared.situation import Situation
from engine.client.strategy import Strategy
from engine.messages.account import AccountSnapshot
from engine.messages.market import Status, StatusKind, Trade
from engine.messages.order.report import OrderFilled, OrderReport
from engine.messages.order.request import OrderRequest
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


class TradeIssue(NamedTuple):
    """有問題的成交，和怎麼處理的。"""

    trade: Trade
    reason: str


LogItem = RoundTrip | Blocked | Stuck | TradeIssue  # 發到 `log` 的


class AccountConfig(NamedTuple):
    """下單用的券商帳戶。"""

    name: str
    initial_capital: float
    fees: Fees  # 這個帳戶的收費方案下，要跑的合約的費用


class StrategyConfig(NamedTuple):
    strategy: Strategy
    rules: list[Rule]  # 這支策略的交易規則，沒有就寫 []


class Client:
    def __init__(
        self,
        clock: Clock,
        bus: Bus,
        instrument: Instrument,
        account: AccountConfig,
        strategy: StrategyConfig,
        risk_rules: list[Rule],
    ) -> None:
        self._clock = clock
        self._bus = bus
        self._symbol = instrument.symbol
        self._strategy = strategy.strategy
        self._oms = OrderManager(
            instrument,
            strategy_rules=RuleSet(strategy.rules),
            risk_rules=RuleSet(risk_rules),
        )
        self._book = ConditionalBook()
        self._executor = Executor(account.name, instrument)
        self.account = ClientAccount(account.initial_capital, instrument, account.fees)
        self.market = MarketData(
            clock,
            instrument,
            self._strategy.inputs,
            self._strategy.main,
            on_ready=self._decide,
        )

        self._trading_date: date | None = None  # 第一節開盤前是 None
        self._section: DatedSection | None = None  # 最近開盤的那一節，收盤後還留著
        self._is_open = False
        self._price: float | None = None  # 最新成交價
        self._tags: dict[str, str] = {}  # 這一節送出的單號 -> 標記，成交回報沒有帶
        self._timer: Timer | None = None  # 下一次再看規則

        bus.subscribe(trade_topic(self._symbol), self._on_trade)
        bus.subscribe(status_topic(self._symbol), self._on_status)
        bus.subscribe(report_topic(account.name), self._on_report)
        bus.subscribe(account_topic(account.name), self._on_account)

    # ---- 匯流排來的 ----

    def _on_status(self, status: Status) -> None:
        if status.kind is StatusKind.DAY_CHANGE:
            self._trading_date = status.trading_date
        elif status.kind is StatusKind.OPEN:
            if self._is_open:
                if status.closes_at == self._section.closes_at:  # 重複的
                    return
                self._on_status(  # 上一節的收盤漏了，先補
                    replace(
                        status,
                        dt=self._section.closes_at,
                        kind=StatusKind.CLOSE,
                        section=self._section.name,
                        closes_at=None,
                    )
                )
            self._section = DatedSection(status.section, status.dt, status.closes_at)
            self._is_open = True
            self._tags.clear()  # 上一節的單都結束了
        elif status.kind is StatusKind.CLOSE:
            self._is_open = False
        self._review()
        self.market.on_status(status)

    def _on_trade(self, trade: Trade) -> None:
        if reason := self._reject(trade):
            self._bus.publish(LOG, TradeIssue(trade, reason))
            return
        self._price = trade.price
        for triggered in self._book.on_trade(trade, self._situation()):
            self._send(self._oms.on_triggered(triggered))
        self._review()
        for issue in self.market.on_trade(trade):
            self._bus.publish(LOG, TradeIssue(trade, issue))

    def _reject(self, trade: Trade) -> str:
        """這一筆不能用的理由，空字串是可以用。擋在這裡，條件單、帳戶、K 都不會看到。"""
        if trade.price <= 0 or trade.volume <= 0:
            return "price or volume is not positive, dropped"
        s = self._section
        if s is None or not s.opens_at <= trade.dt <= s.closes_at:
            return "outside the section, dropped"
        return ""

    def _on_report(self, report: OrderReport) -> None:
        self._report_up(
            self._carry_out(self._executor.on_report(report, self._situation()))
        )
        self._schedule()

    def _on_account(self, snapshot: AccountSnapshot) -> None:
        """跟券商對帳。成交回報比快照先到，所以這時候部位應該一樣；不一樣就是程式有錯。"""
        positions = {p.symbol: p.qty for p in snapshot.positions}
        theirs, ours = positions.get(self._symbol, 0), self.account.position
        if ours != theirs:
            raise RuntimeError(
                f"{snapshot.dt} {self._symbol} position mismatch: broker {theirs}, strategy {ours}"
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
        """照現在的狀況再看一次：執行器該再送、再撤的，規則和在外的單。"""
        self._report_up(self._carry_out(self._executor.review(self._situation())))
        self._send(self._oms.review(self._situation()))
        self._schedule()

    def _situation(self) -> Situation:
        account = self.account
        return Situation(
            now=self._clock.now(),
            trading_date=self._trading_date,
            section=self._section if self._is_open else None,
            position=account.position,
            equity=account.cash if self._price is None else account.equity(self._price),
        )

    # ---- 送出去、往上報、排計時器 ----

    def _send(self, outputs: list[Output]) -> None:
        """OMS 要做的事經過條件單、執行器，送去 Gateway；擋下的單拿去記。執行器的回報等全部送完再往上報。"""
        s = self._situation()
        reports = []
        for x in outputs:
            if isinstance(x, Blocked):
                self._bus.publish(LOG, x)
                continue
            for action in self._book.on_action(x):
                if isinstance(action, Submit):
                    self._tags[action.order_id] = action.order.tag
                reports += self._carry_out(self._executor.on_action(action, s))
        self._report_up(reports)

    def _carry_out(self, outputs: list[ExecutorOutput]) -> list[OrderReport]:
        """執行器交出來的：請求送去 Gateway，平不掉的通知拿去記；剩下的是要往上報的。"""
        reports = []
        for x in outputs:
            if isinstance(x, Stuck):
                self._bus.publish(LOG, x)
            elif isinstance(x, OrderRequest):
                self._bus.send(GATEWAY, x)
            else:
                reports.append(x)
        return reports

    def _report_up(self, reports: list[OrderReport]) -> None:
        """母單的回報：先記帳，再給 OMS。"""
        for report in reports:
            if isinstance(report, OrderFilled):
                tag = self._tags[report.order_id]
                for closed in self.account.apply_fill(report, self._trading_date, tag):
                    self._bus.publish(LOG, closed)
            self._send(self._oms.on_report(report, self._situation()))

    def _schedule(self) -> None:
        """照 OMS 和執行器的 `next_check` 排下一次 `_review`；時間沒變就不動。"""
        s = self._situation()
        times = (self._oms.next_check(s), self._executor.next_check(s))
        at = min((t for t in times if t is not None), default=None)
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
