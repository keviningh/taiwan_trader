"""
保證金（`MarginRule`，決策 #29）：風險指標 = 權益 ÷ 佔用的原始保證金，低了只准減倉、再低就平倉；新單預扣。

分三層驗：`RiskManager` 什麼時候回什麼（用哪個價、兩條規則取最嚴、送出前的最壞情況）、`OrderManager` 照限制
撤單與平倉、跟引擎接起來之後用的是上一根的價格。
"""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from core.account import Account, Commission
from core.engine import BacktestEngine
from core.execution.client_order import ClientOrder, OrderStatus
from core.execution.order_manager import OrderManager
from core.execution.risk_manager import FlatBeforeClose, Limit, MarginRule, RiskManager
from core.instrument import Instrument, Section
from core.sim.broker import SimBroker
from core.sim.exchange import SimExchange
from model.market import PriceRange
from model.order import LimitOrder, MarketOrder, OrderSide

from tests.backtest.helpers import TRADING_DAY, FakeHistory, Script, make_bar, stop

B, S = OrderSide.BUY, OrderSide.SELL
T0 = datetime(2026, 7, 6, 10, 0)
MARGIN = MarginRule(per_contract=100_000, no_new_below=1.0, flatten_below=0.5)
RISK = RiskManager(max_position=None, flat_before_close=None, margin=MARGIN)


@pytest.fixture(scope="module")
def tx() -> Instrument:
    return Instrument("TAIFEX", "TX", contract="HOT")


def account(position, cash, entry=1000.0):
    """風控只讀部位與權益：部位在 `entry` 建立、乘數 200，權益照傳進來的價格算。"""
    return SimpleNamespace(position=position, equity=lambda price: cash + position * (price - entry) * 200)


def prices(low, high, last=1000.0):
    return PriceRange(low, high, last)


def working(order_id, order):
    return ClientOrder(order_id, order, T0, OrderStatus.NEW)


# ---------------------------------------------------------------- 風控：這一刻有什麼限制


@pytest.mark.parametrize(
    "low, limit",
    [
        (1000, None),  # 100%：沒有低於 no_new_below
        (900, Limit.REDUCE_ONLY),  # 80%
        (700, Limit.FLATTEN),  # 40%
    ],
)
def test_restriction_by_risk_level(low, limit):
    r = RISK.restriction(account(1, cash=100_000), None, T0, prices=prices(low, 1100), trading_date=TRADING_DAY)
    assert (r.limit if r else None) is limit


def test_long_uses_the_low_and_short_uses_the_high():
    """經過就算：多單看上一筆的低點、空單看高點，收盤拉回來也一樣。"""
    long = RISK.restriction(account(1, cash=100_000), None, T0, prices=prices(700, 1300), trading_date=TRADING_DAY)
    short = RISK.restriction(account(-1, cash=100_000), None, T0, prices=prices(700, 1300), trading_date=TRADING_DAY)
    assert (long.limit, short.limit) == (Limit.FLATTEN, Limit.FLATTEN)
    assert (long.reason, long.tag) == ("風險指標 40.0% 低於 50.0%，平倉", "margin")


def test_no_position_has_no_margin_to_watch():
    """空手沒有佔用：價格怎麼跑都不限制（權益夠開一口時）。"""
    assert RISK.restriction(account(0, cash=150_000), None, T0, prices=prices(1, 1), trading_date=TRADING_DAY) is None


def test_flat_account_that_cannot_open_one_contract_halts():
    """空手的權益不會變、又不模擬入金：開一口都過不了門檻，之後不可能再交易 —— 停機。"""
    r = RISK.restriction(account(0, cash=80_000), None, T0, prices=prices(1000, 1000), trading_date=TRADING_DAY)
    assert (r.limit, r.reason, r.tag) == (Limit.HALT, "空手、開一口的風險指標 80.0% 低於 100.0%，停機", "margin")


DAY = Section("day", datetime(2026, 7, 6, 8, 45), datetime(2026, 7, 6, 13, 45))
BEFORE_CLOSE = FlatBeforeClose(sections=frozenset({"day"}), no_new_within=timedelta(minutes=15), flatten_within=timedelta(minutes=5))
BOTH = RiskManager(max_position=None, flat_before_close=BEFORE_CLOSE, margin=MARGIN)


@pytest.mark.parametrize(
    "minutes_left, low, tag, limit",
    [
        (10, 700, "margin", Limit.FLATTEN),  # 收盤前只准減倉、保證金要平倉：平倉比較嚴
        (3, 900, "flat_before_close", Limit.FLATTEN),  # 收盤前平倉、保證金只准減倉
        (10, 900, "flat_before_close", Limit.REDUCE_ONLY),  # 一樣嚴：取前面那條
    ],
)
def test_the_strictest_restriction_wins(minutes_left, low, tag, limit):
    now = DAY.close - timedelta(minutes=minutes_left)
    r = BOTH.restriction(account(1, cash=100_000), DAY, now, prices=prices(low, 1100), trading_date=TRADING_DAY)
    assert (r.tag, r.limit) == (tag, limit)


@pytest.mark.parametrize(
    "minutes_left, tag, limit",
    [
        (10, "margin", Limit.HALT),  # 停機比只准減倉嚴：連減倉也不送
        (3, "flat_before_close", Limit.FLATTEN),  # 平倉比停機嚴：要平的先平
    ],
)
def test_halt_sits_between_reduce_only_and_flatten(minutes_left, tag, limit):
    now = DAY.close - timedelta(minutes=minutes_left)
    r = BOTH.restriction(account(0, cash=80_000), DAY, now, prices=prices(1000, 1000), trading_date=TRADING_DAY)
    assert (r.tag, r.limit) == (tag, limit)


# ---------------------------------------------------------------- 風控：這一張單收不收


def test_open_orders_reserve_margin():
    """權益 15 萬、每口 10 萬：開 1 口是 150%；已經有一張買單在外，再買就是 2 口 75%。賣單不佔買方向。"""
    flat = account(0, cash=150_000)
    assert RISK.check(MarketOrder(side=B, qty=1), [], flat, prices=prices(1000, 1000)) == ""
    others = [working(1, LimitOrder(side=B, qty=1, price=990))]
    assert RISK.check(MarketOrder(side=B, qty=1), others, flat, prices=prices(1000, 1000)) == "最壞部位 2 口時風險指標 75.0% 低於 100.0%"
    assert RISK.check(MarketOrder(side=B, qty=1), [working(1, LimitOrder(side=S, qty=1, price=1010))], flat, prices=prices(1000, 1000)) == ""


def test_check_values_equity_at_the_last_price():
    """多 1 口再買 1 口要 20 萬：最新價 1600 的權益 22 萬過；用低點 1000 算只有 10 萬，不該拿來擋。"""
    long = account(1, cash=100_000)
    assert RISK.check(MarketOrder(side=B, qty=1), [], long, prices=PriceRange(1000, 1600, 1600)) == ""


def test_reducing_orders_pass_below_the_threshold():
    """風險指標已經低了：減倉讓情況變好，照樣放行。"""
    assert RISK.check(MarketOrder(side=S, qty=1), [], account(1, cash=50_000), prices=prices(1000, 1000)) == ""


@pytest.mark.parametrize(
    "rule, match",
    [
        (MARGIN._replace(per_contract=0), "per_contract 必須為正"),
        (MARGIN._replace(flatten_below=1.0), "flatten_below < no_new_below"),
        (MARGIN._replace(flatten_below=0), "0 < flatten_below"),
    ],
)
def test_rule_is_checked_when_built(rule, match):
    with pytest.raises(ValueError, match=match):
        RiskManager(max_position=None, flat_before_close=None, margin=rule)


# ---------------------------------------------------------------- OMS：照限制執行


def test_reduce_only_drops_opening_orders(tx):
    m = OrderManager(account(1, cash=100_000), instrument=tx, risk=RISK)
    assert m.reconcile([MarketOrder(side=B, qty=1)], T0, prices=prices(900, 1000)) == []
    assert [b.reason for b in m.blocked] == ["風險指標 80.0% 低於 100.0%，不開新倉"]


def test_flatten_sends_a_market_order_tagged_margin(tx):
    m = OrderManager(account(-2, cash=200_000), instrument=tx, risk=RISK)
    (request,) = m.reconcile([stop(B, 1500)], T0, prices=prices(1000, 1300))  # 空 2 口、高點 1300：40%
    assert (request.order.side, request.order.qty, request.order.tag) == (B, 2, "margin")


# ---------------------------------------------------------------- 接上引擎：用上一根的價格


def test_engine_flattens_on_the_next_bar_after_the_low_passes(tx):
    """
    第 1 根開盤 1000 買進 1 口；第 2 根盤中跌到 700（權益 4 萬、40%）收回 1000 —— 收盤價看不出來，低點看得出來。
    平倉單在第 2 根之後才送（看不到還沒處理的那一根），第 3 根開盤 990 成交。
    """
    t = datetime(2026, 7, 6, 10, 0)
    bars = [
        make_bar(t, open=1000, high=1000, low=1000, close=1000),
        make_bar(t + timedelta(minutes=1), open=1000, high=1000, low=1000, close=1000),
        make_bar(t + timedelta(minutes=2), open=1000, high=1000, low=700, close=1000),
        make_bar(t + timedelta(minutes=3), open=990, high=990, low=990, close=990),
        make_bar(t + timedelta(minutes=4), open=990, high=990, low=990, close=990),
    ]
    eng = BacktestEngine(
        FakeHistory(tx, bars),
        Account(100_000.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key)),
        broker=SimBroker(SimExchange(tx, slippage_ticks=0, section_bound=True, ticks_in=None, latency=timedelta(0)),
                         latency=timedelta(0)),
        risk=RiskManager(max_position=None, flat_before_close=None, margin=MARGIN._replace(no_new_below=0.9)),
    )
    eng.set_trading_range(tx.trading_date(bars[0].dt), tx.trading_date(bars[-1].dt))
    eng.set_strategy(Script([[MarketOrder(side=B, qty=1)]]))
    eng.run()
    (trade,) = eng.results().trades
    assert (trade.entry_price, trade.exit_dt, trade.exit_price, trade.exit_tag) == (1000, bars[3].dt, 990, "margin")
