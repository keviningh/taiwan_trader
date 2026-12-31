"""
策略端：一支策略，和它的 OMS、條件單、執行器、帳戶、市場資料。零件之間互不認得，執行順序都寫在這裡。

- 成交：條件單有沒有碰到 → 照新的價格再看一次規則 → 合 K，K 收完了問策略。
- 回報：執行器先看，子單換回母單，它自己處理的不往上報 → 記帳 → 再給 OMS，它才看得到新的部位。
- OMS 要做的事經過條件單、執行器變成請求，送去 Gateway；送出的請求、平掉的來回、擋下的單、平不掉的通知、風控的限制變了發到 `log`。
- 收到的行情已經整理過（`MarketCleaner`）；晚到的成交不停，補回 K 或丟掉，發到 `log`。
- 每次都照 `next_check` 排計時器：到了時間，沒有行情也會再看一次規則。
- 開盤期間每分鐘記一次權益；收盤後帳戶快照到了再記一次，這時候最後的成交和結算都進帳了。
"""

from collections.abc import Iterable
from datetime import date, datetime, timedelta
from functools import partial
from typing import NamedTuple

from common.sessions import DatedSection
from engine.account import Account, RoundTrip
from engine.client.executor.conditional_book import ConditionalBook
from engine.client.executor.executor import Executor, ExecutorResult, Stuck
from engine.client.market_data import MarketData
from engine.client.oms.order_manager import Blocked, OmsResult, OrderManager
from engine.client.rules.rule import Rule, RuleSet
from engine.client.shared.action import Submit
from engine.client.shared.restriction import Limit, RestrictionChange
from engine.client.shared.situation import Situation
from engine.client.strategy import Strategy
from engine.messages.account import AccountSnapshot, PositionSettled
from engine.messages.market import Status, StatusKind, Trade
from engine.messages.order.report import OrderFilled, OrderReport
from engine.messages.order.request import OrderRequest
from engine.reference.fees import Fees
from engine.reference.instrument import Instrument
from engine.runtime.clock import Clock, Timer
from engine.runtime.transport import (
    ACCOUNT,
    GATEWAY,
    LOG,
    REPORT,
    STATUS,
    TRADE,
    Bus,
)


class TradeIssue(NamedTuple):
    """有問題的成交，和怎麼處理的。"""

    trade: Trade
    reason: str


class RequestRecord(NamedTuple):
    """一筆請求的紀錄：請求本身，加上送出時的最新成交價。Gateway 用不到這個價格，所以不放在請求裡。"""

    request: OrderRequest
    last_price: float | None  # 還沒有成交過是 None


class EquityPoint(NamedTuple):
    """某一刻的帳戶，用最新成交價算。"""

    dt: datetime
    trading_date: date
    price: float
    position: int
    cash: float
    equity: float


# 發到 `log` 的
LogItem = (
    RequestRecord
    | RoundTrip
    | Blocked
    | Stuck
    | RestrictionChange
    | TradeIssue
    | EquityPoint
)

_EQUITY_EVERY = timedelta(minutes=1)


class AccountConfig(NamedTuple):
    """下單用的券商帳戶。"""

    initial_capital: float
    fees: Fees  # 這個帳戶的收費方案下，要跑的合約的費用


class Client:
    def __init__(
        self,
        clock: Clock,
        bus: Bus,
        instrument: Instrument,
        account: AccountConfig,
        strategy: Strategy,
        risk_rules: list[Rule],
    ) -> None:
        self._clock = clock
        self._bus = bus
        self._symbol = instrument.symbol
        self._spec = instrument.spec
        self._strategy = strategy
        self._oms = OrderManager(
            instrument,
            strategy_rules=RuleSet(strategy.rules),
            risk_rules=RuleSet(risk_rules),
        )
        self._book = ConditionalBook()
        self._executor = Executor(instrument)
        self.account = Account(account.initial_capital, instrument, account.fees)
        self.market = MarketData(
            clock,
            instrument,
            strategy.inputs,
            strategy.main,
            on_ready=self._decide,
        )

        self._trading_date: date | None = None  # 第一節開盤前是 None
        self._section: DatedSection | None = None  # 最近開盤的那一節，收盤後還留著
        self._is_open = False
        self._price: float | None = None  # 最新成交價
        self._tags: dict[str, str] = {}  # 這一節送出的單號 -> 標記，成交回報沒有帶
        self._timer: Timer | None = None  # 下一次再看規則

        bus.subscribe(TRADE, self._on_trade)
        bus.subscribe(STATUS, self._on_status)
        bus.subscribe(REPORT, self._on_report)
        bus.subscribe(ACCOUNT, self._on_account)

    # ---- 匯流排來的 ----

    def _on_status(self, status: Status) -> None:
        if status.kind is StatusKind.DAY_CHANGE:
            self._trading_date = status.trading_date
        elif status.kind is StatusKind.OPEN:
            self._section = DatedSection(status.section, status.dt, status.closes_at)
            self._is_open = True
            self._tags.clear()  # 上一節的單都結束了
            self._schedule_equity(status.dt + _EQUITY_EVERY)
        elif status.kind is StatusKind.CLOSE:
            self._is_open = False
        self._review()
        self.market.on_status(status)

    def _on_trade(self, trade: Trade) -> None:
        self._price = trade.price
        for triggered in self._book.on_trade(trade, self._situation()):
            self._handle_oms(self._oms.on_triggered(triggered))
        self._review()
        issues = self.market.on_trade(trade)
        self._log(TradeIssue(trade, issue) for issue in issues)

    def _on_report(self, report: OrderReport) -> None:
        self._handle_executor(self._executor.on_report(report, self._situation()))
        self._schedule()

    def _on_account(self, message: AccountSnapshot | PositionSettled) -> None:
        if isinstance(message, PositionSettled):
            dt, price = message.dt, message.price
            self._log(self.account.settle(dt, price, self._trading_date))
        else:
            self._reconcile(message)
            # 看快照的時間：沒有延遲時，它比收盤的通知先到
            if self._section and message.dt >= self._section.closes_at:
                self._log_equity()

    def _reconcile(self, snapshot: AccountSnapshot) -> None:
        """跟券商對帳。成交回報比快照先到，所以這時候部位和現金都應該一樣；不一樣就是程式有錯。"""
        positions = {p.symbol: p.qty for p in snapshot.positions}
        theirs = positions.get(self._symbol, 0), snapshot.cash
        ours = self.account.position, self.account.cash
        if ours != theirs:
            raise RuntimeError(
                f"{snapshot.dt} {self._symbol} (position, cash) mismatch: broker {theirs}, client {ours}"
            )

    # ---- 做決定 ----

    def _decide(self) -> None:
        """`main` 收完了：問策略想要哪些單。收盤那一刻也問，要給預約單；規則說停就不問。"""
        s = self._situation()
        restriction = self._oms.restriction(s)
        if restriction is not None and restriction.limit is Limit.HALT:
            return
        orders = self._strategy.decide(self.market, self.account)
        self._handle_oms(self._oms.declare(orders, s))
        self._schedule()

    def _review(self) -> None:
        """照現在的狀況再看一次：執行器該再送、再撤的，規則和在外的單。"""
        self._handle_executor(self._executor.review(self._situation()))
        s = self._situation()
        self._handle_oms(self._oms.review(s))
        change = self._oms.risk_change(s)
        if change is not None:
            self._log([change])
        self._schedule()

    def _situation(self) -> Situation:
        account = self.account
        return Situation(
            now=self._clock.now(),
            trading_date=self._trading_date,
            section=self._section if self._is_open else None,
            position=account.position,
            equity=account.cash if self._price is None else account.equity(self._price),
            price=self._price,
            spec=self._spec,
        )

    # ---- 處理 OMS 和執行器的結果、排計時器 ----

    def _handle_oms(self, result: OmsResult) -> None:
        """OMS 的結果：擋下的單拿去記，要做的事經過條件單、交給執行器。"""
        self._log(result.blocked)
        actions = self._book.on_actions(result.actions)
        for action in actions:
            if isinstance(action, Submit):
                self._tags[action.order_id] = action.order.tag
        self._handle_executor(self._executor.on_actions(actions, self._situation()))

    def _handle_executor(self, result: ExecutorResult) -> None:
        """執行器的結果：請求先送去 Gateway 再拿去記，平不掉的通知也記；最後處理回報。"""
        for request in result.requests:
            self._bus.send(GATEWAY, request)
        self._log(RequestRecord(r, self._price) for r in result.requests)
        self._log(result.stuck)
        for report in result.reports:
            self._report_up(report)

    def _report_up(self, report: OrderReport) -> None:
        """用回報更新，單號已經是母單的：先記帳，再給 OMS。"""
        if isinstance(report, OrderFilled):
            tag = self._tags[report.order_id]
            self._log(self.account.apply_fill(report, self._trading_date, tag))
        self._handle_oms(self._oms.on_report(report, self._situation()))

    def _log(self, items: Iterable[LogItem]) -> None:
        for item in items:
            self._bus.publish(LOG, item)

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

    # ---- 權益 ----

    def _schedule_equity(self, at: datetime) -> None:
        """排下一次記權益。收盤那一刻不排，由收盤後的帳戶快照記。"""
        if at < self._section.closes_at:
            self._clock.set_timer(at, partial(self._on_equity_time, at))

    def _on_equity_time(self, at: datetime) -> None:
        if self._is_open:
            self._log_equity()
            self._schedule_equity(at + _EQUITY_EVERY)

    def _log_equity(self) -> None:
        if self._price is None:  # 還沒有成交過，算不出來
            return
        account, price = self.account, self._price
        point = EquityPoint(
            self._clock.now(),
            self._trading_date,
            price,
            account.position,
            account.cash,
            account.equity(price),
        )
        self._log([point])
