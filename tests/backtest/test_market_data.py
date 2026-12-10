"""
`core.market.data.MarketData` 與它跟引擎的接縫 —— TODO [2.3] 階段二。

**為什麼需要這支**：既有的測試策略全部只訂 `m1 x 1`（單一週期、main = base、一根就
暖），所以「只在 main 推進時呼叫」「要等全部訂閱都暖好」「任何週期推進都算 main」
這些差異在它們眼裡完全一樣 —— 變異測試 6 個只抓到 1 個。要有多週期、main != base、
以及資料不夠的案例才驗得到。
"""

from datetime import date, datetime, time, timedelta

import pytest
from core.account import Account, Commission
from core.engine import BacktestEngine
from core.execution.risk_manager import RiskManager
from core.instrument import Instrument
from core.market.data import MarketData, Subscription
from core.sim.broker import SimBroker
from core.sim.exchange import SimExchange
from model.market import Period, Tick, VolumeSpec
from model.order import Cross, MarketOrder, OrderSide, TouchOrder

from tests.backtest.helpers import TW_FUTURES, FakeHistory, make_bar, no_section

M1, M5, D = (Period.parse(x) for x in ("m1", "m5", "d"))
TICK = Period.parse("tick")
TD = date(2026, 7, 6)
V1K = VolumeSpec(1000)


@pytest.fixture(scope="module")
def tx() -> Instrument:
    return Instrument("TAIFEX", "TX", contract="HOT")


def bars(n: int, *, start=datetime(2026, 7, 6, 10, 0)):
    return [
        make_bar(start + timedelta(minutes=i), open=100, high=101, low=99, close=100)
        for i in range(n)
    ]


# ---------------------------------------------------------------- 建構時驗證


@pytest.mark.parametrize(
    "base,subs,match",
    [
        (M1, [], "至少要訂閱"),
        (M1, [Subscription(M1, 30, name="x"), Subscription(M5, 12, name="x")], "名稱重複"),
        (M1, [Subscription(M5, 12, name="a"), Subscription(M5, 30, name="b")], "訂了兩次"),
        (M1, [Subscription(M1, 30, main=True), Subscription(M5, 12, main=True)], "main 只能有一個"),
        (M1, [Subscription(M1, 30), Subscription(D, 20)], "沒有標 main"),  # 不再預設用 base
        (M5, [Subscription(M1, 30)], "彙總不出"),
        (M1, [Subscription(M1, 0)], "count 要是正數"),
    ],
    ids=["empty", "dup_name", "dup_period", "two_mains", "no_main",
         "finer", "zero_count"],
)
def test_bad_subscriptions_fail_when_wired(base, subs, match):
    """
    訂了不可能的東西要在接線時就炸，不是跑到一半才炸。單一訂閱的錯在 `add`，
    看整組的（一個都沒訂、沒標 main 又沒訂 base）在 `seal`。
    """
    m = MarketData(base, section_at=TW_FUTURES.section_at, day_end=TW_FUTURES.day_end)  # 訂日線要有收盤
    with pytest.raises(ValueError, match=match):
        m.add(subs)
        m.seal()


def test_main_may_be_declared_without_subscribing_the_base():
    """
    「引擎跑 m1，但只在日線收完時呼叫我」是合法設定。回歸測試：`main` 的解析原本
    寫成 `next(gen, next(...))`，而 **Python 的 default 參數是急切求值的** ——
    這個設定會炸 `StopIteration`。
    """
    m = MarketData(M1, section_at=TW_FUTURES.section_at, day_end=TW_FUTURES.day_end)  # 訂日線要有收盤
    m.add([Subscription(D, 3, main=True)])
    m.seal()
    assert m.main == "d"


def test_cannot_add_once_running():
    """中途訂閱會造成前視或暖身空洞（決策 #23）—— 開始餵資料之後就不能再加。"""
    m = MarketData(M1, section_at=no_section, day_end=TW_FUTURES.day_end)
    m.add([Subscription(M1, 5, main=True)])
    m.seal()
    m.push(bars(1)[0])
    with pytest.raises(ValueError, match="運行中"):
        m.add([Subscription(M5, 2)])


def test_name_defaults_to_the_period_label():
    assert Subscription(M5, 12).key == "m5"
    assert Subscription(M5, 12, name="slow").key == "slow"


def test_bars_rejects_an_unsubscribed_name():
    m = MarketData(M1, section_at=no_section, day_end=TW_FUTURES.day_end)
    m.add([Subscription(M1, 5, main=True, name="fast")])
    m.seal()
    with pytest.raises(KeyError, match="沒有訂閱"):
        m.bars("m1")


# ---------------------------------------------------------------- 推進與暖身


def test_push_returns_only_what_main_closed():
    """
    其他週期收根**不算** main 推進 —— 否則 main = m5 的策略會被每根 m1 叫到，
    等於 main 這個概念不存在。回傳的是 main 剛收的那根，引擎拿它的時間決策。
    """
    m = MarketData(M1, section_at=no_section, day_end=TW_FUTURES.day_end)
    m.add([Subscription(M1, 30), Subscription(M5, 12, main=True)])
    m.seal()
    for bar in bars(4):  # 10:00~10:03：m1 每根都收，m5 一根都沒收
        assert m.push(bar) is None
    closed = m.push(bars(5)[4])  # 10:04 填滿 [10:00, 10:05)
    assert closed is m.bars("m5")[-1]
    assert (closed.dt, closed.end_dt) == (datetime(2026, 7, 6, 10, 0), datetime(2026, 7, 6, 10, 5))


def test_warm_waits_for_every_subscription_not_just_one():
    """
    `all` 不是 `any` —— 用 `any` 的話策略會在細週期剛暖好時就被呼叫，而粗週期還是
    短視窗，指標算出來是錯的**而且不報錯**。
    """
    m = MarketData(M1, section_at=no_section, day_end=TW_FUTURES.day_end)
    m.add([Subscription(M1, 2, main=True), Subscription(M5, 2)])
    m.seal()
    seen_m1_full_but_not_warm = False
    for bar in bars(12):
        m.push(bar)
        if len(m.bars("m1")) == 2 and not m.warm:
            seen_m1_full_but_not_warm = True
    assert seen_m1_full_but_not_warm, "m1 先暖好那段沒出現，測試前提不成立"
    assert m.warm


# ---------------------------------------------------------------- 跟引擎的接縫


class _Recorder:
    """記下自己被呼叫的時間點；不下單，所以不影響權益。"""

    def __init__(self, subs: list[Subscription]) -> None:
        self.subscriptions = subs
        self.calls: list[datetime] = []

    def decide(self, market, account):
        self.calls.append(market.bars(market.main)[-1].dt)
        return []


def test_engine_calls_the_strategy_only_when_main_advances(tx):
    """main = m5 時，68 根 m1 只該呼叫 m5 收根的那幾次。"""
    data = bars(68)
    strat = _Recorder([Subscription(M1, 5), Subscription(M5, 3, main=True)])
    eng = BacktestEngine(
        FakeHistory(tx, data),
        Account(0.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key)),
        broker=SimBroker(SimExchange(tx)),
        risk=RiskManager(),
    )
    eng.set_strategy(strat)
    eng.run()

    assert len(strat.calls) < len(data) / 4, "呼叫次數接近 bar 數 -> 沒有照 main 節流"
    assert all(t.minute % 5 == 0 for t in strat.calls)  # 都是 m5 視窗起點


def test_engine_does_not_call_the_strategy_before_every_subscription_is_warm(tx):
    data = bars(40)
    strat = _Recorder([Subscription(M1, 3, main=True), Subscription(M5, 4)])
    eng = BacktestEngine(
        FakeHistory(tx, data),
        Account(0.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key)),
        broker=SimBroker(SimExchange(tx)),
        risk=RiskManager(),
    )
    eng.set_strategy(strat)
    eng.run()

    # m5 x 4 要 20 根 m1 才湊滿，所以第一次呼叫不可能早於那之後
    assert strat.calls[0] >= data[19].dt


def test_engine_feeds_market_data_every_bar(tx):
    """
    彙總器**每根都要餵**，不論策略這根會不會被叫到 —— 少餵一根，粗週期的 OHLC
    就少一根的高低，而且不報錯。
    """
    data = bars(30)
    strat = _Recorder([Subscription(M1, 5), Subscription(M5, 2, main=True)])
    eng = BacktestEngine(
        FakeHistory(tx, data),
        Account(0.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key)),
        broker=SimBroker(SimExchange(tx)),
        risk=RiskManager(),
    )
    eng.set_strategy(strat)
    eng.run()

    m5 = strat.calls  # 每 5 根一次
    assert len(m5) >= 4
    assert (m5[-1] - m5[-2]) == timedelta(minutes=5)


def test_strategy_reads_position_through_the_account_port(tx):
    """
    整合之後 `decide` 收的是 `(market, account)` —— 部位從 `account.position` 來，
    不再是第二個位置參數。
    """
    seen = []

    class Flip:
        subscriptions = [Subscription(M1, 1, main=True)]

        def decide(self, market, account):
            seen.append(account.position)
            side = OrderSide.BUY if account.position == 0 else OrderSide.SELL
            return [MarketOrder(side=side, qty=1)]

    eng = BacktestEngine(
        FakeHistory(tx, bars(6)),
        Account(500_000.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key)),
        broker=SimBroker(SimExchange(tx)),
        risk=RiskManager(),
    )
    eng.set_strategy(Flip())
    eng.run()

    assert set(seen) == {0, 1}, f"部位沒有在 0/1 之間翻轉：{seen}"


def test_engine_refuses_to_run_without_a_strategy(tx):
    """
    沒接策略時 `MarketData` 還沒建，`run()` 會在 `market.push` 上拋
    `AttributeError: 'NoneType'` —— 換成講得出原因的錯。
    """
    eng = BacktestEngine(
        FakeHistory(tx, bars(5)),
        Account(0.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key)),
        broker=SimBroker(SimExchange(tx)),
        risk=RiskManager(),
    )
    with pytest.raises(ValueError, match="set_strategy"):
        eng.run()


# ---------------------------------------------------------------- 量別訂閱


def test_volume_spec_label_is_the_default_name():
    assert V1K.label == "v1000"
    assert Subscription(V1K, 10).key == "v1000"
    assert Subscription(V1K, 10, name="fast").key == "fast"


def test_volume_subscription_requires_a_tick_base():
    """
    `VolumeAggregator` 只讀 `.price`，所以餵 Bar 會在迴圈深處 `AttributeError`。
    而比 tick 粗的底料本來就會讓量別 bar 靜默退化（決策 #22），所以在建構時擋。
    """
    with pytest.raises(ValueError, match="需要 base 是 tick"):
        m = MarketData(M1, section_at=no_section, day_end=TW_FUTURES.day_end)
        m.add([Subscription(M1, 5, main=True), Subscription(V1K, 10)])
        m.seal()


def test_two_volume_subscriptions_with_the_same_threshold_collide():
    """預設名稱是 `v{threshold}`，所以同門檻會撞名 —— 要兩種長度就自己命名。"""
    with pytest.raises(ValueError, match="名稱重複"):
        m = MarketData(TICK, section_at=no_section, day_end=TW_FUTURES.day_end)
        m.add([Subscription(V1K, 5, main=True), Subscription(V1K, 9)])
        m.seal()

    m = MarketData(TICK, section_at=no_section, day_end=TW_FUTURES.day_end)
    m.add([
        Subscription(V1K, 5, main=True, name="fast"),
        Subscription(V1K, 9, name="slow"),
    ])
    m.seal()
    assert m.main == "fast"


def test_duplicate_period_check_ignores_volume_specs():
    """週期重複的檢查只該看時間訂閱 —— 量別沒有 period 可比。"""
    m = MarketData(TICK, section_at=no_section, day_end=TW_FUTURES.day_end)
    m.add([
        Subscription(M1, 5, main=True),
        Subscription(V1K, 3),
        Subscription(VolumeSpec(5000), 2),
    ])
    m.seal()
    assert sorted(m._aggs) == ["m1", "v1000", "v5000"]


def test_time_and_volume_subscriptions_coexist():
    """
    混訂時兩種彙總器並行、`bars(name)` 介面不變 —— 那是「鍵用名字不用週期」
    （決策 #25）換到的東西。
    """
    ticks = [
        Tick(
            dt=datetime(2026, 7, 6, 10, 0) + timedelta(seconds=i),
            price=100.0 + (i % 3),
            volume=10.0,
            trading_date=TD,
        )
        for i in range(180)  # 跨 3 分鐘，m1 才收得完；180 x 10 口 = 1 根 v1000
    ]
    m = MarketData(TICK, section_at=no_section, day_end=TW_FUTURES.day_end)
    m.add([Subscription(M1, 2, main=True), Subscription(V1K, 2)])
    m.seal()
    for t in ticks:
        m.push(t)

    assert len(m.bars("m1")) == 2  # 10:00 與 10:01 收完，10:02 還在進行中
    assert len(m.bars("v1000")) == 1
    assert all(b.volume >= 1000 for b in m.bars("v1000"))


def test_volume_subscription_can_drive_the_callbacks():
    """量別 bar 驅動策略是正當用法 —— 那正是量別取樣存在的理由。"""
    m = MarketData(TICK, section_at=no_section, day_end=TW_FUTURES.day_end)
    m.add([Subscription(M1, 1), Subscription(V1K, 1, main=True)])
    m.seal()
    advanced = 0
    for i in range(300):
        closed = m.push(
            Tick(
                dt=datetime(2026, 7, 6, 10, 0) + timedelta(seconds=i),
                price=100.0,
                volume=10.0,
                trading_date=TD,
            )
        )
        if closed is not None:
            advanced += 1
    assert advanced == 3  # 300 x 10 口 / 1000 = 3 根


# ---------------------------------------------------------------- 委託簿（[2.1] 步驟 1）


def test_strategy_returns_a_list_and_empty_means_no_order(tx):
    """
    `decide` 的回傳型別從 `Order | None` 變成 `list[Order]`（決策 #27）。
    空 list 等於原本的 `None` —— 這一步要行為中性，`verify_futures.py` 四階段是證明。
    """
    seen = []

    class Watch:
        subscriptions = [Subscription(M1, 1, main=True)]

        def decide(self, market, account):
            seen.append(account.position)
            return [] if account.position else [
                MarketOrder(side=OrderSide.BUY, qty=1)
            ]

    acc = Account(500_000.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key))
    eng = BacktestEngine(
        FakeHistory(tx, bars(6)),
        acc,
        broker=SimBroker(SimExchange(tx)),
        risk=RiskManager(),
    )
    eng.set_strategy(Watch())
    eng.run()

    assert acc.position == 1  # 買了一次就停手 -> 空 list 真的是「不掛單」
    assert len(acc.trades) == 0


def _spiky_bars(spike_at: int, n: int = 14):
    """只有第 `spike_at` 根的 high 衝到 200，其餘都在 100 附近。"""
    return [
        make_bar(
            datetime(2026, 7, 6, 10, 0) + timedelta(minutes=i),
            open=100,
            high=200 if i == spike_at else 101,
            low=99,
            close=100,
        )
        for i in range(n)
    ]


def test_unfilled_order_survives_bars_where_the_strategy_is_not_called(tx):
    """
    `main != base` 時策略不是每根都被呼叫（決策 #7 的修正），所以委託必須**跨根存活**。
    把沒成交的單丟掉 = 每根自動撤單 —— 而 `main = base` 的測試抓不到那個，因為那時
    委託每根都會被重新宣告。
    """

    class BuyStop:
        subscriptions = [Subscription(M1, 1), Subscription(M5, 1, main=True)]

        def decide(self, market, account):
            if account.position:
                return []
            return [
                TouchOrder(
                    trigger=150.0,
                    cross=Cross.UP,
                    order=MarketOrder(side=OrderSide.BUY, qty=1),
                )
            ]

    acc = Account(500_000.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key))
    data = _spiky_bars(spike_at=6)  # 策略在 index 4 被呼叫，尖峰在 6 -> 中間隔兩根
    eng = BacktestEngine(
        FakeHistory(tx, data),
        acc,
        broker=SimBroker(SimExchange(tx)),
        risk=RiskManager(),
    )
    eng.set_strategy(BuyStop())
    eng.run()

    assert acc.position == 1, "委託沒活到尖峰那根 -> 被當成每根自動撤單"
    assert acc._lots[0].entry_dt == data[6].dt


def test_filled_order_is_removed_from_the_book(tx):
    """
    成交後要從委託簿移除，否則同一張會被重複成交。`main = base` 時抓不到 ——
    那時策略每根都被呼叫、`book` 整個被取代，所以殘留的單沒有第二次機會。
    """

    class AlwaysBuy:
        subscriptions = [Subscription(M1, 1), Subscription(M5, 1, main=True)]

        def decide(self, market, account):
            return [MarketOrder(side=OrderSide.BUY, qty=1)]

    acc = Account(500_000.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key))
    data = _spiky_bars(spike_at=-1)
    eng = BacktestEngine(
        FakeHistory(tx, data),
        acc,
        broker=SimBroker(SimExchange(tx)),
        risk=RiskManager(),
    )
    eng.set_strategy(AlwaysBuy())
    eng.run()

    # 策略在 index 4 / 9 被呼叫（m5 視窗填滿），各掛一張市價單、各成交一次。
    assert acc.position == 2, f"成交了 {acc.position} 次，不是 2 -> 委託重複成交或累積"


def test_redeclaring_replaces_the_book_instead_of_accumulating(tx):
    """
    宣告式模型是「取代」不是「追加」—— 策略回傳的是**它想要的完整集合**（決策 #23 的 C）。
    追加的話同一張停損會在簿上疊兩份、同一根 bar 成交兩次，部位變兩倍而且不報錯。

    要抓到它必須讓委託**活過一次策略呼叫**（尖峰在 index 11、策略在 4 與 9 被呼叫），
    否則簿在重新宣告前就已經空了，疊加看不出來。
    """

    class BuyStop:
        subscriptions = [Subscription(M1, 1), Subscription(M5, 1, main=True)]

        def decide(self, market, account):
            if account.position:
                return []
            return [
                TouchOrder(
                    trigger=150.0,
                    cross=Cross.UP,
                    order=MarketOrder(side=OrderSide.BUY, qty=1),
                )
            ]

    acc = Account(500_000.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key))
    data = _spiky_bars(spike_at=11)
    eng = BacktestEngine(
        FakeHistory(tx, data),
        acc,
        broker=SimBroker(SimExchange(tx)),
        risk=RiskManager(),
    )
    eng.set_strategy(BuyStop())
    eng.run()

    assert acc.position == 1, f"成交 {acc.position} 口 -> 委託在簿上疊了多份"


def test_sessions_reach_the_time_aggregators():
    """接縫：MarketData 收到的交易時段要交給每個時間彙總器，否則 tick base 會多一根 13:45。"""
    m = MarketData(TICK, section_at=TW_FUTURES.section_at, day_end=TW_FUTURES.day_end)
    m.add([Subscription(M1, 5, main=True)])
    m.seal()
    for dt, td in [(datetime(2026, 7, 6, 13, 44, 30), TD), (datetime(2026, 7, 6, 13, 45), TD),
                   (datetime(2026, 7, 6, 15, 0), date(2026, 7, 7))]:
        m.push(Tick(dt=dt, price=100.0, volume=1.0, trading_date=td))
    assert [b.dt.time() for b in m.bars("m1")] == [time(13, 44)]


# ---------------------------------------------------------------- 時鐘（決策 #36）


@pytest.mark.parametrize("main, flagged", [("m1", True), ("m5", False)])
def test_clock_closes_the_earliest_deadline_and_flags_only_main(main, flagged):
    """
    `next_deadline` 是所有進行中 bar 裡最早的那個；`advance` 收掉到期的，而只有 main 收了
    才回傳那根 —— 引擎靠它決定要不要叫策略。
    """
    m = MarketData(TICK, section_at=TW_FUTURES.section_at, day_end=TW_FUTURES.day_end)
    m.add([Subscription(M1, 5, main=main == "m1"), Subscription(M5, 5, main=main == "m5")])
    m.seal()
    m.push(Tick(trading_date=TD, dt=datetime(2026, 7, 6, 10, 0, 10), price=100.0, volume=1.0))
    assert m.next_deadline == datetime(2026, 7, 6, 10, 1)

    closed = m.advance(datetime(2026, 7, 6, 10, 1))
    assert len(m.bars("m1")) == 1 and m.bars("m5") == []
    assert (closed is not None) is flagged
    assert m.next_deadline == datetime(2026, 7, 6, 10, 5)
