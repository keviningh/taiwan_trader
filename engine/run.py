"""
組裝：回測怎麼接。只有這裡認得全部的層。

    資料源 ──> 交易所 ═ 交易所那一側的匯流排 ═ 券商 ═ 客戶那一側的匯流排 ═ 策略端

成交假設（滑價、口數上限、延遲）沒有預設，呼叫端明確寫。
"""

import math
from datetime import date, time, timedelta

from common.calendar import TradingCalendar
from common.products import ProductCatalog
from common.rollover import RolloverSchedule
from engine.broker.account import AccountSpec
from engine.broker.broker import Broker
from engine.client.client import Client, StrategySpec
from engine.client.market_data import Period
from engine.clock import SimulatedClock
from engine.exchange.exchange import Exchange
from engine.fees import FeePlans
from engine.source.historical import Feed, HistoricalSource, TradeReader
from engine.transport import Bus


class Backtest:
    def __init__(
        self,
        *,
        strategies: list[StrategySpec],
        reader: TradeReader,
        first_day: date,
        last_day: date,
        account: AccountSpec,
        catalog: ProductCatalog,
        calendar: TradingCalendar,
        schedules: dict[str, RolloverSchedule],
        fee_plans: FeePlans,
        slippage_ticks: int,
        max_qty: int | None,
        exchange_latency: timedelta,
        client_latency: timedelta,
    ) -> None:
        """
        `first_day` ~ `last_day` 是交易區間（交易日，含）；資料源從暖身需要的天數之前開始播。
        `exchange_latency` 是券商 ↔ 交易所，`client_latency` 是策略端 ↔ 券商。
        """
        self.clock = clock = SimulatedClock()
        exchange_bus = Bus(clock, exchange_latency)
        client_bus = Bus(clock, client_latency)

        codes = list(dict.fromkeys(s.code for s in strategies))
        start = first_day
        for _ in range(max(_warmup_days(s, catalog) for s in strategies)):
            start = calendar.previous_trading_day(start)
        self.source = HistoricalSource(
            clock,
            [Feed(c, reader) for c in codes],
            start,
            last_day,
            catalog,
            calendar,
            schedules,
        )
        self.exchange = Exchange(clock, exchange_bus, catalog, slippage_ticks, max_qty)
        self.broker = Broker(
            clock, exchange_bus, client_bus, catalog, fee_plans, [account], max_qty
        )
        self.client = Client(
            clock,
            client_bus,
            catalog,
            schedules,
            fee_plans,
            account.name,
            account.fee_plan,
            strategies,
            first_day,
        )

    def run(self) -> None:
        self.source.start(self.exchange.on_data)
        self.clock.run()


def _warmup_days(spec: StrategySpec, catalog: ProductCatalog) -> int:
    """
    暖身要往前播幾個交易日：每個週期湊滿根數要幾天，取最多的，再多一天。日 K 一根一天；mN 照一天的交易分鐘數換算、
    無條件進位。
    """
    exchg, product, *_ = spec.code.split(".")
    session = catalog.session_of(catalog.get(exchg, product))
    day_minutes = sum(_minutes(s.open, s.close) for s in session.sections)
    need = 1
    for period, count in spec.strategy.subscriptions:
        p = Period.parse(period)
        days = (
            count if p.minutes is None else math.ceil(count * p.minutes / day_minutes)
        )
        need = max(need, days)
    return need + 1


def _minutes(start: time, end: time) -> int:
    """一節有幾分鐘；跨夜的那節跨過午夜。"""
    m = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
    return m if m > 0 else m + 24 * 60
