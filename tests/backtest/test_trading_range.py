"""
`set_trading_range` 的邊界：交易區間用交易日，兩端都包含 —— 第一天從它的夜盤（前一個交易日 15:00）開始，最後一天
到收盤那一刻為止。這只在區間端點碰到交易日的分界時才看得出來，所以用手刻的 bar 把行為釘住，任何環境都能跑。

`verify_futures.py` 抓得到起點錯一根，但它需要 storage/ 的資料與 WT 基準才跑得動。
"""

from datetime import date, datetime, time

import pytest

from common.products import TaxRates
from core.account import Account, Commission
from core.engine import BacktestEngine, _section_minutes, _warmup_days
from core.execution.risk_manager import RiskManager
from core.instrument import Instrument
from core.market.data import Subscription
from core.sim.broker import SimBroker
from core.sim.exchange import SimExchange
from model.market import Bar, Period, VolumeSpec
from model.order import MarketOrder, OrderSide

from tests.backtest.helpers import FakeHistory, make_bar

# 這裡只驗「哪幾根 bar 的委託會被接受、哪幾根記權益」，價格數值無關緊要。
TX = Instrument("TAIFEX", "TX", contract="HOT")
DAY = date(2026, 8, 4)  # 週二：夜盤從 08-03 15:00 開始


def bar(y, mo, d, h, mi, trading_date) -> Bar:
    return make_bar(datetime(y, mo, d, h, mi), open=100.0, high=200.0, low=1.0, close=100.0,
                    trading_date=trading_date)


PREVIOUS_DAY = [bar(2026, 8, 3, 13, 43, date(2026, 8, 3)), bar(2026, 8, 3, 13, 44, date(2026, 8, 3))]
NIGHT = [bar(2026, 8, 3, 15, m, DAY) for m in range(3)]
DAY_SESSION = [bar(2026, 8, 4, 13, 43, DAY), bar(2026, 8, 4, 13, 44, DAY)]
NEXT_NIGHT = [bar(2026, 8, 4, 15, m, date(2026, 8, 5)) for m in range(2)]
BARS = PREVIOUS_DAY + NIGHT + DAY_SESSION + NEXT_NIGHT


class AlwaysBuy:
    """每根 bar 都掛市價買。要測的是「哪幾根 bar 的委託會被接受」。"""

    subscriptions = [Subscription(Period.parse("m1"), 1, main=True)]

    def decide(self, market, account):
        return [MarketOrder(side=OrderSide.BUY, qty=1)]


class SpyHistory(FakeHistory):
    """記下引擎從哪個交易日開始讀。"""

    def stream(self, since=None):
        self.since = since
        return super().stream(since)


def engine_for(bars, strategy, first=None, last=None):
    history = SpyHistory(TX, bars)
    engine = BacktestEngine(history, Account(0.0, multiplier=1.0, tax=TaxRates(buy=0.0, sell=0.0, sell_daytrade=0.0),
                            commission=Commission(amount=0.0, by_volume=True)),
                            broker=SimBroker(SimExchange(TX)), risk=RiskManager())
    if first:
        engine.set_trading_range(first, last)
    engine.set_strategy(strategy)
    engine.run()
    return engine, history


def run_range(first, last):
    """跑一次，回傳 (成交的時間點清單, 權益曲線的時間點清單)。"""
    account = Account(
        0.0,
        multiplier=1.0,
        tax=TaxRates(buy=0.0, sell=0.0, sell_daytrade=0.0),
        commission=Commission(amount=0.0, by_volume=True),
    )
    fills = []
    original = account.apply_fill

    def spy(dt, price, qty, notional_price=None, **kw):
        fills.append(dt)
        original(dt, price, qty, notional_price, **kw)

    account.apply_fill = spy

    engine = BacktestEngine(
        FakeHistory(TX, BARS),
        account,
        broker=SimBroker(SimExchange(TX)),
        risk=RiskManager(),
    )
    engine.set_trading_range(first, last)
    engine.set_strategy(AlwaysBuy())
    engine.run()
    return fills, [p.dt for p in engine.results().equity_curve]


def test_first_day_starts_with_its_night_session():
    """
    交易日 08-04 從夜盤 08-03 15:00 開始：15:00 那根收完就能下單，下一根成交。前一個交易日的 bar 不交易、不記權益
    —— 日盤最後一根（13:44）在 15:00 之前收，它的宣告在區間之外。
    """
    fills, curve = run_range(DAY, DAY)
    assert curve[0] == NIGHT[0].dt
    assert fills[0] == NIGHT[1].dt


def test_last_day_ends_at_its_close():
    """最後一天到收盤：13:44 那根照常成交、記權益；下一個交易日的夜盤不處理。"""
    fills, curve = run_range(DAY, DAY)
    assert curve[-1] == DAY_SESSION[-1].dt
    assert DAY_SESSION[-1].dt in fills
    assert not set(b.dt for b in NEXT_NIGHT) & set(curve)


def test_range_wider_than_the_data_is_harmless():
    fills, curve = run_range(date(2026, 7, 27), date(2026, 8, 10))
    assert len(curve) == len(BARS)
    assert fills


def test_ends_on_closed_days_snap_inward():
    """
    寫到週末就往內找，結果不超出寫的範圍：08-02（日）~ 08-09（日）是 08-03 ~ 08-07 這五個交易日 ——
    起點是 08-03 的夜盤（前一個交易日 07-31 的 15:00），不是往外找到 07-31 那一天。
    """
    engine, _ = engine_for(BARS, AlwaysBuy(), date(2026, 8, 2), date(2026, 8, 9))
    assert (engine._trade_start, engine._trade_end) == (datetime(2026, 7, 31, 15, 0), datetime(2026, 8, 7, 13, 44))


@pytest.mark.parametrize("first, last", [(date(2026, 8, 1), date(2026, 8, 2)), (DAY, date(2026, 8, 3))],
                         ids=["weekend_only", "first_after_last"])
def test_a_range_without_trading_days_is_rejected(first, last):
    with pytest.raises(ValueError, match="之間沒有交易日"):
        engine_for(BARS, AlwaysBuy(), first, last)


# ---------------------------------------------------------------- 暖身：從第一天往前讀幾個交易日

STK = Instrument("TWSE", "STK", contract="2330")
M1, M5, D = Period.parse("m1"), Period.parse("m5"), Period.parse("d")


@pytest.mark.parametrize(
    "subscriptions, session, days",
    [
        ([Subscription(M1, 50, main=True)], TX.session, 2),  # 不到一天，再多留一天
        ([Subscription(M1, 1140, main=True), Subscription(D, 1)], TX.session, 2),  # 台指期一天 1140 分鐘
        ([Subscription(M1, 1, main=True), Subscription(D, 5)], TX.session, 6),  # 日線一根一天，取最多的
        ([Subscription(D, 21, main=True)], STK.session, 22),
        ([Subscription(M5, 300, main=True)], STK.session, 7),  # 1500 分鐘 ÷ 股票一天 270 分鐘，進位 6
        ([Subscription(VolumeSpec(100), 50, main=True)], TX.session, 2),  # 量別沒有長度，當一天
    ],
    ids=["m1x50", "m1x1140", "d5", "stock_d21", "stock_m5x300", "volume"],
)
def test_warmup_days_come_from_the_subscriptions(subscriptions, session, days):
    assert _warmup_days(subscriptions, session) == days


def test_section_minutes_wrap_past_midnight():
    assert _section_minutes(time(15, 0), time(5, 0)) == 840  # 夜盤跨過午夜
    assert _section_minutes(time(8, 45), time(13, 45)) == 300
    assert _section_minutes(time(0), time(0)) == 24 * 60  # 一整天的一節


def test_engine_reads_from_the_warmup_start():
    """m1 一根：暖身 2 天，從第一天 08-04 往前兩個交易日（07-31）開始讀；沒設交易區間就從頭讀。"""
    _, ranged = engine_for(BARS, AlwaysBuy(), DAY, DAY)
    _, whole = engine_for(BARS, AlwaysBuy())
    assert (ranged.since, whole.since) == (date(2026, 7, 31), None)


class NeedsTwoDays(AlwaysBuy):
    subscriptions = [Subscription(Period.parse("m1"), 1, main=True), Subscription(Period.parse("d"), 2)]


def test_data_starting_too_late_only_delays_trading():
    """資料只有第一天：日線湊不滿兩根，策略一直沒暖身完 —— 照樣跑完、權益照記，只是不交易，不報錯。"""
    engine, _ = engine_for(NIGHT + DAY_SESSION, NeedsTwoDays(), DAY, DAY)
    result = engine.results()
    assert (result.trades, len(result.equity_curve)) == ([], len(NIGHT + DAY_SESSION))

