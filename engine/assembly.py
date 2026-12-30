"""
組裝：照設定把零件接成一個可以跑的 `Engine`。會換的零件（時鐘、行情來源、Gateway）只在 `build_*` 裡選，
策略端和啟動的順序每種模式都一樣。
"""

from datetime import date, timedelta
from typing import NamedTuple

from engine.account import Account, RoundTrip
from engine.client.client import (
    AccountConfig,
    Client,
    LogItem,
    StrategyConfig,
    TradeIssue,
)
from engine.client.rules.risk_rules import FlatAtExpiry
from engine.client.rules.rule import Rule
from engine.client.rules.strategy_rules import FlatBeforeClose
from engine.client.strategy import Strategy
from engine.data_series.inputs import TimeBars
from engine.gateway.sim_gateway import SimGateway
from engine.messages.market import Status, Trade
from engine.reference.instrument import Instrument
from engine.runtime.clock import SimulatedClock
from engine.runtime.transport import LOG, STATUS, TRADE, Bus
from engine.source.history_loader import HistoryLoader
from engine.source.market_cleaner import MarketCleaner
from engine.source.replay.replay_source import ReplaySource
from engine.source.replay.trade_reader import BarReader, TradeReader


class BacktestConfig(NamedTuple):
    """只有回測才有的設定：播哪些資料、成交怎麼假設。"""

    reader: TradeReader  # 播放的成交從哪讀
    history: HistoryLoader  # 開始之前的 K 從哪拿
    first_day: date  # 交易日，兩端都含
    last_day: date
    slippage_ticks: int  # 市價單往不利的方向滑幾跳
    latency: timedelta  # 跟 Gateway 往來的單程延遲


class RunResult(NamedTuple):
    account: Account  # 跑完時的帳戶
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
        source: ReplaySource,
        gateway: SimGateway,
        client: Client,
    ) -> None:
        self._clock = clock
        self._bus = bus
        self._source = source
        self._cleaner = MarketCleaner()
        self._gateway = gateway
        self._client = client
        self._log: list[LogItem] = []
        bus.subscribe(LOG, self._log.append)

    def run(self) -> RunResult:
        if missing := self._client.market.missing():
            print(
                f"still short of data, the strategy is asked once it is full: {missing}"
            )

        self._source.start(self._on_data)
        self._clock.run()
        return RunResult(self._client.account, self._log)

    def _on_data(self, item: Status | Trade) -> None:
        """行情先整理過；整理好的每一則先給 Gateway，再上匯流排給策略端。"""
        items, dropped = self._cleaner.clean(item)
        if dropped:
            self._bus.publish(LOG, TradeIssue(item, dropped))
        for x in items:
            self._gateway.on_data(x)
            self._bus.publish(TRADE if isinstance(x, Trade) else STATUS, x)


def build_backtest(
    instrument: Instrument,
    account: AccountConfig,
    strategy: StrategyConfig,
    risk_rules: list[Rule],
    backtest: BacktestConfig,
) -> Engine:
    """會到期的合約，`risk_rules` 之外再自動加上到期前平倉。"""
    _check_sections(instrument, [*strategy.rules, *risk_rules])
    _check_reader(strategy.strategy, backtest.reader)

    clock = SimulatedClock()
    bus = Bus(clock, backtest.latency)
    source = ReplaySource(
        clock, instrument, backtest.reader, backtest.first_day, backtest.last_day
    )
    # 券商那邊的帳；`Client` 自己另外有一個
    broker_account = Account(account.initial_capital, instrument, account.fees)
    gateway = SimGateway(
        clock, bus, instrument, broker_account, backtest.slippage_ticks
    )
    risk_rules = [*risk_rules, *_expiry_rules(instrument)]
    client = Client(clock, bus, instrument, account, strategy, risk_rules)

    history = backtest.history.fetch(
        instrument, client.market.required(), before=backtest.first_day
    )
    for name, bars in history.items():
        client.market.load(name, bars)
    return Engine(clock, bus, source, gateway, client)


def _expiry_rules(instrument: Instrument) -> list[Rule]:
    """到期前一定平倉，不靠使用的人記得；不會到期的合約沒有。"""
    if instrument.expires_at is None:
        return []
    return [
        FlatAtExpiry(
            no_new_within=timedelta(minutes=15),
            flatten_within=timedelta(minutes=5),
            expires_at=instrument.expires_at,
        )
    ]


# ---- 開跑前的檢查：設定對不上就報錯，不然會安靜地跑出錯的結果 ----


def _check_sections(instrument: Instrument, rules: list[Rule]) -> None:
    """規則套用的節，這個商品要有。"""
    sections = {s.name for s in instrument.spec.session.sections}
    for rule in rules:
        if isinstance(rule, FlatBeforeClose) and not rule.sections <= sections:
            raise ValueError(
                f"rule applies to {sorted(rule.sections)}, "
                f"but {instrument.symbol} only has {sorted(sections)}"
            )


def _check_reader(strategy: Strategy, reader: TradeReader) -> None:
    """資料合得出策略要的 K。"""
    if not (isinstance(reader, BarReader) and reader.period == "d"):
        return
    for name, spec in strategy.inputs.items():
        if isinstance(spec, TimeBars) and spec.period != "day":
            raise ValueError(f"cannot build {name} ({spec.period}) from daily bars")
