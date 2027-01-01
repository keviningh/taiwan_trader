"""
組裝回測：檢查設定、選回測的零件（模擬時鐘、播放、模擬 Gateway），補開始之前的 K，接成 `Engine`。
"""

from datetime import date, timedelta
from pathlib import Path
from typing import NamedTuple

from engine.account import Account
from engine.assembly.engine import Engine
from engine.client.client import AccountConfig, Client
from engine.client.rules.before_close import FlatBeforeClose
from engine.client.rules.position import MarginRule
from engine.client.rules.rule import Rule
from engine.client.strategy import Strategy
from engine.data_series.inputs import TimeBars
from engine.gateway.sim_gateway import SimGateway
from engine.recorder import Recorder
from engine.reference.instrument import Instrument
from engine.runtime.clock import SimulatedClock
from engine.runtime.transport import Bus
from engine.source.history_loader import HistoryLoader
from engine.source.replay.replay_source import ReplaySource
from engine.source.replay.trade_reader import BarReader, TickReader, TradeReader


class BacktestConfig(NamedTuple):
    """只有回測才有的設定：播哪些資料、成交怎麼假設。"""

    reader: TradeReader  # 播放的成交從哪讀
    history: HistoryLoader  # 開始之前的 K 從哪拿
    first_day: date | None  # 交易日，兩端都含；None 是有資料的第一天、最後一天
    last_day: date | None
    slippage_ticks: int  # 市價單往不利的方向滑幾跳
    latency: timedelta  # 跟 Gateway 往來的單程延遲；讀 K 棒時一定是 0


def build_backtest(
    instrument: Instrument,
    account: AccountConfig,
    strategy: Strategy,
    risk_rules: list[Rule],
    backtest: BacktestConfig,
    output: Path | None,
) -> Engine:
    """`output` 是紀錄寫到哪個資料夾，要是新的；None 是不寫檔。"""
    _check_rules(instrument, [*strategy.rules, *risk_rules])
    _check_reader(strategy, backtest.reader)
    _check_latency(backtest)
    first_day, last_day = _days(instrument, backtest)

    clock = SimulatedClock()
    bus = Bus(clock, backtest.latency)
    source = ReplaySource(clock, instrument, backtest.reader, first_day, last_day)
    # 券商那邊的帳；`Client` 自己另外有一個
    broker_account = Account(account.initial_capital, instrument, account.fees)
    gateway = SimGateway(
        clock,
        bus,
        instrument,
        broker_account,
        backtest.slippage_ticks,
        trades_from_bars=isinstance(backtest.reader, BarReader),
    )
    client = Client(clock, bus, instrument, account, strategy, risk_rules)

    history = backtest.history.fetch(
        instrument, client.market.required(), before=first_day
    )
    for name, bars in history.items():
        client.market.load(name, bars)
    if output is not None:
        Recorder(bus, output)  # 訂閱之後由匯流排留著
    return Engine(clock, bus, source, gateway, client)


def _days(instrument: Instrument, backtest: BacktestConfig) -> tuple[date, date]:
    """
    從哪個交易日播到哪個交易日：填的縮到有資料的範圍，少跑了交易日就提醒；沒填的是有資料的第一天、最後一天。
    中間缺的天，逐筆是缺檔，報錯；K 棒分不出是缺資料還是停牌，照跑。
    """
    symbol, reader = instrument.symbol, backtest.reader
    available = reader.days(symbol)
    if not available:
        raise ValueError(f"no data for {symbol}, run market_updater first")
    start, end = available[0], available[-1]
    first_day, last_day = backtest.first_day or start, backtest.last_day or end
    asked = instrument.calendar.trading_days(first_day, last_day)
    days = [day for day in asked if start <= day <= end]
    if not days:
        raise ValueError(
            f"{symbol} has no trading day with data from {first_day} to {last_day}; "
            f"data covers {start} to {end}"
        )
    if isinstance(reader, TickReader):
        if missing := [str(day) for day in days if day not in available]:
            raise ValueError(
                f"{symbol} has no ticks for {len(missing)} trading days, "
                f"from {missing[0]} to {missing[-1]}"
            )
    if len(days) < len(asked):
        print(f"{symbol}: data covers {start} to {end}, run {days[0]} to {days[-1]}")
    return days[0], days[-1]


# ---- 開跑前的檢查：設定對不上就報錯，不然會安靜地跑出錯的結果 ----


def _check_rules(instrument: Instrument, rules: list[Rule]) -> None:
    """規則用到的東西，這個商品要有：套用的節、保證金。"""
    sections = {s.name for s in instrument.spec.session.sections}
    for rule in rules:
        if isinstance(rule, FlatBeforeClose) and not rule.sections <= sections:
            raise ValueError(
                f"rule applies to {sorted(rule.sections)}, "
                f"but {instrument.symbol} only has {sorted(sections)}"
            )
        if isinstance(rule, MarginRule) and instrument.spec.initial_margin is None:
            raise ValueError(f"MarginRule needs margin, {instrument.symbol} has none")


def _check_reader(strategy: Strategy, reader: TradeReader) -> None:
    """資料合得出策略要的 K。"""
    if not (isinstance(reader, BarReader) and reader.period == "d"):
        return
    for name, spec in strategy.inputs.items():
        if isinstance(spec, TimeBars) and spec.period != "day":
            raise ValueError(f"cannot build {name} ({spec.period}) from daily bars")


def _check_latency(backtest: BacktestConfig) -> None:
    """K 棒拆出來的成交，時間是假的：加了延遲，K 棒裡觸發的單會晚一根才成交。"""
    if isinstance(backtest.reader, BarReader) and backtest.latency:
        raise ValueError(
            f"latency must be 0 when trades come from bars, got {backtest.latency}"
        )
