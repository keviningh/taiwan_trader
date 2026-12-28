"""
組裝：照帳戶的設定，把零件接成一個可以跑的 `Engine`。會換的零件（時鐘、行情來源、Gateway）只在 `build_*` 裡選，
策略端和啟動的順序每種模式都一樣。
"""

from datetime import date, timedelta
from pathlib import Path
from typing import NamedTuple

from common.calendar import TradingCalendar
from engine.client.client import Client, LogItem, StrategyConfig
from engine.client.market.inputs import TimeBars
from engine.client.rules.risk_rules import FlatAtExpiry
from engine.client.rules.strategy_rules import FlatBeforeClose
from engine.client.strategy.strategy_account import RoundTrip, StrategyAccount
from engine.gateway.simulation.sim_account import SimAccount
from engine.gateway.simulation.sim_gateway import SimGateway
from engine.messages.market import Status, Trade
from engine.reference.fees import FeePlans
from engine.runtime.clock import SimulatedClock
from engine.runtime.transport import LOG, Bus, status_topic, trade_topic
from engine.source.historical.historical_source import HistoricalSource
from engine.source.historical.trade_reader import HistoryBars, TradeReader


class AccountConfig(NamedTuple):
    """一個券商帳戶，和它跑的策略。每種模式給同一份。"""

    name: str
    fee_plan: str  # 照哪個收費方案（fee_plans.json）
    strategy: StrategyConfig


class RunResult(NamedTuple):
    account: StrategyAccount  # 跑完時的帳戶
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
        source: HistoricalSource,
        gateway: SimGateway,
        client: Client,
    ) -> None:
        self._clock = clock
        self._bus = bus
        self._source = source
        self._gateway = gateway
        self._client = client
        self._log: list[LogItem] = []
        bus.subscribe(LOG, self._log.append)

    def run(self) -> RunResult:
        # 啟動期補歷史接在這裡；還沒做，所以從第一天開始累積
        if missing := self._client.market.missing():
            print(f"還沒湊滿，累積夠了才開始問策略：{missing}")

        self._source.start(self._on_data)
        self._clock.run()
        return RunResult(self._client.account, self._log)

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
    _check_sections(account.strategy)
    _check_reader(account.strategy, reader)
    strategy = _with_expiry(account.strategy)
    instrument = strategy.instrument
    calendar = TradingCalendar.load(reference_path, instrument.spec.calendar_name)
    fees = FeePlans.load(reference_path).fees(account.fee_plan, instrument.spec)

    clock = SimulatedClock()
    bus = Bus(clock, latency)
    source = HistoricalSource(clock, instrument, reader, first_day, last_day, calendar)
    sim_account = SimAccount(
        account.name,
        strategy.initial_capital,
        [instrument],
        {instrument.symbol: fees},
    )
    gateway = SimGateway(clock, bus, [instrument], [sim_account], slippage_ticks)
    client = Client(clock, bus, account.name, strategy, fees)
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
