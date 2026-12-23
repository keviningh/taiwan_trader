"""
策略端：一個帳戶、多支策略，一支策略只管一個商品。只連得到客戶那一側的匯流排。

- 一份 `MarketData` 給所有策略；策略的 main 週期收完一根，而且暖身完、那根的交易日在交易區間裡，才叫 `decide`。
- 每支策略各有自己的 OMS（單號帶策略名稱）與策略帳戶。
- 回報照單號找回策略：成交先記進策略帳戶，再交給 OMS。
- 風控一支策略一份：收盤前平倉照策略的設定（`flat_before_close`，日內策略才寫），部位上限照組裝時給的。
  每一節開盤時，照收盤時間排好限制開始的計時器。
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol

from common.products import ProductCatalog, TickTable
from common.rollover import RolloverSchedule
from engine.client.market_data import MarketData, Period, Subscription
from engine.client.oms import OrderManager
from engine.client.orders import may_send
from engine.client.risk import FlatBeforeClose, RiskManager
from engine.client.strategy_account import StrategyAccount
from engine.clock import Clock
from engine.fees import FeePlans, Fees
from engine.messages.market import Bar
from engine.messages.order import Order
from engine.messages.report import OrderFilled, Report
from engine.messages.request import Request
from engine.transport import BROKER, Bus, report_topic


class StrategyMarket:
    """策略看到的市場資料：只有自己的商品，每個週期只到自己訂的根數。"""

    def __init__(self, md: MarketData, code: str, counts: dict[str, int]) -> None:
        self._md, self.code, self._counts = md, code, counts

    def bars(self, period: str) -> list[Bar]:
        if period not in self._counts:
            raise KeyError(f"沒有訂閱 {period}，訂了的是 {list(self._counts)}")
        return self._md.bars(self.code, period)[-self._counts[period] :]

    @property
    def contract(self) -> str | None:
        return self._md.contract(self.code)

    @property
    def trading_date(self) -> date | None:
        return self._md.trading_date(self.code)

    @property
    def warm(self) -> bool:
        """每個週期都湊滿訂的根數了。"""
        return all(
            len(self._md.bars(self.code, p)) >= n for p, n in self._counts.items()
        )


class Strategy(Protocol):
    subscriptions: list[tuple[str, int]]  # (週期, 根數)
    main: str  # 哪個週期收完就叫 decide
    # 收盤前要空手（日內策略）；沒寫就不套用
    flat_before_close: FlatBeforeClose | None

    def decide(
        self, market: StrategyMarket, account: StrategyAccount
    ) -> list[Order]: ...


@dataclass(frozen=True)
class StrategySpec:
    name: str
    strategy: Strategy
    code: str  # 合約或商品，例如 TAIFEX.TX
    initial_capital: float  # 策略帳戶的初始資金
    max_position: int | None  # 最壞情況的部位上限，None 是不限


class _Runner:
    """一支策略與它的市場資料、OMS、策略帳戶。"""

    def __init__(
        self,
        spec: StrategySpec,
        market: StrategyMarket,
        oms: OrderManager,
        account: StrategyAccount,
        risk: RiskManager,
    ) -> None:
        self.spec, self.market, self.oms, self.account = spec, market, oms, account
        self.risk = risk


class Client:
    def __init__(
        self,
        clock: Clock,
        bus: Bus,
        catalog: ProductCatalog,
        schedules: dict[str, RolloverSchedule],
        fee_plans: FeePlans,
        account: str,
        fee_plan: str,
        strategies: list[StrategySpec],
        first_day: date,
    ) -> None:
        """`first_day` 是交易區間的第一個交易日：之前的資料只拿來暖身。"""
        names = [s.name for s in strategies]
        if not strategies or len(set(names)) != len(names):
            raise ValueError(f"策略要至少一支、名稱不能重複：{names}")
        self._clock = clock
        self._bus = bus
        self._catalog = catalog
        self._fee_plans = fee_plans
        self._fee_plan = fee_plan
        self._first_day = first_day
        self._fees: dict[str, Fees] = {}
        self._ticks: dict[str, TickTable] = {}

        counts: dict[tuple[str, str], int] = {}  # 同一個商品同一個週期，取最多的根數
        for s in strategies:
            if s.strategy.main not in dict(s.strategy.subscriptions):
                raise ValueError(f"{s.name} 的 main {s.strategy.main} 不在它的訂閱裡")
            _check_flat_before_close(s, catalog)
            for period, n in s.strategy.subscriptions:
                key = (s.code, period)
                counts[key] = max(counts.get(key, 0), n)
        subs = [Subscription(c, Period.parse(p), n) for (c, p), n in counts.items()]
        self.market_data = md = MarketData(
            clock,
            bus,
            catalog,
            schedules,
            subs,
            self._on_bar,
            self._on_roll,
            self._on_open,
        )

        self.runners: dict[str, _Runner] = {}
        for s in strategies:
            market = StrategyMarket(
                self.market_data, s.code, dict(s.strategy.subscriptions)
            )
            acct = StrategyAccount(s.initial_capital, self._fees_of)
            risk = RiskManager(
                getattr(s.strategy, "flat_before_close", None), s.max_position
            )
            oms = OrderManager(
                f"{s.name}-",
                account,
                clock,
                self._send,
                lambda m=market: m.contract,
                lambda c=s.code: md.section(c),
                lambda a=acct: a.position,
                self._ticks_of,
                risk,
            )
            self.runners[s.name] = _Runner(s, market, oms, acct, risk)
        self.rolls: list[tuple[str, str | None, str]] = []
        bus.subscribe(report_topic(account), self._on_report)

    def _on_bar(self, sub: Subscription, bar: Bar) -> None:
        for r in self.runners.values():
            spec = r.spec
            if spec.code != sub.code or spec.strategy.main != sub.period.label:
                continue
            if bar.trading_date < self._first_day or not r.market.warm:
                continue
            orders = spec.strategy.decide(r.market, r.account)
            r.oms.reconcile(orders, self._clock.now())

    def _on_open(self, code: str, section: str, close: datetime) -> None:
        now = self._clock.now()
        for r in self.runners.values():
            if r.spec.code == code:
                for t in r.risk.times(section, close):
                    if t > now:
                        self._clock.set_timer(t, r.oms.on_time)

    def _on_roll(self, code: str, old: str | None, new: str) -> None:
        self.rolls.append((code, old, new))

    def _on_report(self, report: Report) -> None:
        name = report.order_id.rsplit("-", 1)[0]
        r = self.runners[name]
        if isinstance(report, OrderFilled):
            w = r.oms.orders[report.order_id]
            r.account.apply_fill(
                report.dt,
                report.symbol,
                report.side * report.qty,
                report.price,
                r.market.trading_date,
                _tag_of(w.order, report),
                report.order_id,
            )
        r.oms.on_report(report)

    def _send(self, req: Request) -> None:
        self._bus.send(BROKER, req)

    def _fees_of(self, symbol: str) -> Fees:
        fees = self._fees.get(symbol)
        if fees is None:
            exchg, product, *_ = symbol.split(".")
            spec = self._catalog.get(exchg, product)
            fees = self._fee_plans.fees(self._fee_plan, self._catalog, spec)
            self._fees[symbol] = fees
        return fees

    def _ticks_of(self, symbol: str) -> TickTable:
        ticks = self._ticks.get(symbol)
        if ticks is None:
            exchg, product, *_ = symbol.split(".")
            ticks = self._catalog.ticks_of(self._catalog.get(exchg, product))
            self._ticks[symbol] = ticks
        return ticks


def _check_flat_before_close(spec: StrategySpec, catalog: ProductCatalog) -> None:
    """
    設定的節要在商品的交易時段裡。給期貨商品（連續）時每天照換月排程換約、價格不復權，部位跨過換月就會拿舊合約的
    成本跟新合約比：收盤前平倉要涵蓋每一節，每天才會空手。
    """
    rule = getattr(spec.strategy, "flat_before_close", None)
    exchg, product, *_ = spec.code.split(".")
    product_spec = catalog.get(exchg, product)
    sections = {s.name for s in catalog.session_of(product_spec).sections}
    if rule is not None and rule.sections is not None and rule.sections - sections:
        unknown = sorted(rule.sections - sections)
        raise ValueError(f"{spec.name} 收盤前平倉的節 {unknown} 不在交易時段裡")
    continuous = spec.code == f"{exchg}.{product}" and product_spec.expiry
    every = rule is not None and all(rule.applies_to(n) for n in sections)
    if continuous and not every:
        raise ValueError(
            f"{spec.name} 的 {spec.code} 每天換約、不復權，收盤前平倉要涵蓋每一節 {sorted(sections)}"
        )


def _tag_of(order: Order, fill: OrderFilled) -> str:
    """成交的那張單的 tag。條件單看成交的買賣方向是哪一腳；同方向的好幾腳分不出來，取第一腳。"""
    for o in may_send(order):
        if o.side == fill.side:
            return o.tag
    return ""
