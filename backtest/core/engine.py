"""
回測引擎：時鐘推進、收 bar、決策，經券商撮合、記帳。
"""

import math
from datetime import date, datetime, time, timedelta
from typing import NamedTuple

from core.account import Account, Trade
from core.execution.client_order import Blocked, ClientOrder, Halt
from core.execution.messages import ReportType
from core.execution.order_manager import OrderManager
from core.execution.risk_manager import RiskManager
from core.instrument import Instrument, Session
from core.market.data import MarketData, Subscription
from core.market.history import MarketHistory
from core.sim.broker import SimBroker
from model.market import Bar, Period, PriceRange, Tick


class EquityPoint(NamedTuple):
    dt: datetime  # bar 的掛鐘時間
    trading_date: date  # 所屬交易日（夜盤會歸到隔一個開盤日，見 trading_date）
    realized: float  # 累計已實現「毛」損益
    unrealized: float  # 當下未實現
    fee: float  # 累計總費用 = commission + tax
    equity: float  # = initial_capital + realized + unrealized - fee
    commission: float = 0.0
    tax: float = 0.0


class BacktestResult(NamedTuple):
    initial_capital: float
    trades: list[Trade]
    equity_curve: list[EquityPoint]
    orders: list[ClientOrder]  # 送出過的每一張，含被拒的
    blocked: list[Blocked]  # 客戶端擋下、沒送出的
    halts: list[Halt]  # 停機的期間：期間內不叫策略

    @property
    def start(self) -> datetime | None:
        """實際跑到的第一分鐘（交易區間沒設時就是資料的開頭）。沒有資料是 None。"""
        return self.equity_curve[0].dt if self.equity_curve else None

    @property
    def end(self) -> datetime | None:
        """實際跑到的最後一分鐘（權益記在分鐘標籤上：收盤那一刻算進 13:44）。"""
        return self.equity_curve[-1].dt if self.equity_curve else None


class BacktestEngine:
    def __init__(
        self,
        history: MarketHistory,
        account: Account,
        *,
        broker: SimBroker,
        risk: RiskManager,
    ) -> None:
        """
        客戶端 / 券商 / 交易所三層各是一個物件（決策 #27），引擎只推進時鐘、驅動策略。
        引擎只跟券商說話，交易所裝在券商裡。成交假設一律由呼叫端明確給。
        """
        self._history = history
        self._account = account
        self._broker = broker
        _check_flat_before_close(risk, history.period, history.instrument.session)
        _check_flat_every_day(risk, history.instrument)
        self._oms = OrderManager(account, instrument=history.instrument, risk=risk)

        # 沒設就是整份資料（set_trading_range 才會限縮）
        self._trade_start = datetime.min
        self._trade_end = datetime.max
        self._instrument = history.instrument
        self._market = MarketData(
            self._history.period,
            section_at=self._instrument.section_at,
            day_end=self._instrument.day_end,
        )
        self._strategy = None
        self._equity_curve: list[EquityPoint] = []

    def set_trading_range(self, first: date, last: date) -> None:
        """
        交易區間用交易日，兩端都**包含**：取 `first` ~ `last` 裡的交易日，從第一個的開盤（夜盤開在前一個交易日）到
        最後一個的收盤 —— 寫到週末、假日就往內找，結果不會超出寫的範圍；一天交易日都沒有就報錯。
        資料不從頭讀，從第一天往前暖身需要的天數開始（照策略的訂閱算，見 `_warmup_days`）。資料不夠早時，
        策略暖身完才開始交易。
        """
        inst = self._instrument
        days = inst.calendar.trading_days(first, last)
        if not days:
            raise ValueError(f"{first} ~ {last} 之間沒有交易日")
        self._trade_start = inst.day_start(days[0])
        # 決策與權益看分鐘標籤：收盤那一刻算進最後一分鐘
        self._trade_end = inst.day_end(days[-1]) - timedelta(minutes=1)

    def set_strategy(self, strategy) -> None:
        """
        接上策略，並依它宣告的訂閱建好 `MarketData`。
        """
        self._strategy = strategy
        self._market.add(strategy.subscriptions)
        self._market.seal()

    def run(self) -> None:
        """
        主迴圈：每根 bar 先試撮上一根掛出的委託，再問策略這根想掛什麼，最後記錄權益。
        """

        if self._strategy is None:
            raise ValueError("還沒 set_strategy")

        sample: tuple[datetime, EquityPoint] | None = None  # 這一分鐘目前最後的狀態
        prices: PriceRange | None = None  # 上一筆處理完的價格，給風控；第一筆之前沒有

        # 有設交易區間：從第一天往前推暖身需要的天數開始讀；沒設就從頭讀。資料不夠早時，策略暖身完才開始交易
        since = None
        if self._trade_start != datetime.min:
            days = _warmup_days(self._strategy.subscriptions, self._instrument.session)
            # 不能用 .date()：夜盤開在前一天，換回交易日才是第一天
            since = self._instrument.trading_date(self._trade_start)
            for _ in range(days):
                since = self._instrument.calendar.previous_trading_day(since)
        for item in self._history.stream(since=since):
            # 這一筆屬於哪一分鐘（收盤那一刻算該節最後一分鐘，決策 #20）—— 交易區間的兩端
            # 都看分鐘標籤，m1 與 tick 兩種 base 才一致
            minute = item.dt.replace(second=0, microsecond=0)
            section = self._instrument.section_at(item.dt)
            if section is not None and item.dt == section.close:
                minute -= timedelta(minutes=1)
            if minute > self._trade_end:
                break

            # 時鐘：這一筆之前，時間已經走過哪些 bar 的終點 —— 在那個時刻收掉、決策，
            # 不等這一筆（跟實盤的彙總器看時鐘一樣）。嚴格小於：剛好在終點的那一筆
            # 可能是收盤那一刻，要先併進去
            while (
                deadline := self._market.next_deadline
            ) is not None and deadline < item.dt:
                if (closed := self._market.advance(deadline)) is not None:
                    self._decide(closed, prices)

            # 風控跟著資料的時間軸：每一筆都看一次收盤前的規則，不等策略決策。
            # 第一筆之前沒有處理完的價格，也還沒有部位和單，不用看
            if prices is not None:
                self._broker.submit(self._oms.on_clock(item.dt, prices=prices))
            for report in self._broker.step(item):
                self._oms.on_report(report)
                if report.kind is ReportType.FILLED:
                    self._account.apply_fill(
                        item.dt,
                        report.price,
                        report.order.signed_qty,
                        notional_price=report.notional_price,
                        tag=report.order.tag,
                        order_id=report.order_id,
                    )

            prices = _price_range(item)
            if (closed := self._market.push(item)) is not None:
                self._decide(closed, prices)

            # Equity：每分鐘一筆，取那一分鐘最後的狀態 —— m1 / 日線每根本來就佔一分鐘，
            # tick base 才會壓縮
            if minute >= self._trade_start:
                if sample is not None and sample[0] != minute:
                    self._equity_curve.append(sample[1])
                sample = (minute, self._equity_point(minute, item))
        if sample is not None:
            self._equity_curve.append(sample[1])

    def _decide(self, bar: Bar, prices: PriceRange | None) -> None:
        """
        main 剛收掉 `bar`：問策略，委託的時間是那根的終點。`prices` 是決策前最後處理完的那一筆 ——
        有 bar 收掉就一定處理過資料。
        """
        assert prices is not None
        # 還沒暖身完、或停機（資料與權益照走）：不問策略
        if not self._market.warm or self._oms.halted:
            return

        orders = self._strategy.decide(self._market, self._account)
        # 只用 START 之後開始的 bar 做決策：看那根的標籤，不是觸發它交付的那一筆的時間
        if bar.dt >= self._trade_start:
            self._broker.submit(self._oms.reconcile(orders, bar.end_dt, prices=prices))

    def _equity_point(self, minute: datetime, item: Bar | Tick) -> EquityPoint:
        mark = item.close if isinstance(item, Bar) else item.price
        acc = self._account
        return EquityPoint(
            minute,
            item.trading_date,
            acc.realized,
            acc.unrealized(mark),
            acc.fee,
            acc.equity(mark),
            acc.commission,
            acc.tax,
        )

    def results(self) -> BacktestResult:
        return BacktestResult(
            initial_capital=self._account.initial_capital,
            trades=self._account.trades,
            equity_curve=self._equity_curve,
            orders=list(self._oms.orders.values()),
            blocked=self._oms.blocked,
            halts=self._oms.halts,
        )


def _check_flat_before_close(risk: RiskManager, base: Period, session: Session) -> None:
    """
    套用的節要在這個商品的交易時段裡。收盤前平倉至少要留兩根 base：先撤在外的單、下一根才送平倉單，
    那一根以開盤成交。只看 base，不看 main（`on_clock` 每一筆都跑）。tick 沒有長度，任何正值都行；
    日線 base 沒有收盤前的那幾分鐘。
    """
    rule = risk.flat_before_close
    if rule is None:
        return
    unknown = rule.sections - {name for name, _, _ in session.sections}
    if unknown:
        raise ValueError(
            f"收盤前平倉的節 {sorted(unknown)} 不在交易時段 {session.name} 裡"
        )
    if base.kind == "tick":
        return
    if base.minutes is None:
        raise ValueError(f"收盤前平倉要分鐘或 tick 的 base，收到 {base.label}")
    if rule.flatten_within < timedelta(minutes=2 * base.minutes):
        raise ValueError(
            f"flatten_within={rule.flatten_within} 短於兩根 {base.label}，"
            "平倉單來不及在收盤前成交"
        )


def _check_flat_every_day(risk: RiskManager, instrument: Instrument) -> None:
    """
    RAW 每天照換月排程換約、價格不復權：部位跨過換月就會拿舊合約的成本去跟新合約的價格比。收盤前平倉要涵蓋
    每一節，每天才會空手。
    """
    if not instrument.is_continuous or instrument.is_adjusted:
        return
    sections = {name for name, _, _ in instrument.session.sections}
    rule = risk.flat_before_close
    if rule is None or rule.sections != sections:
        raise ValueError(
            f"{instrument.code} 每天換約、不復權，收盤前平倉要涵蓋每一節 {sorted(sections)}，每天才會空手"
        )


def _warmup_days(subscriptions: list[Subscription], session: Session) -> int:
    """
    暖身要往前讀幾個交易日：每個訂閱湊滿 `count` 根要幾天，取最多的，再多留一天。日線一根一天；分鐘線照一天的
    交易分鐘數換算、無條件進位（台指期一天 1140 分鐘）；tick 與量別沒有固定長度，當一天算 —— 不夠的話開始交易時報錯。
    """
    day_minutes = sum(
        _section_minutes(start, end) for _, start, end in session.sections
    )
    need = 1
    for sub in subscriptions:
        spec = sub.spec
        if isinstance(spec, Period) and spec.kind == "day":
            need = max(need, sub.count)
        elif isinstance(spec, Period) and spec.kind == "minute":
            need = max(need, math.ceil(sub.count * spec.minutes / day_minutes))
    return need + 1


def _section_minutes(start: time, end: time) -> int:
    """一節有幾分鐘：跨夜的那節（end < start）跨過午夜，一整天的一節（start == end）是 24 小時。"""
    minutes = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
    return minutes if minutes > 0 else minutes + 24 * 60


def _price_range(item: Bar | Tick) -> PriceRange:
    if isinstance(item, Bar):
        return PriceRange(item.low, item.high, item.close)
    return PriceRange(item.price, item.price, item.price)
