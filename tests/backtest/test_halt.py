"""
停機（`Limit.HALT`，決策 #29）：風控說停，OMS 撤掉在外的單、不送新單，引擎不叫策略；資料與權益照走到最後。
限制每次都重算，條件不成立就自動解除。哪條規則會停機（保證金）在 `test_margin.py`。
"""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from core.account import Account, Commission
from core.engine import BacktestEngine
from core.execution.client_order import Halt
from core.execution.messages import Report, ReportType
from core.execution.order_manager import OrderManager
from core.execution.risk_manager import Limit, MarginRule, Restriction, RiskManager
from core.instrument import Instrument
from core.market.data import Subscription
from core.sim.broker import SimBroker
from core.sim.exchange import SimExchange
from model.market import Period
from model.order import MarketOrder, OrderSide

from tests.backtest.helpers import FLAT, FakeHistory, make_bar, stop

B, S = OrderSide.BUY, OrderSide.SELL
T0 = datetime(2026, 7, 6, 10, 0)
T1, T2 = T0 + timedelta(minutes=1), T0 + timedelta(minutes=2)
HALT = Restriction(Limit.HALT, "測試停機", "test")


@pytest.fixture(scope="module")
def tx() -> Instrument:
    return Instrument("TAIFEX", "TX", contract="HOT")


class SwitchRisk:
    """`RiskManager` 的替身：限制由測試切換，送出前一律放行。"""

    def __init__(self):
        self.now = None

    def restriction(self, account, section, now, *, prices, trading_date):
        return self.now

    def check(self, order, others, account, *, prices):
        return ""


def oms(tx, risk):
    return OrderManager(SimpleNamespace(position=1), instrument=tx, risk=risk)


# ---------------------------------------------------------------- OMS：撤單、不送、記期間


def test_halt_cancels_open_orders_and_sends_nothing(tx):
    risk = SwitchRisk()
    m = oms(tx, risk)
    (new,) = m.reconcile([stop(S, 50)], T0, prices=FLAT)
    m.on_report(Report(ReportType.ACCEPTED, new.order_id, T0))

    risk.now = HALT
    (cancel,) = m.reconcile([stop(S, 50), MarketOrder(side=B, qty=1)], T1, prices=FLAT)
    assert (cancel.kind.name, cancel.order_id) == ("CANCEL", new.order_id)  # 停損被撤、市價買沒送
    assert [b.reason for b in m.blocked] == ["測試停機"] * 2
    assert m.halted


def test_halt_period_is_recorded_and_ends_by_itself(tx):
    """停機開始、解除各記一次；中間每一筆都還在停，不重複記。條件不成立就解除 —— 沒有另外的狀態要清。"""
    risk = SwitchRisk()
    m = oms(tx, risk)
    risk.now = HALT
    m.on_clock(T0, prices=FLAT)
    m.on_clock(T1, prices=FLAT)
    assert m.halts == [Halt(T0, None, "測試停機")]

    risk.now = None
    m.on_clock(T2, prices=FLAT)
    assert (m.halts, m.halted) == ([Halt(T0, T2, "測試停機")], False)


# ---------------------------------------------------------------- 接上引擎：不叫策略、權益照記


class CountingLong:
    """每次被叫就記一次，空手就想買 1 口。"""

    subscriptions = [Subscription(Period.parse("m1"), 1, main=True)]

    def __init__(self):
        self.calls = 0

    def decide(self, market, account):
        self.calls += 1
        return [] if account.position else [MarketOrder(side=B, qty=1)]


def test_engine_stops_asking_the_strategy_but_keeps_the_equity_curve(tx):
    """
    5 萬、每口 10 萬：開一口都不夠。第一次決策時才第一次看限制（第一筆之前沒有價格），所以策略被叫一次、
    那張單被拿掉、開始停機；之後不再叫策略，權益曲線照樣每根一點、記到最後。
    """
    bars = [make_bar(T0 + timedelta(minutes=i), open=1000, high=1000, low=1000, close=1000) for i in range(5)]
    eng = BacktestEngine(
        FakeHistory(tx, bars),
        Account(50_000.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key)),
        broker=SimBroker(SimExchange(tx, slippage_ticks=0, section_bound=True, ticks_in=None, latency=timedelta(0)),
                         latency=timedelta(0)),
        risk=RiskManager(max_position=None, flat_before_close=None,
                         margin=MarginRule(per_contract=100_000, no_new_below=1.0, flatten_below=0.5)),
    )
    eng.set_trading_range(tx.trading_date(bars[0].dt), tx.trading_date(bars[-1].dt))
    strategy = CountingLong()
    eng.set_strategy(strategy)
    eng.run()

    r = eng.results()
    assert strategy.calls == 1
    assert (r.trades, len(r.blocked), len(r.equity_curve)) == ([], 1, len(bars))
    assert [(h.start, h.end) for h in r.halts] == [(bars[0].end_dt, None)]
