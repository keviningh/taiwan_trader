"""
RAW：照換月排程逐日換約、價格不復權的連續合約（決策 #11），只從 tick 讀。

用真實的參考資料與 tick 封存，驗的是**關係**（跟 HOT 同一份排程、價格是那個月份合約的成交價、只差係數），
不釘會隨資料更新而變的數字。
"""

import itertools
from datetime import timedelta

import pytest
from core.account import Account, Commission
from core.engine import BacktestEngine
from core.execution.risk_manager import FlatBeforeClose, RiskManager
from core.instrument import Instrument
from core.market.history import MarketHistory
from core.market.ticks import TickArchive
from core.sim.broker import SimBroker
from core.sim.exchange import SimExchange

from tests.backtest.helpers import FakeHistory, needs_market_data

BOTH = FlatBeforeClose(sections=frozenset({"night", "day"}), no_new_within=timedelta(minutes=15), flatten_within=timedelta(minutes=5))


@pytest.fixture(scope="module")
def raw() -> Instrument:
    return Instrument("TAIFEX", "TX", contract="RAW")


@pytest.fixture(scope="module")
def hot() -> Instrument:
    return Instrument("TAIFEX", "TX", contract="HOT")


# ---------------------------------------------------------------- 身分：照排程換約、不復權


def test_raw_switches_contracts_like_hot_but_is_not_adjusted(raw, hot):
    assert (raw.is_continuous, raw.is_adjusted) == (True, False)
    assert (hot.is_continuous, hot.is_adjusted) == (True, True)
    month = Instrument("TAIFEX", "TX", contract="202608")
    assert (month.is_continuous, month.is_adjusted) == (False, False)


@needs_market_data
def test_raw_trades_the_same_contract_as_hot_every_day(raw, hot):
    days = TickArchive(hot).trading_dates()
    assert days
    assert [raw.contract_on(d) for d in days] == [hot.contract_on(d) for d in days]
    assert len({raw.contract_on(d) for d in days}) > 1  # 封存跨過換月，比對才有意義


@needs_market_data
def test_raw_has_no_factor_and_snaps_on_the_raw_grid(raw, hot):
    day = TickArchive(hot).trading_dates()[0]
    with pytest.raises(ValueError, match="沒有復權"):
        raw.factor_for(day)
    assert raw.snap(100.4, up=True, trading_date=day) == 101  # TX 跳動 1 點，不乘係數


# ---------------------------------------------------------------- 資料：只從 tick 讀、價格是那個月份的成交價


def test_raw_is_read_from_ticks_only(raw):
    with pytest.raises(ValueError, match="只從 tick 讀"):
        MarketHistory(raw, period="m1")


@needs_market_data
def test_raw_ticks_are_that_contracts_prices_and_hot_divided_by_the_factor(raw, hot):
    """第一個交易日：RAW 串流的價格就是那個月份合約的封存，HOT 除以當天係數也回到它（HOT 四捨五入到 0.01）。"""
    day = TickArchive(hot).trading_dates()[0]
    month = TickArchive(Instrument("TAIFEX", "TX", contract=raw.contract_on(day))).day(day)
    n = len(month)

    raw_ticks = list(itertools.islice(MarketHistory(raw, period="tick").stream(), n))
    hot_ticks = list(itertools.islice(MarketHistory(hot, period="tick").stream(), n))
    assert [t.price for t in raw_ticks] == [t.price for t in month]
    factor = hot.factor_for(day)
    assert [h.price / factor for h in hot_ticks] == pytest.approx([t.price for t in raw_ticks], abs=0.01)


# ---------------------------------------------------------------- 引擎：每天都要空手


def engine(instrument, flat_before_close):
    return BacktestEngine(
        FakeHistory(instrument, [], period="tick"),
        Account(1_000_000.0, multiplier=instrument.spec.multiplier, tax=instrument.tax,
                commission=Commission.load("TW_RETAIL", instrument.key)),
        broker=SimBroker(SimExchange(instrument, slippage_ticks=0, section_bound=True, ticks_in=None, latency=timedelta(0)),
                         latency=timedelta(0)),
        risk=RiskManager(max_position=None, flat_before_close=flat_before_close, margin=None, daily_loss=None),
    )


@pytest.mark.parametrize("rule", [None, BOTH._replace(sections=frozenset({"day"}))], ids=["off", "day_only"])
def test_engine_refuses_raw_unless_every_section_is_closed_flat(raw, rule):
    """RAW 每天換約、不復權：部位跨過換月就會拿舊合約的成本去比新合約的價格。"""
    with pytest.raises(ValueError, match="收盤前平倉要涵蓋每一節"):
        engine(raw, rule)


def test_engine_accepts_raw_closed_flat_every_section_and_hot_without_it(raw, hot):
    engine(raw, BOTH)
    engine(hot, None)
