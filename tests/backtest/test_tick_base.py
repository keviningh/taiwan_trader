"""
引擎跑 tick（決策 #34）：同一個迴圈走訪 `stream()`，交出的是 Tick 而不是 Bar。

策略訂 m1 當 main —— 一分鐘收完的時刻由時鐘決定（決策 #36）：下一筆資料之前，時間已經
過了那根的終點就收、在終點決策。交易區間看 bar 的標籤、不看那一筆的時間（決策 #15）。
"""

from datetime import date, datetime, timedelta

import pytest
from core.account import Account, Commission
from core.engine import BacktestEngine
from core.execution.risk_manager import RiskManager
from core.instrument import Instrument
from core.market.data import Subscription
from core.sim.broker import SimBroker
from core.sim.exchange import SimExchange
from model.market import Period, Tick
from model.order import MarketOrder, OrderSide

from tests.backtest.helpers import FakeHistory

TD = datetime(2026, 7, 6).date()
BUY = MarketOrder(side=OrderSide.BUY, qty=1)


@pytest.fixture(scope="module")
def tx() -> Instrument:
    return Instrument("TAIFEX", "TX", "HOT")


def tick(h, m, s, price=100.0):
    return Tick(dt=datetime(2026, 7, 6, h, m, s), price=price, volume=1.0, trading_date=TD)


NEXT_TD = date(2026, 7, 7)


def night(m, s, price):
    """收盤後的下一盤（夜盤）—— 屬於下一個交易日。"""
    return Tick(trading_date=NEXT_TD, dt=datetime(2026, 7, 6, 15, m, s), price=price, volume=1.0)


class Script:
    """main = m1；每次被呼叫回傳劇本的下一項（用完就回空 list）。"""

    subscriptions = [Subscription(Period.parse("m1"), 1, main=True)]

    def __init__(self, script):
        self.script = list(script)

    def decide(self, market, account):
        return self.script.pop(0) if self.script else []


def run(tx, ticks, script, first=None, last=None):
    acc = Account(500_000.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key))
    eng = BacktestEngine(
        FakeHistory(tx, ticks, "tick"),
        acc,
        broker=SimBroker(SimExchange(tx, ticks_in=None)),
        risk=RiskManager(),
    )
    if first or last:
        eng.set_trading_range(first or ticks[0].trading_date, last or ticks[-1].trading_date)
    eng.set_strategy(Script(script))
    eng.run()
    return acc, eng.results()


def test_decision_waits_for_the_next_minute_and_fills_on_the_tick_after(tx):
    """10:00 那根在 10:01:00 那筆收 -> 決策 -> 下一筆（10:01:10）用它的價格成交。"""
    ticks = [tick(10, 0, 0, 100), tick(10, 0, 30, 101), tick(10, 1, 0, 102),
             tick(10, 1, 10, 103), tick(10, 1, 20, 104)]
    acc, _ = run(tx, ticks, [[BUY]])
    (lot,) = acc._lots
    assert (lot.entry_dt, lot.entry_price) == (datetime(2026, 7, 6, 10, 1, 10), 103)


def test_equity_is_sampled_once_per_minute(tx):
    """一分鐘裡好幾筆只留一個權益點；收盤那一刻（13:45:00）算進 13:44。"""
    ticks = [tick(13, 43, 10), tick(13, 43, 50), tick(13, 44, 20), tick(13, 45, 0)]
    _, result = run(tx, ticks, [])
    assert [e.dt.strftime("%H:%M") for e in result.equity_curve] == ["13:43", "13:44"]


def test_start_is_judged_by_the_decided_bar_not_the_triggering_tick(tx):
    """
    區間從交易日 07-07 開始（夜盤 07-06 15:00）：日盤最後一根 13:44 是 15:00:00 那筆觸發收掉的，時間已經在區間裡，
    但它看的是區間之前的 bar —— 不能下單。第一張單是依據 15:00 那根的，15:01:10 成交。
    """
    ticks = [tick(13, 44, 0), tick(13, 44, 30), night(0, 0, 100), night(0, 30, 100),
             night(1, 0, 100), night(1, 10, 100)]
    acc, _ = run(tx, ticks, [[BUY]] * 3, first=NEXT_TD)
    assert acc._lots[0].entry_dt == datetime(2026, 7, 6, 15, 1, 10)


def test_end_is_judged_by_the_minute_label(tx):
    """
    區間到交易日 07-06：收盤那一刻 13:45:00 那筆在 13:44 之後，但屬於 13:44 這一分鐘（收盤那一刻算進該節最後一分鐘），
    要處理 —— 最後一個權益點用的是它的價格。下一個交易日的夜盤（15:00:05）不處理。
    """
    ticks = [tick(13, 43, 0), tick(13, 43, 40), tick(13, 44, 5, price=100), tick(13, 45, 0, price=110),
             night(0, 5, 120)]
    acc, result = run(tx, ticks, [[BUY]] * 3, last=TD)
    assert [lot.entry_dt for lot in acc._lots] == [datetime(2026, 7, 6, 13, 44, 5)]
    assert result.equity_curve[-1].dt == datetime(2026, 7, 6, 13, 44)
    assert result.equity_curve[-1].unrealized == (110 - 100) * tx.spec.multiplier


# ---------------------------------------------------------------- 時鐘（決策 #36）



class Seen(Script):
    """同 `Script`，另外記下每次被叫到時看到的 main bar。"""

    def __init__(self, script):
        super().__init__(script)
        self.bars = []

    def decide(self, market, account):
        self.bars.append(market.bars(market.main)[-1])
        return super().decide(market, account)


def run_session(tx, ticks, strategy, *, section_bound):
    acc = Account(500_000.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key))
    eng = BacktestEngine(
        FakeHistory(tx, ticks, "tick"),
        acc,
        broker=SimBroker(
            SimExchange(tx, slippage_ticks=0, section_bound=section_bound, ticks_in=None),
            latency=timedelta(0),
        ),
        risk=RiskManager(),
    )
    eng.set_strategy(strategy)
    eng.run()
    return acc, eng.results()


SESSION_END = [tick(13, 43, 10), tick(13, 44, 20), night(0, 5, 150), night(0, 30, 160)]


def test_last_bar_of_the_session_is_decided_at_the_close(tx):
    """
    13:44 那根要到 15:00:05 才有下一筆，但時鐘在 13:45 就收了它：委託時間是 13:45，
    盤外 -> 拒單，跟 m1 base 與實盤一樣。用觸發的那一筆當時間的話，會在夜盤被接受。
    """
    acc, result = run_session(tx, SESSION_END, Script([[], [BUY]]), section_bound=True)
    (order,) = result.orders
    assert order.status.name == "REJECTED"
    assert order.created_dt == datetime(2026, 7, 6, 13, 45)
    assert acc._lots == []


def test_clock_decision_comes_before_the_next_item(tx):
    """
    盤別規則關掉時，13:45 送出的單在夜盤第一筆（15:00:05）就成交 —— 決策排在那一筆
    之前。等那一筆來了才收 bar 的話，那一筆已經撮過了，只能成交在第二筆。
    """
    acc, _ = run_session(tx, SESSION_END, Script([[], [BUY]]), section_bound=False)
    (lot,) = acc._lots
    assert (lot.entry_dt, lot.entry_price) == (datetime(2026, 7, 6, 15, 0, 5), 150)


def test_closing_instant_joins_the_bar_before_the_clock_closes_it(tx):
    """
    13:45:00 那筆剛好落在 13:44 那根的終點 —— 它屬於那一根（決策 #20），所以時鐘要等
    「時間超過終點」才收，不是「到達終點」就收。
    """
    ticks = [tick(13, 43, 10), tick(13, 44, 20, 100), tick(13, 45, 0, 150), night(0, 5, 160)]
    seen = Seen([])
    run_session(tx, ticks, seen, section_bound=True)
    last = seen.bars[-1]
    assert (last.dt, last.close, last.volume) == (datetime(2026, 7, 6, 13, 44), 150, 2)
