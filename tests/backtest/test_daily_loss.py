"""
單日虧損（`DailyLossLimit`，決策 #29）：一個交易日賠超過上限，有部位就平倉、空手就停機，到換交易日才解除。

分兩層驗：`RiskManager` 什麼時候回什麼（用哪個價、超過一次就記到換日、換日重設基準），跟引擎接起來之後
平倉、停機、隔天恢復。停機本身怎麼執行在 `test_halt.py`。
"""

from datetime import date, datetime, timedelta

import pytest
from core.account import Account, Commission
from core.engine import BacktestEngine
from core.execution.risk_manager import DailyLossLimit, Limit, RiskManager
from core.instrument import Instrument
from core.market.data import Subscription
from core.sim.broker import SimBroker
from core.sim.exchange import SimExchange
from model.market import Period, PriceRange
from model.order import MarketOrder, OrderSide

from tests.backtest.helpers import FakeHistory, make_bar

B = OrderSide.BUY
T0 = datetime(2026, 7, 6, 10, 0)
DAY1, DAY2 = date(2026, 7, 6), date(2026, 7, 7)
LIMIT = DailyLossLimit(max_loss=50_000)


def risk():
    """每個測試一個：單日虧損要記今天開始時的權益，有狀態。"""
    return RiskManager(max_position=None, flat_before_close=None, margin=None, daily_loss=LIMIT)


class Book:
    """風控只讀部位與權益：部位在 1000 建立、乘數 200，現金可以改（模擬平倉後的權益）。"""

    def __init__(self, position, cash):
        self.position, self.cash = position, cash

    def equity(self, price):
        return self.cash + self.position * (price - 1000) * 200


def check(r, book, low, high, last=1000.0, day=DAY1):
    return r.restriction(book, None, T0, prices=PriceRange(low, high, last), trading_date=day)


# ---------------------------------------------------------------- 風控：什麼時候回什麼


def test_under_the_limit_has_no_restriction():
    r, book = risk(), Book(1, cash=1_000_000)
    assert check(r, book, 1000, 1000) is None  # 第一次檢查：用 last 1000 算的 100 萬當今天的基準
    assert check(r, book, 760, 1000) is None  # 低點 760：賠 48,000


def test_over_the_limit_flattens_a_position():
    r, book = risk(), Book(1, cash=1_000_000)
    check(r, book, 1000, 1000)
    flat = check(r, book, 740, 1000)  # 賠 52,000
    assert (flat.limit, flat.tag) == (Limit.FLATTEN, "daily_loss")
    assert flat.reason == "今天虧損最多 52,000，超過 50,000，平倉"


def test_long_uses_the_low_and_short_uses_the_high():
    """經過就算：收盤拉回來也一樣。"""
    for position, low, high in ((1, 740, 1000), (-1, 1000, 1260)):
        r, book = risk(), Book(position, cash=1_000_000)
        check(r, book, 1000, 1000)
        assert check(r, book, low, high).limit is Limit.FLATTEN


def test_a_breach_lasts_until_the_trading_date_changes():
    """
    平倉成交在低點之後：平完空手、虧損回到 2 萬，今天還是停機 —— 不然策略又進場、一天被平好幾次。
    換交易日就重設：用第一次檢查的 last 當新的基準。
    """
    r, book = risk(), Book(1, cash=1_000_000)
    check(r, book, 1000, 1000)
    check(r, book, 740, 1000)

    book.position, book.cash = 0, 980_000
    halt = check(r, book, 990, 990)
    assert (halt.limit, halt.reason) == (Limit.HALT, "今天虧損最多 52,000，超過 50,000，停機到換交易日")
    assert check(r, book, 990, 990, day=DAY2) is None


def test_rule_is_checked_when_built():
    with pytest.raises(ValueError, match="max_loss 必須為正"):
        RiskManager(max_position=None, flat_before_close=None, margin=None, daily_loss=DailyLossLimit(max_loss=0))


# ---------------------------------------------------------------- 接上引擎：平倉、停機、隔天恢復


class CountingLong:
    """每次被叫就記一次，空手就想買 1 口。"""

    subscriptions = [Subscription(Period.parse("m1"), 1, main=True)]

    def __init__(self):
        self.calls = []

    def decide(self, market, account):
        self.calls.append(market.bars("m1")[-1].dt)
        return [] if account.position else [MarketOrder(side=B, qty=1)]


@pytest.fixture(scope="module")
def tx() -> Instrument:
    return Instrument("TAIFEX", "TX", contract="HOT")


def test_engine_flattens_halts_and_resumes_the_next_trading_day(tx):
    """
    日盤 10:01 開盤 1000 買進；10:02 盤中跌到 700（賠 6 萬）收回 1000，10:03 開盤 990 平倉。平倉那一根收完時
    策略還會被叫一次（停機要等空手之後的那次檢查才開始），它想買的單被拿掉、開始停機；10:04 那根就不叫了。
    15:00 的夜盤屬於隔天的交易日：基準重設、解除停機，15:01 開盤再買進。
    """
    night = datetime(2026, 7, 6, 15, 0)
    bars = [
        make_bar(T0, open=1000, high=1000, low=1000, close=1000),
        make_bar(T0 + timedelta(minutes=1), open=1000, high=1000, low=1000, close=1000),
        make_bar(T0 + timedelta(minutes=2), open=1000, high=1000, low=700, close=1000),
        make_bar(T0 + timedelta(minutes=3), open=990, high=990, low=990, close=990),
        make_bar(T0 + timedelta(minutes=4), open=990, high=990, low=990, close=990),
        make_bar(night, open=990, high=990, low=990, close=990, trading_date=DAY2),
        make_bar(night + timedelta(minutes=1), open=995, high=995, low=995, close=995, trading_date=DAY2),
    ]
    eng = BacktestEngine(
        FakeHistory(tx, bars),
        Account(1_000_000.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key)),
        broker=SimBroker(SimExchange(tx, slippage_ticks=0, section_bound=True, ticks_in=None, latency=timedelta(0)),
                         latency=timedelta(0)),
        risk=risk(),
    )
    eng.set_trading_range(tx.trading_date(bars[0].dt), tx.trading_date(bars[-1].dt))
    strategy = CountingLong()
    eng.set_strategy(strategy)
    eng.run()

    r = eng.results()
    first, second = r.trades[0], eng._account.position
    assert (first.exit_dt, first.exit_price, first.exit_tag) == (bars[3].dt, 990, "daily_loss")
    assert [(h.start, h.end) for h in r.halts] == [(bars[3].end_dt, night)]
    # 最多虧到 10:02 的低點：300 點 × 200 = 60,000，加進場的手續費 40 與稅 4
    assert [b.reason for b in r.blocked] == ["今天虧損最多 60,044，超過 50,000，停機到換交易日"]
    assert bars[4].dt not in strategy.calls and night in strategy.calls
    assert second == 1  # 夜盤第一根收完就再買，15:01 開盤成交
