"""組裝回測：設定對不上就報錯，日期縮到有資料的範圍。"""

from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from engine.assembly.backtest import BacktestConfig, build_backtest
from engine.client.client import AccountConfig
from engine.client.rules.before_close import FlatBeforeClose
from engine.client.rules.position import MarginRule, MaxPosition
from engine.client.rules.rule import Rule
from engine.client.strategy import Strategy
from engine.data_series.inputs import TimeBars, VolumeBars
from engine.messages.market import Trade
from engine.reference.fees import Commission, Fees
from engine.reference.instrument import Instrument
from engine.source.history_loader import HistoryLoader
from engine.source.replay.trade_reader import BarReader, TickReader, TradeReader
from tests.engine.samples import STOCK, TX, GivenTrades

NO_LATENCY = timedelta(0)
JUL_8, JUL_9, JUL_13 = date(2026, 7, 8), date(2026, 7, 9), date(2026, 7, 13)


class Asked(Strategy):
    """不下單，記下哪些交易日問過它。"""

    def __init__(self, main: TimeBars | VolumeBars) -> None:
        self.inputs = {"main": main}
        self.main = "main"
        self.days: list[date] = []

    def decide(self, market, account):
        self.days.append(market.series("main")[-1].trading_date)
        return []


def build(
    instrument: Instrument,
    reader: TradeReader,
    strategy: Strategy,
    risk_rules: list[Rule],
    days: tuple[date | None, date | None],
    latency: timedelta,
    storage: Path,
    output: Path | None,
):
    fees = Fees(Commission(50, by_volume=True), instrument.spec)
    first_day, last_day = days
    backtest = BacktestConfig(
        reader,
        HistoryLoader(storage),
        first_day,
        last_day,
        slippage_ticks=0,
        latency=latency,
    )
    return build_backtest(
        instrument,
        AccountConfig(1_000_000, fees),
        strategy,
        risk_rules,
        backtest,
        output,
    )


def trade_on(day: date) -> Trade:
    dt = datetime(day.year, day.month, day.day, 9)
    return Trade(dt, TX.symbol, day, 20_000, volume=1)


# ---- 設定對不上 ----

FLAT_AT_NIGHT = FlatBeforeClose(
    no_new_within=timedelta(minutes=15),
    flatten_within=timedelta(minutes=5),
    sections=frozenset({"night"}),
)
MARGIN = MarginRule(no_new_ratio=1.0, flatten_ratio=0.25)


@pytest.mark.parametrize(
    "rule, message",
    [(FLAT_AT_NIGHT, "only has"), (MARGIN, "MarginRule needs margin")],
)
def test_rules_the_product_cannot_follow(storage, rule, message):
    strategy = Asked(TimeBars("day", count=1))
    reader = GivenTrades([trade_on(JUL_8)])
    with pytest.raises(ValueError, match=message):
        build(
            STOCK,
            reader,
            strategy,
            [rule],
            (None, None),
            NO_LATENCY,
            storage,
            output=None,
        )
    strategy.rules = (rule,)  # 寫在策略裡的也要檢查
    with pytest.raises(ValueError, match=message):
        build(
            STOCK, reader, strategy, [], (None, None), NO_LATENCY, storage, output=None
        )


def test_minute_bars_cannot_come_from_daily_bars(storage):
    reader = BarReader(storage / "csv", "d")
    strategy = Asked(TimeBars("m5", count=1))
    with pytest.raises(ValueError, match=r"cannot build main \(m5\) from daily bars"):
        build(TX, reader, strategy, [], (None, None), NO_LATENCY, storage, output=None)


def test_latency_needs_real_trades(storage):
    reader = BarReader(storage / "csv", "m1")
    strategy = Asked(TimeBars("m5", count=1))
    second = timedelta(seconds=1)
    with pytest.raises(ValueError, match="latency must be 0"):
        build(TX, reader, strategy, [], (None, None), second, storage, output=None)


def test_rules_that_fit_the_product(storage):
    reader = GivenTrades([trade_on(JUL_8)])
    strategy = Asked(TimeBars("day", count=1))
    rules = [FLAT_AT_NIGHT, MARGIN]
    build(TX, reader, strategy, rules, (None, None), NO_LATENCY, storage, output=None)
    rules = [MaxPosition(max_position=1000)]
    build(
        STOCK, reader, strategy, rules, (None, None), NO_LATENCY, storage, output=None
    )


# ---- 跑哪幾天 ----


@pytest.mark.parametrize(
    "asked, ran, notice",
    [
        ((None, None), [JUL_8, JUL_9, JUL_13], False),
        ((JUL_9, JUL_9), [JUL_9], False),
        ((JUL_9, date(2026, 7, 12)), [JUL_9], False),  # 10 號停市、11 和 12 是週末
        ((date(2026, 7, 7), JUL_8), [JUL_8], True),
        ((JUL_13, date(2026, 7, 14)), [JUL_13], True),
    ],
)
def test_days_are_cut_to_the_data_with_a_notice(storage, capsys, asked, ran, notice):
    reader = GivenTrades([trade_on(d) for d in (JUL_8, JUL_9, JUL_13)])
    strategy = Asked(TimeBars("day", count=1))
    build(TX, reader, strategy, [], asked, NO_LATENCY, storage, output=None).run()
    assert strategy.days == ran
    assert ("data covers" in capsys.readouterr().out) is notice


@pytest.mark.parametrize(
    "trades, days, message",
    [
        ([], (None, None), "no data for TAIFEX.TX.202608"),
        ([trade_on(JUL_8)], (JUL_9, JUL_13), "no trading day with data"),
        ([trade_on(JUL_8)], (JUL_9, JUL_8), "no trading day with data"),
    ],
)
def test_no_day_to_run_raises(storage, trades, days, message):
    strategy = Asked(TimeBars("day", count=1))
    with pytest.raises(ValueError, match=message):
        build(
            TX,
            GivenTrades(trades),
            strategy,
            [],
            days,
            NO_LATENCY,
            storage,
            output=None,
        )


def test_missing_tick_day_in_the_middle_raises(storage):
    folder = storage / "bin" / "ticks" / TX.symbol
    folder.mkdir(parents=True)
    for day in ("20260708", "20260713"):  # 檔名有日期就夠了，這裡不會讀內容
        (folder / f"{TX.symbol}_tick_{day}.dsb").touch()
    reader = TickReader(storage / "bin" / "ticks")
    strategy = Asked(TimeBars("day", count=1))
    with pytest.raises(
        ValueError, match="no ticks for 1 trading days, from 2026-07-09"
    ):
        build(TX, reader, strategy, [], (None, None), NO_LATENCY, storage, output=None)


def test_strategy_waits_until_it_has_enough_bars(storage, capsys):
    reader = GivenTrades([trade_on(d) for d in (JUL_8, JUL_9, JUL_13)])
    strategy = Asked(TimeBars("day", count=3))
    build(
        TX, reader, strategy, [], (None, None), NO_LATENCY, storage, output=None
    ).run()
    assert strategy.days == [JUL_13]
    assert "still short of data" in capsys.readouterr().out


def test_bars_before_the_start_are_ready_on_the_first_day(storage):
    """日 K 檔有 8、9、13 號，從 13 號跑：前兩天的先放進去，第一天就問得到。"""
    header = "date,time,open,high,low,close,volume,turnover,open_interest,trading_date"
    lines = [
        f"{d:%Y%m%d},13:45:00,1,1,1,1,1,0,0,{d:%Y%m%d}" for d in (JUL_8, JUL_9, JUL_13)
    ]
    path = storage / "csv" / f"{TX.symbol}_d.csv"
    path.write_text("\n".join([header, *lines]) + "\n", encoding="utf-8")
    reader = BarReader(storage / "csv", "d")
    strategy = Asked(TimeBars("day", count=3))
    build(
        TX, reader, strategy, [], (JUL_13, None), NO_LATENCY, storage, output=None
    ).run()
    assert strategy.days == [JUL_13]


def test_records_go_to_the_output_folder(storage):
    reader = GivenTrades([trade_on(JUL_8)])
    strategy = Asked(TimeBars("day", count=1))
    output = storage / "outputs" / "run"
    build(TX, reader, strategy, [], (None, None), NO_LATENCY, storage, output).run()
    equity = (output / "equity.csv").read_text(encoding="utf-8").splitlines()
    assert equity[-1].startswith("2026-07-08 13:45:00,2026-07-08,20000")
