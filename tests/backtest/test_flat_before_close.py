"""
收盤前要空手（`FlatBeforeClose`，決策 #29）：風控判斷這一刻的限制，OMS 照限制改寫意圖。

分三層驗：`RiskManager.restriction` 什麼時候回什麼限制、`OrderManager` 怎麼執行（只准減倉、先撤後平）、
跟引擎接起來之後不等策略決策也照樣平倉。
"""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from core.account import Account, Commission
from core.engine import BacktestEngine
from core.execution.messages import Report, ReportType
from core.execution.order_manager import OrderManager
from core.execution.risk_manager import FlatBeforeClose, Limit, RiskManager
from core.instrument import Instrument, Section
from core.market.data import Subscription
from core.sim.broker import SimBroker
from core.sim.exchange import SimExchange
from model.market import Period
from model.order import Cross, LimitOrder, MarketOrder, OCAOrder, OrderSide, TouchOrder

from tests.backtest.helpers import FLAT, TRADING_DAY, FakeHistory, make_bar, stop

B, S = OrderSide.BUY, OrderSide.SELL
DAY = Section("day", datetime(2026, 7, 6, 8, 45), datetime(2026, 7, 6, 13, 45))
RULE = FlatBeforeClose(
    sections=frozenset({"day", "night"}),
    no_new_within=timedelta(minutes=15),
    flatten_within=timedelta(minutes=5),
)
RISK = RiskManager(max_position=None, flat_before_close=RULE)


def before_close(minutes):
    return DAY.close - timedelta(minutes=minutes)


@pytest.fixture(scope="module")
def tx() -> Instrument:
    return Instrument("TAIFEX", "TX", contract="HOT")


def holding(position):
    """OMS 只讀帳戶的部位：真的 `Account` 不能直接設部位，用一個只有 `position` 的替身。"""
    return SimpleNamespace(position=position)


def oms(tx, position):
    return OrderManager(holding(position), instrument=tx, risk=RISK)


def sent(requests):
    """(請求種類, 單別, 口數)。撤單沒有單；OCA 沒有單一的口數。"""
    def qty(order):
        return None if order is None or isinstance(order, OCAOrder) else order.qty

    return [(r.kind.name, type(r.order).__name__ if r.order else None, qty(r.order)) for r in requests]


# ---------------------------------------------------------------- 風控：這一刻有什麼限制


@pytest.mark.parametrize(
    "now, limit",
    [
        (datetime(2026, 7, 6, 10, 0), None),  # 離收盤還遠
        (before_close(15), Limit.REDUCE_ONLY),  # 剛好 15 分鐘（含）
        (before_close(10), Limit.REDUCE_ONLY),
        (before_close(5), Limit.FLATTEN),
        (DAY.close, Limit.FLATTEN),  # 收盤那一刻也算那一節，離收盤 0
    ],
)
def test_restriction_by_time_left(now, limit):
    r = RISK.restriction(holding(0), DAY, now, prices=FLAT, trading_date=TRADING_DAY)
    assert (r.limit if r else None) is limit


def test_restriction_reason_and_tag():
    reduce = RISK.restriction(holding(0), DAY, before_close(10), prices=FLAT, trading_date=TRADING_DAY)
    flat = RISK.restriction(holding(0), DAY, before_close(3), prices=FLAT, trading_date=TRADING_DAY)
    assert (reduce.reason, flat.reason, flat.tag) == ("收盤前不開新倉", "收盤前平倉", "flat_before_close")


def test_no_restriction_outside_the_chosen_sections():
    night_only = RiskManager(max_position=None, flat_before_close=RULE._replace(sections=frozenset({"night"})))
    assert night_only.restriction(holding(1), DAY, before_close(1), prices=FLAT, trading_date=TRADING_DAY) is None
    assert RISK.restriction(holding(1), None, before_close(1), prices=FLAT, trading_date=TRADING_DAY) is None  # 不在任何一節
    assert RiskManager(max_position=None, flat_before_close=None).restriction(holding(1), DAY, DAY.close, prices=FLAT, trading_date=TRADING_DAY) is None


@pytest.mark.parametrize(
    "rule, match",
    [
        (RULE._replace(sections=frozenset()), "至少要套用一節"),
        (RULE._replace(flatten_within=timedelta(minutes=20)), "flatten_within <= no_new_within"),
        (RULE._replace(flatten_within=timedelta(0)), "0 < flatten_within"),
    ],
)
def test_rule_is_checked_when_built(rule, match):
    with pytest.raises(ValueError, match=match):
        RiskManager(max_position=None, flat_before_close=rule)


# ---------------------------------------------------------------- OMS：只准減倉


def test_reduce_only_drops_opening_orders(tx):
    m = oms(tx, position=0)
    assert m.reconcile([MarketOrder(side=B, qty=1), stop(B, 150)], before_close(10), prices=FLAT) == []
    assert [b.reason for b in m.blocked] == ["收盤前不開新倉"] * 2


def test_reversal_only_closes(tx):
    """多 1 口宣告賣 2：只留平倉的部分，不開反向的空單 —— 也不整張拿掉，策略想出場的意圖要留著。"""
    m = oms(tx, position=1)
    assert sent(m.reconcile([MarketOrder(side=S, qty=2)], before_close(10), prices=FLAT)) == [("NEW", "MarketOrder", 1)]


def test_short_position_reduces_by_buying(tx):
    m = oms(tx, position=-2)
    requests = m.reconcile([MarketOrder(side=B, qty=5), MarketOrder(side=S, qty=1)], before_close(10), prices=FLAT)
    assert sent(requests) == [("NEW", "MarketOrder", 2)]


def test_reducing_orders_are_capped_in_total(tx):
    """市價賣 1 與停損賣 1 各自都是減倉，兩張都成交就是空 1 口 —— 口數加總不超過部位。"""
    m = oms(tx, position=1)
    requests = m.reconcile([MarketOrder(side=S, qty=1), stop(S, 50)], before_close(10), prices=FLAT)
    assert sent(requests) == [("NEW", "MarketOrder", 1)]


def test_oca_counts_its_largest_leg(tx):
    """OCA 的腳只會成交一腳：停損賣 1、停利賣 1 合起來只減 1 口，整張留下。"""
    m = oms(tx, position=1)
    bracket = OCAOrder(legs=(
        TouchOrder(trigger=50.0, cross=Cross.DOWN, order=MarketOrder(side=S, qty=1)),
        TouchOrder(trigger=150.0, cross=Cross.UP, order=LimitOrder(side=S, qty=1, price=150.0)),
    ))
    assert sent(m.reconcile([bracket], before_close(10), prices=FLAT)) == [("NEW", "OCAOrder", None)]


# ---------------------------------------------------------------- OMS：平倉，先撤、後平


def test_flatten_sends_one_market_order(tx):
    m = oms(tx, position=-2)
    (request,) = m.reconcile([stop(B, 150)], before_close(3), prices=FLAT)
    assert (request.order.side, request.order.qty, request.order.tag) == (B, 2, "flat_before_close")
    assert oms(tx, position=0).reconcile([stop(B, 150)], before_close(3), prices=FLAT) == []


def test_flatten_cancels_first_and_flattens_once_nothing_is_out(tx):
    """還有在外的單就只撤：撤單在路上時它可能先成交，平倉單一起送會重複平倉。"""
    m = oms(tx, position=1)
    (new,) = m.reconcile([stop(S, 50)], datetime(2026, 7, 6, 10, 0), prices=FLAT)
    m.on_report(_ack(new))

    assert sent(m.reconcile([stop(S, 50)], before_close(3), prices=FLAT)) == [("CANCEL", None, None)]
    m.on_report(_canceled(new))
    (flat,) = m.on_clock(before_close(2), prices=FLAT)
    assert (flat.order.side, flat.order.qty, flat.order.tag) == (S, 1, "flat_before_close")


def test_flatten_order_out_is_not_recorded_as_dropped(tx):
    """on_clock 每一筆都拿在外的平倉單來問：它留著，不該每一筆都被記成拿掉。"""
    m = oms(tx, position=1)
    m.on_clock(before_close(3), prices=FLAT)
    m.on_clock(before_close(2), prices=FLAT)
    assert m.blocked == []


# ---------------------------------------------------------------- 接上引擎：跟著資料的時間軸


class AlwaysLong:
    """main 是 m15：決策只在 13:30、13:45 —— 13:40 的平倉一定是 on_clock 做的。"""

    subscriptions = [Subscription(Period.parse("m15"), 1, main=True)]

    def decide(self, market, account):
        return [] if account.position else [MarketOrder(side=B, qty=1)]


def engine(tx, bars, risk, period="m1"):
    return BacktestEngine(
        FakeHistory(tx, bars, period=period),
        Account(500_000.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key)),
        broker=SimBroker(SimExchange(tx, slippage_ticks=0, section_bound=True, ticks_in=None, latency=timedelta(0)),
                         latency=timedelta(0)),
        risk=risk,
    )


def test_flattens_between_decisions(tx):
    bars = [make_bar(datetime(2026, 7, 6, 13, 0) + timedelta(minutes=i), open=100, high=101, low=99, close=100)
            for i in range(45)]
    eng = engine(tx, bars, RISK)
    eng.set_trading_range(tx.trading_date(bars[0].dt), tx.trading_date(bars[-1].dt))
    eng.set_strategy(AlwaysLong())
    eng.run()
    (trade,) = eng.results().trades
    assert (trade.exit_dt, trade.exit_tag) == (datetime(2026, 7, 6, 13, 40), "flat_before_close")


@pytest.mark.parametrize(
    "rule, period, match",
    [
        (RULE._replace(sections=frozenset({"dayy"})), "m1", "不在交易時段"),
        (RULE._replace(flatten_within=timedelta(minutes=1)), "m1", "短於兩根"),  # 先撤一根、再平一根
        (RULE, "d", "分鐘或 tick"),  # 日線沒有收盤前的那幾分鐘
    ],
)
def test_engine_checks_the_rule_against_the_instrument(tx, rule, period, match):
    with pytest.raises(ValueError, match=match):
        engine(tx, [], RiskManager(max_position=None, flat_before_close=rule), period=period)


def _ack(request):
    return Report(ReportType.ACCEPTED, request.order_id, request.dt)


def _canceled(request):
    return Report(ReportType.CANCELED, request.order_id, request.dt)
