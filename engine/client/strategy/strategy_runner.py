"""
一支策略的零件接在一起：策略、OMS、條件單、執行器、策略帳戶。執行順序都寫在這裡。

不認得時鐘和匯流排：現在幾點由外面傳進來，要送的請求和要記的事放在回傳值裡。
"""

from datetime import date, datetime
from typing import NamedTuple

from common.sessions import DatedSection
from engine.client.execution.conditional_book import ConditionalBook
from engine.client.execution.executor import Executor
from engine.client.execution.order_manager import Blocked, OrderManager, Stuck
from engine.client.execution.order_manager import Output as OmsOutput
from engine.client.market.market_data import MarketData
from engine.client.order import Submit
from engine.client.rules.rule import Limit, Rule, RuleSet
from engine.client.situation import Situation
from engine.client.strategy.strategy import Strategy
from engine.client.strategy.strategy_account import RoundTrip, StrategyAccount
from engine.messages.market import Status, StatusKind, Trade
from engine.messages.report import OrderFilled, Report
from engine.messages.request import Request
from engine.reference.fees import Fees
from engine.reference.instrument import Instrument

# 請求送去 Gateway；其他是發生過的事，拿去記錄
Output = Request | RoundTrip | Blocked | Stuck


class StrategyConfig(NamedTuple):
    """跑一支策略要給的東西。"""

    name: str  # 同一個帳戶裡不能重複，單號用它開頭
    strategy: Strategy
    instrument: Instrument
    initial_capital: float
    strategy_rules: list[Rule]  # 這支策略的交易規則，沒有就寫 []
    risk_rules: list[Rule]  # 風控


class StrategyRunner:
    def __init__(self, config: StrategyConfig, account_name: str, fees: Fees) -> None:
        """`account_name` 是下單用的券商帳戶。"""
        self.account = StrategyAccount(config.initial_capital, config.instrument, fees)
        self._strategy = config.strategy
        self._oms = OrderManager(
            config.name,
            config.instrument,
            strategy_rules=RuleSet(config.strategy_rules),
            risk_rules=RuleSet(config.risk_rules),
        )
        self._book = ConditionalBook()
        self._executor = Executor(account_name, config.instrument.symbol)

        self._trading_date: date | None = None  # 第一節開盤前是 None
        self._section: DatedSection | None = None  # 現在開著的；收著是 None
        self._price: float | None = None  # 最新成交價
        self._tags: dict[str, str] = {}  # 這一節送出的單號 -> 標記，成交回報沒有帶

    def on_status(self, status: Status, now: datetime) -> list[Output]:
        if status.kind is StatusKind.DAY_CHANGE:
            self._trading_date = status.trading_date
            return []
        if status.kind is StatusKind.OPEN:
            self._section = DatedSection(status.section, status.dt, status.closes_at)
            self._tags.clear()  # 上一節的單都結束了
        elif status.kind is StatusKind.CLOSE:
            self._section = None
        return self.review(now)

    def on_trade(self, trade: Trade, now: datetime) -> list[Output]:
        """先看條件單有沒有碰到，再照新的價格看一次規則。"""
        self._price = trade.price
        out: list[Output] = []
        for triggered in self._book.on_trade(trade, self._situation(now)):
            out += self._send(self._oms.on_triggered(triggered), now)
        return out + self.review(now)

    def on_report(self, report: Report, now: datetime) -> list[Output]:
        """先記帳再給 OMS，OMS 才看得到新的部位。"""
        out: list[Output] = []
        if isinstance(report, OrderFilled):
            tag = self._tags[report.order_id]
            out += self.account.apply_fill(report, self._trading_date, tag)
        return out + self._send(self._oms.on_report(report, self._situation(now)), now)

    def decide(self, market: MarketData, now: datetime) -> list[Output]:
        """`main` 收完了：問策略想要哪些單。收盤了、或規則說停，就不問。"""
        s = self._situation(now)
        if not s.is_open:
            return []
        restriction = self._oms.restriction(s)
        if restriction is not None and restriction.limit is Limit.HALT:
            return []
        orders = self._strategy.decide(market, self.account)
        return self._send(self._oms.declare(orders, s), now)

    def review(self, now: datetime) -> list[Output]:
        """照現在的狀況再看一次在外的單。時間到了由外面叫，見 `next_check`。"""
        return self._send(self._oms.review(self._situation(now)), now)

    def next_check(self, now: datetime) -> datetime | None:
        """不靠行情和回報，什麼時候要再叫 `review`。"""
        return self._oms.next_check(self._situation(now))

    def _situation(self, now: datetime) -> Situation:
        account = self.account
        return Situation(
            now=now,
            trading_date=self._trading_date,
            section=self._section,
            position=account.position,
            equity=account.cash if self._price is None else account.equity(self._price),
        )

    def _send(self, outputs: list[OmsOutput], now: datetime) -> list[Output]:
        """OMS 要做的事經過條件單、執行器變成請求；擋下的單和平不掉的通知原樣交出去。"""
        out: list[Output] = []
        for x in outputs:
            if isinstance(x, Blocked | Stuck):
                out.append(x)
                continue
            for action in self._book.on_action(x):
                if isinstance(action, Submit):
                    self._tags[action.order_id] = action.order.tag
                out += self._executor.on_action(action, now)
        return out
