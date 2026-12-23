"""
對齊網格（`Order.aligned` + `Instrument.snap`）與復權係數的測試 —— TODO 的 [1.8]。
對齊在客戶端：OMS 比對前先把策略宣告的單貼回網格（實盤也要客戶端自己取整）。

背景：HOT 是回頭復權的連續序列，所以**合法的價位不是整數**。RAW 的 tick=1 換算到
HOT 是 `1 × factor`（≈1.0029），而且整條網格是偏移的。策略自己算出來的軌位
（`openpx + k1 × range_`）落在網格外，等於讓委託成交在一個從來沒有成交過的價位上。

兩件最容易錯的事，各有專門的測試：
  1. 係數是**分段**的，而且要用**交易日**查 —— 夜盤 15:00 的 bar 掛鐘還在前一天，
     但它屬於隔天的交易日。基準區間 08-01~08-31 本身就橫跨 08/20 的換月點。
  2. **只對齊委託價、不對齊成交價**。`bar.open` 來自資料、已經在網格上；再對齊一次
     會讓市價單偏離 WT 讀到的同一份 csv，四階段對帳的階段三會全毀。
"""

import math
from datetime import date, datetime, timedelta
from functools import partial

import pytest
from core.account import Account, Commission
from core.engine import BacktestEngine
from core.execution.risk_manager import RiskManager
from core.instrument import Instrument
from core.market.bars import CSV_DIR
from core.market.history import MarketHistory
from core.market.data import Subscription
from core.sim.broker import SimBroker
from core.sim.exchange import SimExchange
from model.market import Period
from model.order import Cross, LimitOrder, MarketOrder, OCAOrder, OrderSide, TouchOrder

from tests.backtest.helpers import FakeHistory, make_bar, needs_market_data

TICK = 1.0  # TX 的跳動（RAW 空間）
BUY, SELL = OrderSide.BUY, OrderSide.SELL
LIMIT, STOP = "limit", "stop"


@pytest.fixture(scope="module")
def tx() -> Instrument:
    return Instrument("TAIFEX", "TX", contract="HOT")


@pytest.fixture(scope="module")
def factors(tx):
    return tx.rollovers.factors


@pytest.fixture(scope="module")
def closed_days(tx):
    return tx.calendar.closed_days


def lookup(td, table) -> float:
    """
    用合成係數表查係數。`Instrument.factor_for` 只認自己排程裡的 `factors`，所以把
    快取塞成指定的表再查 —— 驗的是查表邏輯，不是某份資料的數值。
    """
    inst = Instrument("TAIFEX", "TX", contract="HOT")
    inst.rollovers.factors = table
    return inst.factor_for(td)


def factor_at(dt: datetime, tx: Instrument) -> float:
    """某根 bar 該用的復權係數。走**交易日**而不是掛鐘日期，那正是重點。"""
    return tx.factor_for(tx.trading_date(dt))


# 釘住具體數值的個案一律用這張**合成**表，不要用真實的 rollovers.json。
#
# 理由：復權是乘法且錨定最新合約，所以**每次換月，整條歷史係數都會被重新縮放**。
# 真實資料一更新，寫死的數字與「最後一段是 1.0」這類假設就會全部失效 —— 實際發生過
# （2026-09-18 多了 09-17 的換月，4 條測試同時紅）。
# 測試要驗的是**邏輯**，不是某份資料快照下的數值。
FAKE_FACTORS = [
    (date(2026, 8, 1), 1.01),  # td <  08-01        -> 1.01
    (date(2026, 8, 20), 0.99),  # 08-01 <= td < 08-20 -> 0.99
]  # td >= 08-20 -> 1.0（尾端恆等，這是 hot_factor_for 的定義）


# ---------------------------------------------------------------- 係數表


@needs_market_data
def test_factor_table_matches_the_hot_file(tx):
    """
    這條是**防分岔**的：係數規則只有一份（common.rollover），但算到哪一天不同 —— HOT csv 算到
    1 分 K 的最後一天，`Instrument.rollovers` 算到日曆核對過的那天。兩者靠 market_updater 只把
    1 分 K 建到核對過的那天才會一樣；HOT csv 沒跟著更新時這條變紅燈：每個合約的 1 分 K 照換月排程
    接起來，每一根乘上當天的係數，都要等於 HOT 那一根。
    """
    hot = MarketHistory(tx, period="m1")._bars.bars
    rows = []  # 每天只取那天用的合約；不看 HOT 有哪些天，HOT 少了天數才抓得到
    for path in sorted(CSV_DIR.glob("TAIFEX.TX.[0-9]*_m1.csv")):
        contract = path.name.split("_")[0].rsplit(".", 1)[1]  # "202608"
        for line in path.read_text(encoding="utf-8").splitlines()[1:]:
            td = datetime.strptime(line.rsplit(",", 1)[1], "%Y%m%d").date()
            if tx.contract_on(td) == contract:
                rows.append((td, line))
    rows.sort(key=lambda r: r[0])  # 同一天內照時間，sort 是穩定的
    raw = [line for _, line in rows]
    assert len(raw) == len(hot)
    for line, b in zip(raw, hot):
        _, _, o, h, low, c, *_ = line.split(",")
        f = tx.factor_for(b.trading_date)
        assert (b.open, b.high, b.low, b.close) == tuple(
            round(float(x) * f, 2) for x in (o, h, low, c)
        ), b.dt


def test_factor_segments_are_piecewise():
    """
    係數是分段的，而且方向可能相反（放大 -> 縮小 -> 恆等）。用合成表釘數值。
    `switch_date` 是**該段的結束**：`td < switch_date` 才回那一段。
    """
    assert lookup(date(2026, 7, 10), FAKE_FACTORS) == pytest.approx(1.01)
    assert lookup(date(2026, 8, 19), FAKE_FACTORS) == pytest.approx(0.99)
    assert lookup(date(2026, 8, 20), FAKE_FACTORS) == 1.0  # 邊界：含當日
    assert lookup(date(2026, 9, 1), FAKE_FACTORS) == 1.0


def test_real_factor_table_is_piecewise_and_ends_at_one(factors):
    """
    對**真實**資料只驗結構，不驗數值 —— 數值會隨換月整條變。

    結構性質：至少兩段、日期遞增、最後一個換月日之後恆為 1.0（最新合約不動，
    歷史被縮放去接它，見 Design 決策 #11）。
    """
    assert len(factors) >= 2
    dates = [d for d, _ in factors]
    assert dates == sorted(dates)

    last_switch = dates[-1]
    assert lookup(last_switch, factors) == 1.0
    assert lookup(last_switch + timedelta(days=365), factors) == 1.0
    # 最後一段之前不是 1.0，否則「分段」這件事就沒發生
    assert lookup(last_switch - timedelta(days=1), factors) != 1.0


def test_factor_lookup_is_by_trading_date_not_wall_clock(tx):
    """
    08/19 15:00 的夜盤 bar 掛鐘還在 08/19，但交易日是 08/20 —— 換月已經發生，
    係數該是 1.0。用掛鐘日期查會拿到 0.998117，對齊後偏差從 0.005 點暴增到 0.5 點。
    """
    night = datetime(2026, 8, 19, 15, 0)
    assert tx.trading_date(night) == date(2026, 8, 20)
    # 合成表刻意把換月點放在 08-20，讓這個差異釘得住數值
    assert lookup(tx.trading_date(night), FAKE_FACTORS) == 1.0
    assert lookup(night.date(), FAKE_FACTORS) == pytest.approx(0.99)  # 錯的那個


# ---------------------------------------------------------------- 對齊


def snap_on(td: date, table=None, inst: Instrument | None = None):
    """
    某個交易日的網格（`Instrument.snap` 填好交易日）。要釘數值時把係數快取塞成合成表，
    跟 `lookup` 同一招。
    """
    inst = inst or Instrument("TAIFEX", "TX", contract="HOT")
    if table is not None:
        inst.rollovers.factors = table
    return partial(inst.snap, trading_date=td)


def price_of(order) -> float:
    """這張單被對齊的那個價：停損是觸發價，限價是委託價。"""
    return order.trigger if isinstance(order, TouchOrder) else order.price


def make_order(side, kind, price, tag=""):
    if kind == STOP:
        return TouchOrder(
            trigger=price,
            cross=Cross.UP if side == OrderSide.BUY else Cross.DOWN,
            order=MarketOrder(side=side, qty=1, tag=tag),
        )
    return LimitOrder(side=side, qty=1, price=price, tag=tag)


D = date(2026, 8, 3)  # 落在非 1 的係數段


def test_market_order_is_untouched():
    """市價單沒有委託價，而且成交在 bar.open —— 那是資料本身的價，不該動。"""
    o = MarketOrder(side=BUY, qty=1)
    assert o.aligned(snap_on(D)) is o


def test_alignment_preserves_the_tag():
    """
    對齊只該動價格。`tag` 是「這張單是哪條規則下的」，貼回網格不會改變那件事 ——
    掉了的話 `Trade.entry_tag` / `exit_tag` 就永遠是空的，而且不會有任何錯誤。
    """
    for kind in (STOP, LIMIT):
        o = make_order(BUY, kind, 46003.579, tag="enterlong")
        aligned = o.aligned(snap_on(D))
        assert price_of(aligned) != price_of(o)  # 真的被貼過
        assert aligned.tag == "enterlong"


def test_non_continuous_contract_aligns_to_its_own_ticks():
    """
    非連續合約（個股）沒有復權，係數是 1，直接照跳動表對齊；個股是分級跳動，照價格所在那一級
    （1000 元以上一跳 5 元）。
    """
    stk = Instrument("TWSE", "STK", contract="2330")
    o = make_order(BUY, STOP, 1102.3)
    assert o.aligned(snap_on(D, inst=stk)).trigger == 1105.0  # 突破追價往上


@pytest.mark.parametrize(
    "side,kind,expect_up",
    [
        (BUY, STOP, True),    # 突破追價：只能吃下一個更高的網格點
        (SELL, STOP, False),  # 跌破：只能賣到下一個更低的
        (BUY, LIMIT, False),  # 掛更低 -> 更難成交
        (SELL, LIMIT, True),  # 掛更高 -> 更難成交
    ],
    ids=["stop_buy_up", "stop_sell_down", "limit_buy_down", "limit_sell_up"],
)
def test_rounding_direction_is_always_unfavourable(tx, side, kind, expect_up):
    """
    取整一律選「對自己不利的那一邊」（決策 #13 的保守性），而這剛好跟物理一致。
    """
    f = tx.factor_for(D)
    price = 46000.5 * f  # 刻意落在兩個網格點正中間附近
    aligned = make_order(side, kind, price).aligned(snap_on(D))
    assert (price_of(aligned) > price) is expect_up


@pytest.mark.parametrize(
    "side, cross, expect_up",
    [(SELL, Cross.UP, True), (BUY, Cross.DOWN, False)],
    ids=["mit_sell_up", "mit_buy_down"],
)
def test_touch_rounds_by_its_cross_not_its_side(tx, side, cross, expect_up):
    """
    觸發價照觸價方向取整：漲到的往上、跌到的往下 —— 都是更難觸發的那一邊。觸價賣（多單停利）
    跟停損賣同樣是賣，取整方向卻相反。
    """
    price = 46000.5 * tx.factor_for(D)
    o = TouchOrder(trigger=price, cross=cross, order=MarketOrder(side=side, qty=1))
    assert (o.aligned(snap_on(D)).trigger > price) is expect_up


def test_oca_aligns_each_leg_its_own_way(tx):
    """OCA 的每一腳照自己的觸價方向取整：漲到的往上、跌到的往下。"""
    price = 46000.5 * tx.factor_for(D)
    up = TouchOrder(trigger=price, cross=Cross.UP, order=MarketOrder(side=BUY, qty=1))
    down = TouchOrder(trigger=price, cross=Cross.DOWN, order=MarketOrder(side=SELL, qty=1))
    aligned = OCAOrder(legs=(up, down)).aligned(snap_on(D))
    assert aligned.legs == (up.aligned(snap_on(D)), down.aligned(snap_on(D)))
    assert aligned.legs[0].trigger > price > aligned.legs[1].trigger


def test_stop_limit_aligns_the_trigger_and_the_limit_each_its_own_way():
    """
    停損限價有兩個價，各自往不利的那邊：停損買的觸發價往上（要漲更多才觸發）、
    裡面限價買的委託價往下（更難成交）。只對齊外層的話，限價會落在網格外。
    """
    o = TouchOrder(
        trigger=46003.5,
        cross=Cross.UP,
        order=LimitOrder(side=BUY, qty=1, price=46010.5),
    )
    aligned = o.aligned(snap_on(D))
    assert aligned.trigger > o.trigger
    assert aligned.order.price < o.order.price


def test_aligned_price_lands_exactly_on_the_grid(tx):
    """對齊後，price / factor / tick 必須是整數 —— 那就是「在網格上」的定義。"""
    f = tx.factor_for(D)
    for raw in (46003.579, 45999.001, 46100.999):
        for side in (BUY, SELL):
            for kind in (LIMIT, STOP):
                a = make_order(side, kind, raw).aligned(snap_on(D))
                ticks = price_of(a) / f / TICK
                assert ticks == pytest.approx(round(ticks), abs=1e-6)


def test_alignment_moves_price_by_less_than_one_tick(tx):
    """對齊是「貼到最近的合法價位」，位移不該超過一個 tick。"""
    f = tx.factor_for(D)
    for raw in (46003.579, 45999.001, 46100.999, 46000.0):
        for side in (BUY, SELL):
            for kind in (LIMIT, STOP):
                a = make_order(side, kind, raw).aligned(snap_on(D))
                assert abs(price_of(a) - raw) <= TICK * f + 1e-9


def test_same_price_aligns_differently_across_the_rollover():
    """
    同一個委託價，在換月前後會貼到**不同的網格**上 —— 這就是「單次回測裡有兩個座標系」
    的具體後果。用錯段的係數，偏差可達半個 tick。
    """
    o = make_order(BUY, STOP, 46003.579)
    before = o.aligned(snap_on(date(2026, 8, 19), FAKE_FACTORS))  # 換月前 -> 0.99
    after = o.aligned(snap_on(date(2026, 8, 20), FAKE_FACTORS))  # 換月後 -> 1.0
    assert before.trigger != after.trigger
    assert after.trigger == math.ceil(46003.579)  # factor=1.0 時就是整數網格


def test_declared_orders_are_aligned_before_the_diff(tx):
    """
    接線：策略宣告的價落在網格外，OMS 記下、送出的已經是對齊後的 —— 用決策那根 bar 的
    交易日查網格。只測 `aligned` 抓不到 OMS 忘了呼叫它。
    """
    raw = 46003.579

    class OffGrid:
        subscriptions = [Subscription(Period.parse("m1"), 1, main=True)]

        def decide(self, market, account):
            return [LimitOrder(side=BUY, qty=1, price=raw)]

    dt = datetime(2026, 8, 3, 10, 0)
    bars = [make_bar(dt, open=100, high=101, low=99, close=100, trading_date=D)]
    eng = BacktestEngine(
        FakeHistory(tx, bars),
        Account(0.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key)),
        broker=SimBroker(SimExchange(tx), latency=timedelta(0)),
        risk=RiskManager(),
    )
    eng.set_strategy(OffGrid())
    eng.run()

    (sent,) = eng.results().orders
    assert sent.order == LimitOrder(side=BUY, qty=1, price=raw).aligned(snap_on(D))
    assert sent.order.price != raw


# ---------------------------------------------------------------- 計費基礎價


class _AlwaysMarketBuy:
    """空手就掛市價買單。持續掛是因為起點那根的委託會被排他的區間閘門擋掉。"""

    subscriptions = [Subscription(Period.parse("m1"), 1, main=True)]

    def decide(self, market, account):
        return (
            [MarketOrder(side=BUY, qty=1)]
            if account.position == 0
            else []
        )


def _run_and_capture(tx: Instrument, fill_dt: datetime):
    """
    跑到 `fill_dt` 那根成交，攔下 engine 傳給 Account 的成交價與計費基礎價。

    要三根：起點那根不下單（區間左端排他，決策 #15），第二根掛單，第三根成交。
    """
    dts = [fill_dt - timedelta(minutes=2), fill_dt - timedelta(minutes=1), fill_dt]
    bars = [
        make_bar(d, open=46000.0, high=46100.0, low=45900.0, close=46000.0,
                 trading_date=tx.trading_date(d))
        for d in dts
    ]
    account = Account(0.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key))
    captured = {}
    original = account.apply_fill

    def spy(dt, price, qty, notional_price=None, **kw):
        captured.update(price=price, notional=notional_price)
        original(dt, price, qty, notional_price, **kw)

    account.apply_fill = spy
    eng = BacktestEngine(
        FakeHistory(tx, bars),
        account,
        broker=SimBroker(SimExchange(tx)),
        risk=RiskManager(),
    )
    eng.set_strategy(_AlwaysMarketBuy())
    eng.run()
    assert captured, "沒有成交，測試前提就不成立"
    return captured


def test_notional_price_is_the_fill_price_divided_by_the_factor(tx):
    """
    engine 要把成交價除回 RAW 再交給 Account 當計費基礎 —— 稅按真實合約金額課，
    但成交價是復權過的。這條守的是那個**接線**；Account 自己的計算另有測試。

    這裡刻意不硬寫數字，而是綁住「= fill / factor」這個關係 —— 係數表換了也還成立。
    """
    f = factor_at(datetime(2026, 8, 3, 9, 0), tx)
    assert f != 1.0, "這個日子要落在非 1 的係數段，測試才有意義"

    got = _run_and_capture(tx, datetime(2026, 8, 3, 9, 2))
    assert got["notional"] == pytest.approx(got["price"] / f)
    assert got["notional"] != pytest.approx(got["price"])  # 真的有換算


def test_notional_price_equals_fill_price_where_the_factor_is_one(tx, factors):
    """
    最後一個換月點之後係數是 1.0，兩個價就該相等 —— 確認沒有多乘或多除。

    日期從**係數表推導**而不是寫死：換月一發生，「哪天的係數是 1.0」就會變。
    這條要跑真實的引擎接線，所以不能改用合成表，只能讓日期跟著資料走。
    """
    last_switch = factors[-1][0]
    dt = datetime(last_switch.year, last_switch.month, last_switch.day, 9, 2)
    dt += timedelta(days=7)  # 往後挪一週，確保不會卡在換月當天或假日邊界
    assert factor_at(dt, tx) == 1.0

    got = _run_and_capture(tx, dt)
    assert got["notional"] == pytest.approx(got["price"])


def test_tag_reaches_the_trade_through_a_real_run(tx):
    """
    端到端補上引擎那一段：`Order.tag` -> `apply_fill` -> `Lot` -> `Trade`。
    只測 `aligned` 與只測 `Account` 都抓不到引擎忘記轉交 tag。
    """

    class Flip:
        subscriptions = [Subscription(Period.parse("m1"), 1, main=True)]

        def decide(self, market, account):
            side, tag = (
                (BUY, "enterlong") if account.position == 0 else (SELL, "exitlong")
            )
            return [MarketOrder(side=side, qty=1, tag=tag)]

    bars = [
        make_bar(datetime(2026, 7, 6, 10, i), open=100 + i, high=101 + i,
                 low=99 + i, close=100 + i)
        for i in range(4)
    ]
    account = Account(0.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key))
    eng = BacktestEngine(
        FakeHistory(tx, bars),
        account,
        broker=SimBroker(SimExchange(tx)),
        risk=RiskManager(),
    )
    eng.set_strategy(Flip())
    eng.run()

    assert account.trades, "沒有成交，測試前提就不成立"
    assert (account.trades[0].entry_tag, account.trades[0].exit_tag) == (
        "enterlong",
        "exitlong",
    )
