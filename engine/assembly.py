"""
組裝：照帳戶的設定，把零件接成一個可以跑的 `Engine`。會換的零件（時鐘、行情來源、Gateway）只在 `build_*` 裡選，
策略端和啟動的順序每種模式都一樣。
"""

from datetime import date, timedelta
from pathlib import Path
from typing import NamedTuple

from common.calendar import TradingCalendar
from engine.client.client import Client, LogEntry
from engine.client.market.inputs import TimeBars
from engine.client.rules.risk_rules import FlatAtExpiry
from engine.client.rules.strategy_rules import FlatBeforeClose
from engine.client.strategy.strategy_account import RoundTrip, StrategyAccount
from engine.client.strategy.strategy_runner import StrategyConfig
from engine.gateway.simulation.sim_account import SimAccount
from engine.gateway.simulation.sim_gateway import SimGateway
from engine.messages.market import Status, Trade
from engine.reference.fees import FeePlans
from engine.runtime.clock import SimulatedClock
from engine.runtime.transport import LOG, Bus, status_topic, trade_topic
from engine.source.historical.historical_source import (
    Feed,
    HistoricalSource,
    TradeReader,
)
from engine.source.historical.history_bars import HistoryBars


class AccountConfig(NamedTuple):
    """一個券商帳戶，和在裡面跑的策略。每種模式給同一份。"""

    name: str
    fee_plan: str  # 照哪個收費方案（fee_plans.json）
    strategies: list[StrategyConfig]  # 每支的 `initial_capital` 是這個帳戶分給它的


class RunResult(NamedTuple):
    accounts: dict[str, StrategyAccount]  # 策略名字 -> 跑完時的帳戶
    log: list[LogEntry]

    def round_trips(self, strategy: str) -> list[RoundTrip]:
        """這支策略的每一趟來回，照平倉先後。"""
        return [
            e.item
            for e in self.log
            if e.strategy == strategy and isinstance(e.item, RoundTrip)
        ]


class Engine:
    """接好的零件，和啟動的順序。"""

    def __init__(
        self,
        clock: SimulatedClock,
        bus: Bus,
        source: HistoricalSource,
        gateway: SimGateway,
        client: Client,
    ) -> None:
        self._clock = clock
        self._bus = bus
        self._source = source
        self._gateway = gateway
        self._client = client
        self._log: list[LogEntry] = []
        bus.subscribe(LOG, self._log.append)

    def run(self) -> RunResult:
        # 啟動期補歷史接在這裡；還沒做，所以每支策略都從第一天開始累積
        for name, market in self._client.markets.items():
            if missing := market.missing():
                print(f"{name}：還沒湊滿，累積夠了才開始問策略 {missing}")

        self._source.start(self._on_data)
        self._clock.run()
        accounts = {name: r.account for name, r in self._client.runners.items()}
        return RunResult(accounts, self._log)

    def _on_data(self, item: Status | Trade) -> None:
        """每一筆行情先給 Gateway，再上匯流排給策略端。"""
        self._gateway.on_data(item)
        topic = trade_topic if isinstance(item, Trade) else status_topic
        self._bus.publish(topic(item.symbol), item)


def build_backtest(
    account: AccountConfig,
    first_day: date,
    last_day: date,
    reader: TradeReader,
    reference_path: Path,
    slippage_ticks: int,
    latency: timedelta,
) -> Engine:
    """
    回測。`first_day`、`last_day` 是交易日（含），`reader` 決定成交從哪讀。
    `slippage_ticks`：市價單往不利的方向滑幾跳；`latency`：跟 Gateway 往來的單程延遲。
    """
    if not account.strategies:
        raise ValueError(f"帳戶 {account.name} 裡沒有策略")
    for c in account.strategies:
        _check_sections(c)
        _check_reader(c, reader)
    strategies = [_with_expiry(c) for c in account.strategies]
    instruments = {c.instrument.symbol: c.instrument for c in strategies}
    calendar_names = {i.spec.calendar_name for i in instruments.values()}
    if len(calendar_names) != 1:
        raise ValueError(f"一次只能跑同一份日曆的商品：{calendar_names}")
    calendar = TradingCalendar.load(reference_path, calendar_names.pop())
    fee_plans = FeePlans.load(reference_path)
    fees = {
        symbol: fee_plans.fees(account.fee_plan, i.spec)
        for symbol, i in instruments.items()
    }

    clock = SimulatedClock()
    bus = Bus(clock, latency)
    feeds = [Feed(i, reader) for i in instruments.values()]
    source = HistoricalSource(clock, feeds, first_day, last_day, calendar)
    capital = sum(c.initial_capital for c in strategies)  # 分出去的總和
    sim_account = SimAccount(account.name, capital, list(instruments.values()), fees)
    gateway = SimGateway(
        clock, bus, list(instruments.values()), [sim_account], slippage_ticks
    )
    client = Client(clock, bus, account.name, strategies, fees)
    return Engine(clock, bus, source, gateway, client)


# ---- 開跑前的檢查：設定對不上就報錯，不然會安靜地跑出錯的結果 ----


def _check_sections(config: StrategyConfig) -> None:
    """規則套用的節，這個商品要有。"""
    sections = {s.name for s in config.instrument.spec.session.sections}
    for rule in [*config.strategy_rules, *config.risk_rules]:
        if isinstance(rule, FlatBeforeClose) and not rule.sections <= sections:
            raise ValueError(
                f"{config.name}：規則套用在 {sorted(rule.sections)}，"
                f"{config.instrument.symbol} 只有 {sorted(sections)}"
            )


def _check_reader(config: StrategyConfig, reader: TradeReader) -> None:
    """資料合得出策略要的 K。"""
    if not (isinstance(reader, HistoryBars) and reader.period == "d"):
        return
    for name, spec in config.strategy.inputs.items():
        if isinstance(spec, TimeBars) and spec.period != "day":
            raise ValueError(
                f"{config.name}：資料只有日 K，合不出 {name}（{spec.period}）"
            )


def _with_expiry(config: StrategyConfig) -> StrategyConfig:
    """會到期的合約，自動加上到期前平倉，不靠策略記得。"""
    expires_at = config.instrument.expires_at
    if expires_at is None:
        return config
    rule = FlatAtExpiry(
        no_new_within=timedelta(minutes=15),
        flatten_within=timedelta(minutes=5),
        expires_at=expires_at,
    )
    return config._replace(risk_rules=[*config.risk_rules, rule])
