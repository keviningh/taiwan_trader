"""整個引擎接起來跑：策略說一句話，到帳戶裡記了什麼。"""

import random
from collections.abc import Callable
from datetime import date, datetime, timedelta
from itertools import pairwise
from pathlib import Path

import pytest

from engine.account import RoundTrip
from engine.assembly.backtest import BacktestConfig, build_backtest
from engine.assembly.engine import RunResult
from engine.client.client import (
    AccountConfig,
    EquityPoint,
    RequestRecord,
    TradeIssue,
)
from engine.client.oms.order_manager import Blocked
from engine.client.rules.before_close import FlatBeforeClose
from engine.client.rules.daily_loss import DailyLossLimit
from engine.client.rules.position import MaxPosition
from engine.client.rules.rule import Rule
from engine.client.shared.order_intent import (
    ConditionalOrder,
    Cross,
    Leg,
    LimitOrder,
    MarketOrder,
    OrderIntent,
    PriceTouch,
    ReservedOrder,
)
from engine.client.shared.restriction import Limit, RestrictionChange
from engine.client.strategy import Strategy
from engine.data_series.inputs import TimeBars
from engine.messages.market import Bar, Trade
from engine.messages.order.order import Side
from engine.messages.order.request import NewOrder
from engine.reference.fees import Commission, Fees
from engine.source.history_loader import HistoryLoader
from engine.source.replay.trade_reader import BarReader, TradeReader
from tests.engine.samples import TX, GivenTrades

BUY, SELL = Side.BUY, Side.SELL
DAY = date(2026, 7, 7)
NO_LATENCY = timedelta(0)


def at(hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(2026, 7, 7, hour, minute, second)


def trade(dt: datetime, price: float, trading_date: date = DAY) -> Trade:
    return Trade(dt, TX.symbol, trading_date, price, volume=1)


class Scripted(Strategy):
    """每根 K 收完照 `wants` 說的，記下幾點問過它。"""

    def __init__(
        self, period: str, wants: Callable[[Bar, int], list[OrderIntent]]
    ) -> None:
        self.inputs = {"main": TimeBars(period, count=1)}
        self.main = "main"
        self._wants = wants
        self.asked: list[datetime] = []

    def decide(self, market, account):
        bar = market.series("main")[-1]
        self.asked.append(bar.dt)
        return self._wants(bar, account.position)


def plan(period: str, orders: dict[datetime, list[OrderIntent]]) -> Scripted:
    """照時間表下單，沒寫到的時間就是什麼都不要。"""
    return Scripted(period, wants=lambda bar, position: orders.get(bar.dt, []))


def run(
    reader: TradeReader,
    strategy: Strategy,
    risk_rules: list[Rule],
    latency: timedelta,
    storage: Path,
) -> RunResult:
    fees = Fees(Commission(50, by_volume=True), TX.spec)
    backtest = BacktestConfig(
        reader,
        HistoryLoader(storage),
        first_day=None,
        last_day=None,
        slippage_ticks=0,
        latency=latency,
    )
    account = AccountConfig(1_000_000, fees)
    return build_backtest(
        TX, account, strategy, risk_rules, backtest, output=None
    ).run()


def exits(result: RunResult) -> list[tuple[int, datetime, float, str]]:
    return [(t.qty, t.exit_dt, t.exit_price, t.exit_tag) for t in result.round_trips]


def of(result: RunResult, kind: type) -> list:
    return [x for x in result.log if isinstance(x, kind)]


# ---- 逐筆 ----


def test_market_order_round_trip(storage):
    """K 收完下單，成交在下一筆；損益和費用跟手算的一樣。"""
    trades = [
        trade(at(8, 45), 19_990),
        trade(at(8, 50, 3), 20_000),
        trade(at(8, 54), 20_030),
        trade(at(8, 55, 2), 20_050),
    ]
    strategy = plan(
        "m5",
        {
            at(8, 50): [MarketOrder(BUY, 1, tag="entry")],
            at(8, 55): [MarketOrder(SELL, 1, tag="exit")],
        },
    )
    result = run(GivenTrades(trades), strategy, [], NO_LATENCY, storage)
    tax = (20_000 + 20_050) * 200 * 0.00002
    assert result.round_trips == [
        RoundTrip(
            qty=1,
            entry_dt=at(8, 50, 3),
            entry_price=20_000,
            exit_dt=at(8, 55, 2),
            exit_price=20_050,
            gross_pnl=50 * 200,
            commission=100,
            tax=pytest.approx(tax),
            entry_tag="entry",
            exit_tag="exit",
            entry_order_id="1",
            exit_order_id="2",
        )
    ]
    assert result.account.position == 0
    assert result.account.cash == pytest.approx(1_000_000 + 10_000 - 100 - tax)


def test_latency_decides_which_trade_fills(storage):
    """08:50:00 下單，晚 2 秒才到，08:50:01 那一筆趕不上。"""
    trades = [
        trade(at(8, 45), 19_990),
        trade(at(8, 50, 1), 20_000),
        trade(at(8, 50, 3), 20_010),
        trade(at(8, 56), 20_020),
    ]
    strategy = plan(
        "m5", {at(8, 50): [MarketOrder(BUY, 1)], at(8, 55): [MarketOrder(SELL, 1)]}
    )
    latency = timedelta(seconds=2)
    [trip] = run(GivenTrades(trades), strategy, [], latency, storage).round_trips
    assert (trip.entry_dt, trip.entry_price) == (at(8, 50, 3), 20_010)


def test_order_does_not_survive_the_session(storage):
    """夜盤掛的限價單，日盤碰到了也不會成交。"""
    trades = [
        trade(datetime(2026, 7, 6, 15, 1), 20_000),
        trade(at(8, 45), 19_000),
        trade(at(8, 46), 19_000),
    ]
    until_night_close = Scripted(
        "m60",
        wants=lambda bar, position: (
            [LimitOrder(BUY, 1, 19_900)] if bar.dt < at(5, 0) else []
        ),
    )
    result = run(GivenTrades(trades), until_night_close, [], NO_LATENCY, storage)
    assert len(of(result, RequestRecord)) == 1
    assert result.account.commission == 0


def test_reserved_order_fills_at_the_next_open(storage):
    next_open = datetime(2026, 7, 7, 15)
    trades = [
        trade(at(13, 44), 20_000),
        trade(next_open, 20_100, trading_date=date(2026, 7, 8)),
    ]
    strategy = plan("day", {at(13, 45): [ReservedOrder(MarketOrder(BUY, 1))]})
    result = run(GivenTrades(trades), strategy, [], NO_LATENCY, storage)
    assert result.account.position == 1
    assert result.account.unrealized(20_101) == 200  # 成交在開盤第一筆 20,100


# ---- 1 分 K ----


def write_m1(storage: Path, rows: list[tuple]) -> BarReader:
    """一列是（收完的時刻, 開, 高, 低, 收）。"""
    lines = ["date,time,open,high,low,close,volume,turnover,open_interest,trading_date"]
    for dt, o, h, low, c in rows:
        lines.append(f"{dt:%Y%m%d,%H:%M:%S},{o},{h},{low},{c},10,0,0,{DAY:%Y%m%d}")
    path = storage / "csv" / f"{TX.symbol}_m1.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return BarReader(storage / "csv", "m1")


STOP = Leg(PriceTouch(19_950, Cross.DOWN), MarketOrder(SELL, 1, tag="stop"))
TARGET = Leg(PriceTouch(20_050, Cross.UP), LimitOrder(SELL, 1, 20_050, tag="target"))


@pytest.mark.parametrize(
    "third_bar, exit_price, exit_tag",
    [
        ((20_000, 20_010, 19_900, 19_920), 19_950, "stop"),  # 照觸發價，不是最低點
        ((19_930, 19_940, 19_900, 19_920), 19_930, "stop"),  # 跳空：開盤價
        ((20_000, 20_100, 19_990, 20_080), 20_050, "target"),
        ((20_000, 20_100, 19_900, 20_010), 19_950, "stop"),  # 都碰到，先低後高
        ((20_010, 20_100, 19_900, 20_000), 20_050, "target"),  # 都碰到，先高後低
    ],
)
def test_exit_inside_a_bar(storage, third_bar, exit_price, exit_tag):
    """第一根收完買進，第二根成交；第三根碰到停損或停利，另一邊就作廢。"""
    reader = write_m1(
        storage,
        [
            (at(8, 46), 20_000, 20_000, 20_000, 20_000),
            (at(8, 47), 20_000, 20_000, 20_000, 20_000),
            (at(8, 48), *third_bar),
            (at(8, 49), 19_900, 20_100, 19_900, 20_100),
        ],
    )
    either = ConditionalOrder((STOP, TARGET), one_cancels_others=True)
    strategy = plan("m1", {at(8, 46): [MarketOrder(BUY, 1)], at(8, 47): [either]})
    result = run(reader, strategy, [], NO_LATENCY, storage)
    assert exits(result) == [(1, at(8, 47, 59), exit_price, exit_tag)]


# ---- 規則 ----

FLAT = FlatBeforeClose(
    no_new_within=timedelta(minutes=15),
    flatten_within=timedelta(minutes=5),
    sections=frozenset({"day", "night"}),
)


def test_flat_before_close_does_not_wait_for_trades_or_bars(storage):
    """13:40 沒有成交、也沒有 K 收完，到了就送；之後第一筆就平掉。"""
    trades = [
        trade(at(8, 45), 20_000),
        trade(at(9, 46), 20_000),
        trade(at(13, 43), 20_020),
    ]
    strategy = plan("m60", {at(9, 45): [MarketOrder(BUY, 1)]})
    result = run(GivenTrades(trades), strategy, [FLAT], NO_LATENCY, storage)
    assert exits(result) == [(1, at(13, 43), 20_020, "flat_before_close")]
    requests = [r.request for r in of(result, RequestRecord)]
    assert [(r.dt, r.order_id) for r in requests][-1] == (at(13, 40), "2-1")


def test_big_position_is_flattened_in_batches(storage):
    trades = [trade(at(8, 45), 20_000), trade(at(8, 51), 20_000)]
    trades += [trade(at(13, 41, i), 20_010 + i) for i in range(5)]
    strategy = plan("m5", {at(8, 50): [LimitOrder(BUY, 25, 20_000)]})
    result = run(GivenTrades(trades), strategy, [FLAT], NO_LATENCY, storage)
    assert exits(result) == [
        (10, at(13, 41, 0), 20_010, "flat_before_close"),
        (10, at(13, 41, 1), 20_011, "flat_before_close"),
        (5, at(13, 41, 2), 20_012, "flat_before_close"),
    ]


def test_daily_loss_stops_trading_until_the_next_trading_day(storage):
    """虧到 5 萬（250 點）平倉，當天不再問策略；下一個交易日照常。"""
    tomorrow = date(2026, 7, 8)
    trades = [
        trade(at(8, 45), 20_000),
        trade(at(8, 51), 20_000),
        trade(at(8, 52), 19_750),
        trade(at(8, 53), 19_740),
        trade(at(9, 0), 19_700),
        trade(datetime(2026, 7, 7, 15, 0), 19_700, trading_date=tomorrow),
        trade(datetime(2026, 7, 7, 15, 6), 19_710, trading_date=tomorrow),
    ]
    always_long = Scripted(
        "m5",
        wants=lambda bar, position: [] if position else [MarketOrder(BUY, 1)],
    )
    rule = DailyLossLimit(max_loss=50_000)
    result = run(GivenTrades(trades), always_long, [rule], NO_LATENCY, storage)
    assert exits(result) == [(1, at(8, 53), 19_740, "daily_loss")]
    assert always_long.asked[:2] == [at(8, 50), datetime(2026, 7, 7, 15, 5)]
    assert result.account.position == 1  # 隔天夜盤又買了
    changes = of(result, RestrictionChange)
    assert [c.limit for c in changes] == [Limit.FLATTEN, Limit.HALT, None]


def test_refused_order_is_logged(storage):
    trades = [trade(at(8, 45), 20_000), trade(at(8, 51), 20_000)]
    strategy = plan("m5", {at(8, 50): [MarketOrder(BUY, 2)]})
    rules = [MaxPosition(max_position=1)]
    result = run(GivenTrades(trades), strategy, rules, NO_LATENCY, storage)
    [blocked] = of(result, Blocked)
    assert (blocked.dt, blocked.order.qty) == (at(8, 50), 2)
    assert of(result, RequestRecord) == []


# ---- 到期、權益、異常 ----


def test_position_held_to_expiry_is_settled(storage):
    expiry = date(2026, 8, 19)

    def on_expiry(hour: int, minute: int) -> datetime:
        return datetime(2026, 8, 19, hour, minute)

    trades = [
        trade(on_expiry(8, 45), 20_000, trading_date=expiry),
        trade(on_expiry(8, 51), 20_000, trading_date=expiry),
        trade(on_expiry(13, 29), 20_040, trading_date=expiry),
    ]
    strategy = plan("m5", {on_expiry(8, 50): [MarketOrder(SELL, 2)]})
    result = run(GivenTrades(trades), strategy, [], NO_LATENCY, storage)
    assert exits(result) == [(-2, on_expiry(13, 30), 20_040, "settlement")]
    assert result.account.position == 0


def test_equity_is_logged_every_minute_and_at_the_close(storage):
    """還沒有成交過的時候算不出來，不記；夜盤整節沒有成交。"""
    trades = [trade(at(8, 45, 30), 20_000), trade(at(8, 51), 20_000)]
    trades.append(trade(at(13, 44, 30), 20_015))
    strategy = plan("m5", {at(8, 50): [MarketOrder(BUY, 1)]})
    result = run(GivenTrades(trades), strategy, [], NO_LATENCY, storage)
    points = of(result, EquityPoint)
    assert (points[0].dt, points[-1].dt) == (at(8, 46), at(13, 45))
    steps = {b.dt - a.dt for a, b in pairwise(points)}
    assert steps == {timedelta(minutes=1)}
    last = points[-1]
    assert (last.price, last.position) == (20_015, 1)
    assert last.equity - last.cash == pytest.approx(15 * 200)


def test_bad_trades_are_dropped_and_logged(storage):
    trades = [
        trade(at(8, 45), 20_000),
        trade(at(8, 46), 0),
        trade(at(8, 47), 20_010),
    ]
    strategy = plan("m5", {})
    result = run(GivenTrades(trades), strategy, [], NO_LATENCY, storage)
    assert of(result, TradeIssue) == [
        TradeIssue(trades[1], "price or volume is not positive, dropped")
    ]
    assert strategy.asked[0] == at(8, 50)


# ---- 隨便下單也要成立的 ----


def random_trades(rng: random.Random) -> list[Trade]:
    """07-07 整個交易日，平均 20 秒一筆。"""
    trades, price = [], 20_000
    for section in TX.sections_on(DAY):
        dt = section.opens_at
        while dt <= section.closes_at:
            trades.append(trade(dt, price))
            price += rng.randint(-5, 5)
            dt += timedelta(seconds=rng.randint(0, 40))
    return trades


def random_orders(rng: random.Random) -> Callable[[Bar, int], list[OrderIntent]]:
    """每種單各有一半機會出現，口數和價格都亂給。"""

    def wants(bar: Bar, position: int) -> list[OrderIntent]:
        orders = []
        for side in (BUY, SELL):
            away = side * rng.randint(0, 20)
            qty = rng.randint(1, 4)
            cross = Cross.UP if side is BUY else Cross.DOWN
            touch = PriceTouch(bar.close + away, cross)
            orders += [
                MarketOrder(side, qty),
                LimitOrder(side, qty, bar.close - away),
                ConditionalOrder(
                    (Leg(touch, MarketOrder(side, qty)),), one_cancels_others=False
                ),
            ]
        return [o for o in orders if rng.random() < 0.5]

    return wants


@pytest.mark.parametrize("latency", [NO_LATENCY, timedelta(seconds=3)])
@pytest.mark.parametrize("seed", range(3))
def test_random_orders_never_break_the_rules(storage, seed, latency):
    """部位不超過上限、收盤前平掉、帳對得上；同樣的輸入跑兩次一模一樣。"""
    rng = random.Random(seed)
    trades = random_trades(rng)
    orders_seed = rng.random()

    def once() -> RunResult:
        strategy = Scripted("m1", wants=random_orders(random.Random(orders_seed)))
        rules = [MaxPosition(max_position=3), FLAT]
        return run(GivenTrades(trades), strategy, rules, latency, storage)

    result = once()
    points = of(result, EquityPoint)
    assert len(result.round_trips) > 50
    assert max(abs(p.position) for p in points) <= 3
    closing = {s.closes_at for s in TX.sections_on(DAY)}
    at_close = [p.position for p in points if p.dt - latency in closing]
    assert at_close == [0, 0]
    account = result.account
    net = sum(t.gross_pnl - t.commission - t.tax for t in result.round_trips)
    assert account.cash == pytest.approx(account.initial_capital + net)
    sent = [r.request for r in of(result, RequestRecord)]
    ids = [r.order_id for r in sent if isinstance(r, NewOrder)]
    assert len(set(ids)) == len(ids)

    assert once().log == result.log
