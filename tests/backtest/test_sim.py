"""
模擬的券商與交易所 —— 請求進、回報出（決策 #31）。

直接對 `SimExchange.receive` / `SimBroker` 餵請求、看回報，不經過引擎與 OMS。交易所不收
停損 —— 停損由券商扣著（決策 #38），所以有停損的測試都經過券商。
"""

from datetime import date, datetime, timedelta

import pytest
from core.execution.messages import Report, ReportType, Request, RequestType
from core.instrument import Instrument
from core.sim.broker import SimBroker
from core.sim.exchange import SimExchange, _first_touch, _Triggered
from model.market import Tick
from model.order import (
    Cross,
    LimitOrder,
    MarketOrder,
    OCAOrder,
    OrderSide,
    ReservedOrder,
    TouchOrder,
)

from tests.backtest.helpers import make_bar

R = ReportType
DAY_CLOSE = datetime(2026, 7, 6, 13, 45)
IN_DAY = datetime(2026, 7, 6, 13, 44)


@pytest.fixture(scope="module")
def tx() -> Instrument:
    return Instrument("TAIFEX", "TX", contract="HOT")


def buy_limit(price=170.0, qty=1):
    return LimitOrder(side=OrderSide.BUY, qty=qty, price=price)


def buy_stop(trigger=150.0):
    return TouchOrder(
        trigger=trigger,
        cross=Cross.UP,
        order=MarketOrder(side=OrderSide.BUY, qty=1),
    )


def new(order_id, order=None, dt=IN_DAY):
    return Request(RequestType.NEW, order_id, order or buy_limit(), dt)


def kinds(reports: list[Report]):
    return [r.kind for r in reports]


# ---------------------------------------------------------------- 交易所接單


def test_cancel_after_close_expires_only_the_requested_order(tx):
    """
    撤單在收盤那一刻才送達 -> 先失效、再撤單被拒，照真實時間的順序。
    簿上同時到期的**其他單不能跟著清掉** —— 它們還要參與收盤那一刻的撮合（決策 #20）。
    """
    ex = SimExchange(tx)
    ex.receive(new(1), IN_DAY)
    ex.receive(new(2), IN_DAY)

    reports = ex.receive(Request(RequestType.CANCEL, 1, None, DAY_CLOSE), DAY_CLOSE)

    assert kinds(reports) == [R.EXPIRED, R.CANCEL_REJECTED]
    assert reports[0].dt == DAY_CLOSE
    # 單 2 還在，起點剛好是收盤的那一根撮得到它
    closing = make_bar(DAY_CLOSE, open=160, high=160, low=160, close=160)
    assert [(r.kind, r.order_id) for r in ex.match(closing)] == [(R.FILLED, 2)]


def test_duplicate_order_id_is_rejected_without_overwriting(tx):
    """交易所不信任客戶端：重複單號直接拒，簿上原本那張不能被蓋掉。"""
    ex = SimExchange(tx)
    ex.receive(new(1, buy_limit(150)), IN_DAY)

    (report,) = ex.receive(new(1, buy_limit(999)), IN_DAY)

    assert (report.kind, report.reason) == (R.REJECTED, "重複單號")
    (resting,) = ex._book
    assert resting.order.price == 150


@pytest.mark.parametrize(
    "bound, expected", [(True, R.REJECTED), (False, R.ACCEPTED)]
)
def test_new_order_outside_trading_hours(tx, bound, expected):
    """盤外送達：交易所拒單，不會替你排進下一盤。關掉盤別規則（對齊 WT）就照收。"""
    ex = SimExchange(tx, section_bound=bound)
    (report,) = ex.receive(new(1, dt=DAY_CLOSE), DAY_CLOSE)  # 13:45:00 已不收單

    assert report.kind is expected
    if bound:
        assert report.reason == "非交易時段"


# ---------------------------------------------------------------- 券商轉送


def test_arrival_is_fixed_when_the_request_is_submitted(tx):
    """
    送達時間在送出那一刻就定下來：送出後才改延遲不影響這筆。回報的時間是送達時間，
    不是券商輪到處理的時間。
    """
    ex = SimExchange(tx, latency=timedelta(0))
    broker = SimBroker(ex, latency=timedelta(seconds=90))
    t0 = datetime(2026, 7, 6, 10, 0)
    broker.submit([new(1, dt=t0)])
    broker.latency = timedelta(0)

    broker._deliver(t0 + timedelta(seconds=89))
    assert ex.deliver(t0 + timedelta(seconds=89)) == []
    broker._deliver(t0 + timedelta(minutes=5))
    (report,) = ex.deliver(t0 + timedelta(minutes=5))
    assert (report.kind, report.dt) == (R.ACCEPTED, t0 + timedelta(seconds=90))


def test_two_legs_of_latency_add_up(tx):
    """
    客戶端到券商 30 秒、券商到交易所 20 秒：50 秒才到交易所。券商轉送時用的是自己收到
    的時間 —— 用客戶端的送出時間的話，第一段延遲就被漏掉了。
    """
    ex = SimExchange(tx, latency=timedelta(seconds=20))
    broker = SimBroker(ex, latency=timedelta(seconds=30))
    t0 = datetime(2026, 7, 6, 10, 0)
    broker.submit([new(1, buy_limit(50), dt=t0)])  # 撮不到，只看送達時間

    item = make_bar(t0 + timedelta(seconds=49), open=100, high=100, low=100, close=100)
    assert broker.step(item) == []
    item = make_bar(t0 + timedelta(minutes=1), open=100, high=100, low=100, close=100)
    (report,) = broker.step(item)
    assert (report.kind, report.dt) == (R.ACCEPTED, t0 + timedelta(seconds=50))


# ---------------------------------------------------------------- 券商扣停損（決策 #38）

T0 = datetime(2026, 7, 6, 10, 0)


def quiet(dt):
    return make_bar(dt, open=100, high=101, low=99, close=100)


def test_exchange_never_takes_a_conditional_order(tx):
    """期交所不收停損 —— 轉過來就是券商的 bug，不是正常的拒單。"""
    with pytest.raises(TypeError, match="條件單"):
        SimExchange(tx).receive(new(1, buy_stop()), IN_DAY)


def test_broker_reviews_what_a_conditional_order_may_send(tx):
    """券商收條件單時，審的是它觸發後會送出的那張 —— 口數超過交易所上限，收單時就拒。"""
    ex = SimExchange(tx, max_order_qty=1, latency=timedelta(0))
    broker = SimBroker(ex, latency=timedelta(0))
    big = TouchOrder(trigger=150.0, cross=Cross.UP,
                     order=MarketOrder(side=OrderSide.BUY, qty=2))
    broker.submit([new(1, big, dt=T0)])
    (report,) = broker.step(quiet(T0))
    assert (report.kind, report.reason) == (R.REJECTED, "單筆 2 口超過上限 1")


def test_stop_waits_at_the_broker_and_fills_in_the_bar_it_triggers(tx):
    """
    券商接單、扣著；觸發的那一根子單就送到交易所並成交，成交在觸發那一刻的價格。子單的
    接單回報不轉給客戶端 —— 客戶端那張早就由券商接了。
    """
    ex = SimExchange(tx, latency=timedelta(0))
    broker = SimBroker(ex, latency=timedelta(0))
    broker.submit([new(1, buy_stop(150), dt=T0)])

    assert kinds(broker.step(quiet(T0))) == [R.ACCEPTED]
    assert list(ex._book) == [] and [r.id for r in broker._book] == [1]

    hit = make_bar(T0 + timedelta(minutes=1), open=100, high=160, low=99, close=155)
    (report,) = broker.step(hit)
    assert (report.kind, report.order_id, report.price) == (R.FILLED, 1, 150)
    assert isinstance(report.order, MarketOrder)  # 成交的是子單
    assert broker._children == {}


def test_cancel_and_replace_before_the_trigger_stay_at_the_broker(tx):
    ex = SimExchange(tx, latency=timedelta(0))
    broker = SimBroker(ex, latency=timedelta(0))
    broker.submit([new(1, buy_stop(150), dt=T0), new(2, buy_stop(150), dt=T0)])
    broker.step(quiet(T0))

    t1 = T0 + timedelta(minutes=1)
    broker.submit([
        Request(RequestType.CANCEL, 1, None, t1),
        Request(RequestType.REPLACE, 2, buy_stop(155), t1),
    ])
    assert kinds(broker.step(quiet(t1))) == [R.CANCELED, R.REPLACED]
    assert [(r.id, r.order.trigger) for r in broker._book] == [(2, 155)]
    assert not ex._inbox and list(ex._book) == []


def test_day_stop_expires_before_the_night_open_can_trigger_it(tx):
    """失效排在觸發之前：夜盤開盤那根跳過觸發價，日盤的停損也不能在夜盤成交。"""
    broker = SimBroker(SimExchange(tx, latency=timedelta(0)), latency=timedelta(0))
    broker.submit([new(1, buy_stop(150))])
    broker.step(quiet(IN_DAY))

    night = make_bar(datetime(2026, 7, 6, 15, 0), open=200, high=200, low=200, close=200)
    (report,) = broker.step(night)
    assert (report.kind, report.dt) == (R.EXPIRED, DAY_CLOSE)


def test_stop_triggered_at_the_close_expires(tx):
    """
    收盤那一刻（13:45:00）的成交才觸發：子單送到時已經收盤、被拒 —— 實盤就是這樣。客戶端
    看到的是條件單失效（它已經是 NEW，不能再被拒），理由保留。
    """
    broker = SimBroker(SimExchange(tx, latency=timedelta(0)), latency=timedelta(0))
    broker.submit([new(1, buy_stop(150))])
    broker.step(quiet(IN_DAY))

    closing = Tick(trading_date=date(2026, 7, 6), dt=DAY_CLOSE, price=160.0, volume=1.0)
    assert broker.step(closing) == []  # tick：觸發的那一筆成交完了，子單下一筆才到
    night = Tick(trading_date=date(2026, 7, 7), dt=datetime(2026, 7, 6, 15, 0), price=161.0,
                 volume=1.0)
    (report,) = broker.step(night)
    assert (report.kind, report.order_id, report.reason) == (R.EXPIRED, 1, "非交易時段")
    assert report.dt == DAY_CLOSE  # 子單在收盤那一刻送到
    assert broker._children == {}


def triggered_with_child_in_flight(tx):
    """觸發了，子單還在往交易所的路上（券商到交易所 30 秒）。"""
    ex = SimExchange(tx, latency=timedelta(seconds=30))
    broker = SimBroker(ex, latency=timedelta(0))
    broker.submit([new(1, buy_stop(150), dt=T0)])
    broker.step(make_bar(T0, open=100, high=160, low=99, close=155))
    return broker


def test_cancel_after_the_trigger_goes_to_the_child(tx):
    broker = triggered_with_child_in_flight(tx)
    t = T0 + timedelta(seconds=10)
    broker.submit([Request(RequestType.CANCEL, 1, None, t)])
    assert broker._deliver(t) == []  # 轉給交易所

    (report,) = broker.step(quiet(T0 + timedelta(minutes=1)))  # 子單先到、撤單跟著到
    assert (report.kind, report.order_id) == (R.CANCELED, 1)
    assert broker._children == {}


def test_replace_after_the_trigger_is_refused_by_the_broker(tx):
    """觸發後只能撤、不能改：條件已經用掉了，交易所也不收條件單。"""
    broker = triggered_with_child_in_flight(tx)
    t = T0 + timedelta(seconds=10)
    broker.submit([Request(RequestType.REPLACE, 1, buy_stop(155), t)])
    (report,) = broker._deliver(t)
    assert (report.kind, report.reason) == (R.REPLACE_REJECTED, "條件單已觸發")

    broker.step(quiet(T0 + timedelta(minutes=1)))  # 子單成交，條件單結束
    t = T0 + timedelta(minutes=2)
    broker.submit([Request(RequestType.REPLACE, 1, buy_stop(155), t)])
    (report,) = broker._deliver(t)
    assert (report.kind, report.reason) == (R.REPLACE_REJECTED, "單已不在簿上")


# ---------------------------------------------------------------- 券商扣預約單

NIGHT_OPEN = datetime(2026, 7, 6, 15, 0)


def reserve(order=None):
    return ReservedOrder(order or MarketOrder(side=OrderSide.BUY, qty=1))


def reserving_broker(tx, *, bound=True, max_order_qty=None):
    ex = SimExchange(tx, section_bound=bound, max_order_qty=max_order_qty, latency=timedelta(0))
    return SimBroker(ex, latency=timedelta(0))


@pytest.mark.parametrize("bound", [True, False])
def test_reserved_order_is_refused_during_the_session(tx, bound):
    """盤中不收預約單，跟交易所的盤別規則開不開無關 —— 那是券商自己的規則。"""
    broker = reserving_broker(tx, bound=bound)
    broker.submit([new(1, reserve(), dt=IN_DAY)])
    (report,) = broker.step(quiet(IN_DAY))
    assert (report.kind, report.reason) == (R.REJECTED, "預約單只在盤外收")


def test_reserved_order_after_the_close_fills_at_the_next_open(tx):
    """
    收盤那一刻送到（13:45:00，一般單會被交易所拒）：券商收下扣著，下一節開盤那根才送出，
    那一根就以開盤價成交。
    """
    broker = reserving_broker(tx)
    broker.submit([new(1, reserve(), dt=DAY_CLOSE)])

    night = make_bar(NIGHT_OPEN, open=120, high=125, low=118, close=122)
    reports = broker.step(night)
    assert [(r.kind, r.price) for r in reports] == [(R.ACCEPTED, None), (R.FILLED, 120)]
    assert reports[0].dt == DAY_CLOSE
    assert isinstance(reports[1].order, MarketOrder)  # 成交的是裡面那張


def test_released_reservation_expires_at_the_close_of_its_section(tx):
    """送出之後就是那一節的一般單：撮不到的限價在夜盤收盤失效，不會留到隔天日盤。"""
    broker = reserving_broker(tx)
    broker.submit([new(1, reserve(buy_limit(50)), dt=DAY_CLOSE)])
    assert kinds(broker.step(quiet(NIGHT_OPEN))) == [R.ACCEPTED]

    (report,) = broker.step(quiet(datetime(2026, 7, 7, 8, 45)))
    assert (report.kind, report.dt) == (R.EXPIRED, datetime(2026, 7, 7, 5, 0))


def test_reserved_order_can_be_cancelled_before_the_open(tx):
    broker = reserving_broker(tx)
    broker.submit([
        new(1, reserve(), dt=DAY_CLOSE),
        Request(RequestType.CANCEL, 1, None, DAY_CLOSE + timedelta(minutes=5)),
    ])
    assert kinds(broker.step(quiet(NIGHT_OPEN))) == [R.ACCEPTED, R.CANCELED]
    assert list(broker.exchange._book) == []


def test_reserved_order_still_obeys_the_qty_cap(tx):
    """盤外不看盤別，但口數規則照樣審 —— 送出時才被拒就太晚了。"""
    broker = reserving_broker(tx, max_order_qty=1)
    big = reserve(MarketOrder(side=OrderSide.BUY, qty=2))
    broker.submit([new(1, big, dt=DAY_CLOSE)])
    (report,) = broker.step(quiet(NIGHT_OPEN))
    assert (report.kind, report.reason) == (R.REJECTED, "單筆 2 口超過上限 1")


# ---------------------------------------------------------------- 同一根觸發多張（決策 #26）

T = datetime(2026, 7, 6, 10, 0)
D = T.date()


@pytest.fixture(scope="module")
def stk() -> Instrument:
    """非連續合約：係數 1、不對齊網格，價格就是寫下去的數字。"""
    return Instrument("TWSE", "STK", "2330")


def order(side, kind, price):
    if kind == STOP:
        return TouchOrder(
            trigger=price,
            cross=Cross.UP if side == OrderSide.BUY else Cross.DOWN,
            order=MarketOrder(side=side, qty=1),
        )
    return LimitOrder(side=side, qty=1, price=price)


def bar(o, h, low, c):
    return make_bar(T, open=o, high=h, low=low, close=c)


def tick_at(second, price):
    return Tick(trading_date=D, dt=T + timedelta(seconds=second), price=price, volume=1.0)


def fill_order(stk, orders, item, ticks_in=None):
    """依序送單，經券商跑一根（或一筆），回傳成交的 (side, type)。"""
    ex = SimExchange(stk, section_bound=False, ticks_in=ticks_in, latency=timedelta(0))
    broker = SimBroker(ex, latency=timedelta(0))
    broker.submit([Request(RequestType.NEW, i, o, T) for i, o in enumerate(orders, 1)])
    # 停損成交的回報帶的是它送出的子單（市價），所以用「是不是限價」分
    return [
        (r.order.side, LIMIT if isinstance(r.order, LimitOrder) else STOP)
        for r in broker.step(item)
        if r.kind is R.FILLED
    ]


BUY, SELL = OrderSide.BUY, OrderSide.SELL
STOP, LIMIT = "stop", "limit"


def test_stop_fills_before_target_regardless_of_book_order(stk):
    """停利先進簿也一樣 —— 停損的成交價在不利那側，到收盤虧比較多。"""
    filled = fill_order(stk, [order(SELL, LIMIT, 110), order(SELL, STOP, 95)],
                        bar(100, 112, 94, 105))
    assert filled == [(SELL, STOP), (SELL, LIMIT)]


@pytest.mark.parametrize(
    "close, first",
    [(104, SELL), (96, BUY)],  # 收在高點附近空單比較糟；收在低點附近多單比較糟
)
def test_two_sided_stops_order_by_the_close(stk, close, first):
    filled = fill_order(stk, [order(BUY, STOP, 105), order(SELL, STOP, 95)],
                        bar(100, 106, 94, close))
    assert filled[0][0] is first


def test_ticks_override_the_pessimistic_rule(stk):
    """有 tick 就照真實走勢：先漲到 106 再跌到 94，買進那張先，即使收盤靠近高點。"""
    path = [tick_at(0, 100), tick_at(10, 106), tick_at(20, 94), tick_at(30, 104)]
    filled = fill_order(stk, [order(BUY, STOP, 105), order(SELL, STOP, 95)],
                        bar(100, 106, 94, 104), ticks_in=lambda b: path)
    assert [s for s, _ in filled] == [BUY, SELL]


@pytest.mark.parametrize(
    "path",
    [
        None,  # 沒有那天的封存
        [tick_at(0, 100), tick_at(10, 106), tick_at(30, 104)],  # bar 說碰到 94，tick 沒有
    ],
    ids=["no_ticks", "ticks_disagree_with_bar"],
)
def test_falls_back_to_the_pessimistic_rule(stk, path):
    filled = fill_order(stk, [order(BUY, STOP, 105), order(SELL, STOP, 95)],
                        bar(100, 106, 94, 104), ticks_in=lambda b: path)
    assert [s for s, _ in filled] == [SELL, BUY]


def test_same_tick_touching_both_falls_back_to_the_rule(stk):
    """
    第一筆 100 同時碰到買進停損 99 與賣出停損 101，tick 分不出先後 —— 用悲觀規則：
    兩張都在 100 成交，收 104，賣出那張虧 4、先成交（接單順序是買進在前）。
    """
    path = [tick_at(0, 100), tick_at(30, 104)]
    filled = fill_order(stk, [order(BUY, STOP, 99), order(SELL, STOP, 101)],
                        bar(100, 105, 95, 104), ticks_in=lambda b: path)
    assert [s for s, _ in filled] == [SELL, BUY]


def test_ticks_are_not_read_unless_two_orders_trigger(stk):
    """只有一張觸發、或本來就是一筆 tick 時，不該去讀 tick。"""
    def must_not_be_called(_):
        raise AssertionError("不該讀 tick")

    fill_order(stk, [order(BUY, STOP, 105)], bar(100, 106, 94, 104),
               ticks_in=must_not_be_called)
    fill_order(stk, [order(BUY, STOP, 100), order(SELL, STOP, 100)], tick_at(0, 100),
               ticks_in=must_not_be_called)


def test_first_touch_compares_in_raw():
    """
    到達價是 HOT，tick 是 RAW —— 要除回 RAW 再比。停損在 bar 中間（開 99）於 99.8 送出，
    99.8 / 0.998 = 100，所以 99.9 還沒碰到。
    """
    ticks = [tick_at(0, 99.9), tick_at(1, 100.0)]
    child = _Triggered(1, MarketOrder(BUY, 1), price=99.8, arrival_price=99.8)
    assert _first_touch(child, ticks, 0.998, open_=99.0) == 1


def test_child_released_at_the_open_is_touched_first():
    """
    跳空：子單在開盤送出，直接算第一筆。拿開盤去比會錯：HOT 的開盤四捨五入過 —— 第一筆 RAW
    100.1 × 1.003 = 100.4003，記成 100.40；除回去是 100.0997，第一筆會被當成還沒碰到。
    """
    ticks = [tick_at(0, 100.1), tick_at(1, 99.0)]
    child = _Triggered(1, MarketOrder(BUY, 1), price=100.4, arrival_price=100.4)
    assert _first_touch(child, ticks, 1.003, open_=100.4) == 0


def test_child_released_below_the_open_is_searched_downward():
    """從開盤走到到達價：到達價在開盤之下，就找第一筆跌到它的。"""
    ticks = [tick_at(0, 100.0), tick_at(1, 98.0), tick_at(2, 95.0)]
    child = _Triggered(1, MarketOrder(SELL, 1), price=96.0, arrival_price=96.0)
    assert _first_touch(child, ticks, 1.0, open_=100.0) == 2


def test_stop_triggered_by_a_tick_fills_on_the_next_tick(stk):
    """tick 沒有長度：觸發的那一筆已經成交完了，子單下一筆才撮，成交在下一筆的價格。"""
    ex = SimExchange(stk, section_bound=False, ticks_in=None, latency=timedelta(0))
    broker = SimBroker(ex, latency=timedelta(0))
    broker.submit([Request(RequestType.NEW, 1, order(BUY, STOP, 101), T)])

    assert kinds(broker.step(tick_at(0, 102))) == [R.ACCEPTED]  # 觸發，還沒成交
    (report,) = broker.step(tick_at(1, 104))
    assert (report.kind, report.order_id, report.price) == (R.FILLED, 1, 104)


def test_child_arriving_after_its_bar_fills_like_any_order(stk):
    """
    券商到交易所 30 秒：子單在觸發那一根之後才到，照一般市價單用那一根的開盤，不是觸發價
    —— 價格可能已經走了。
    """
    ex = SimExchange(stk, section_bound=False, ticks_in=None, latency=timedelta(seconds=30))
    broker = SimBroker(ex, latency=timedelta(0))
    broker.submit([Request(RequestType.NEW, 1, order(BUY, STOP, 105), T)])
    broker.step(bar(100, 106, 99, 104))  # 觸發

    later = make_bar(T + timedelta(minutes=1), open=110, high=111, low=109, close=110)
    filled = [r for r in broker.step(later) if r.kind is R.FILLED]
    assert [(r.order_id, r.price) for r in filled] == [(1, 110)]


# ---------------------------------------------------------------- 停損限價（決策 #38）


def stop_limit(side, trigger, limit):
    return TouchOrder(
        trigger=trigger,
        cross=Cross.UP if side == OrderSide.BUY else Cross.DOWN,
        order=LimitOrder(side=side, qty=1, price=limit),
    )


def fills(broker, item):
    return [(r.order_id, r.price) for r in broker.step(item) if r.kind is R.FILLED]


@pytest.mark.parametrize(
    "side, trigger, limit, first, price",
    [
        (BUY, 100, 102, bar(95, 103, 94, 101), 100),  # 漲到 100 送出，100 在限價之內
        (SELL, 100, 98, bar(105, 106, 97, 99), 100),
    ],
    ids=["buy", "sell"],
)
def test_stop_limit_fills_at_the_arrival_price_without_slippage(stk, side, trigger, limit,
                                                                first, price):
    """
    子單在觸發那一刻送到、到達價就能成交：成交在到達價（比限價好或相等），不套滑價 ——
    跟一般限價一樣。照一般限價規則會成交在開盤，那時還沒觸發。
    """
    ex = SimExchange(stk, section_bound=False, ticks_in=None, slippage_ticks=1,
                     latency=timedelta(0))
    broker = SimBroker(ex, latency=timedelta(0))
    broker.submit([Request(RequestType.NEW, 1, stop_limit(side, trigger, limit), T)])
    assert fills(broker, first) == [(1, price)]


@pytest.mark.parametrize(
    "side, trigger, limit, gap, price",
    [
        (BUY, 100, 102, bar(105, 106, 101, 104), 102),  # 開 105 就觸發，之後跌回 102
        (SELL, 100, 98, bar(95, 99, 94, 96), 98),
    ],
    ids=["buy", "sell"],
)
def test_stop_limit_triggered_at_the_open_is_a_plain_limit(stk, side, trigger, limit, gap,
                                                           price):
    """
    跳空越過限價：開盤就觸發，子單從開盤就在、整根都在它之後 —— 跟一般限價一樣，價格回到限價
    就這一根成交在限價。
    """
    ex = SimExchange(stk, section_bound=False, ticks_in=None, slippage_ticks=0,
                     latency=timedelta(0))
    broker = SimBroker(ex, latency=timedelta(0))
    broker.submit([Request(RequestType.NEW, 1, stop_limit(side, trigger, limit), T)])
    assert fills(broker, gap) == [(1, price)]


@pytest.mark.parametrize(
    "side, trigger, limit, first, filled",
    [
        (BUY, 100, 98, bar(99, 101, 96, 97), [(1, 98)]),  # 盤中漲到 100 觸發，收 97：之後一定經過 98
        (BUY, 100, 98, bar(99, 101, 96, 99), []),  # 收 99：低點 96 可能在觸發前，不知道
        (SELL, 100, 102, bar(101, 103, 99, 103), [(1, 102)]),
        (SELL, 100, 102, bar(101, 104, 99, 101), []),
    ],
    ids=["buy_close_past_limit", "buy_unknown", "sell_close_past_limit", "sell_unknown"],
)
def test_stop_limit_triggered_intrabar_only_trusts_the_close(stk, side, trigger, limit, first,
                                                             filled):
    """
    盤中才觸發、限價比觸發價更不利：這根的高低點可能在觸發之前。確定在觸發之後的只有收盤 ——
    收盤已經越過限價，就一定經過了限價，成交在限價；否則等下一根。
    """
    ex = SimExchange(stk, section_bound=False, ticks_in=None, slippage_ticks=0,
                     latency=timedelta(0))
    broker = SimBroker(ex, latency=timedelta(0))
    broker.submit([Request(RequestType.NEW, 1, stop_limit(side, trigger, limit), T)])
    assert fills(broker, first) == filled


def test_stop_limit_triggered_by_a_tick_is_a_plain_limit_from_the_next_tick(stk):
    ex = SimExchange(stk, section_bound=False, ticks_in=None, slippage_ticks=0,
                     latency=timedelta(0))
    broker = SimBroker(ex, latency=timedelta(0))
    broker.submit([Request(RequestType.NEW, 1, stop_limit(BUY, 100, 102), T)])
    assert fills(broker, tick_at(0, 101)) == []  # 觸發
    assert fills(broker, tick_at(1, 101.5)) == [(1, 101.5)]


def test_resting_stop_limit_child_can_be_cancelled_but_not_replaced(stk):
    """子單掛著時：撤單撤的是子單；改單被券商拒（之後再決定怎麼處理，TODO [2.1]）。"""
    ex = SimExchange(stk, section_bound=False, ticks_in=None, slippage_ticks=0,
                     latency=timedelta(0))
    broker = SimBroker(ex, latency=timedelta(0))
    broker.submit([Request(RequestType.NEW, 1, stop_limit(BUY, 100, 102), T)])
    broker.step(bar(105, 106, 104, 105))  # 跳空越過限價，子單掛著

    t = T + timedelta(minutes=1)
    broker.submit([
        Request(RequestType.REPLACE, 1, stop_limit(BUY, 103, 106), t),
        Request(RequestType.CANCEL, 1, None, t),
    ])
    reports = broker.step(make_bar(t, open=105, high=106, low=104, close=105))
    assert [(r.kind, r.reason) for r in reports] == [
        (R.REPLACE_REJECTED, "條件單已觸發"),
        (R.CANCELED, ""),
    ]


def test_limit_child_is_touched_when_it_was_released():
    """
    限價子單在這一根的時間點是它送出的那一刻（漲到觸發價 100），不是「價格低於限價 102」
    —— 照限價找會落在開盤，那時還沒觸發。
    """
    ticks = [tick_at(0, 95.0), tick_at(1, 98.0), tick_at(2, 100.0), tick_at(3, 103.0)]
    child = _Triggered(1, LimitOrder(BUY, 1, 102.0), price=100.0, arrival_price=100.0)
    assert _first_touch(child, ticks, 1.0, open_=95.0) == 2


# ---------------------------------------------------------------- OCA 經過券商（決策 #27、#38）


def two_way(up=105.0, down=95.0, up_qty=1):
    """空手雙向：跌到 down 賣（停損排第一）、漲到 up 買。"""
    return OCAOrder(legs=(
        TouchOrder(trigger=down, cross=Cross.DOWN, order=MarketOrder(side=SELL, qty=1)),
        TouchOrder(trigger=up, cross=Cross.UP, order=MarketOrder(side=BUY, qty=up_qty)),
    ))


def oca_broker(stk, *, exchange_latency=timedelta(0), max_order_qty=None):
    ex = SimExchange(stk, section_bound=False, ticks_in=None, slippage_ticks=0,
                     max_order_qty=max_order_qty, latency=exchange_latency)
    return SimBroker(ex, latency=timedelta(0))


def bar_at(minute, o, h, low, c):
    return make_bar(T + timedelta(minutes=minute), open=o, high=h, low=low, close=c)


def test_oca_sends_only_the_leg_that_fires(stk):
    """券商扣著；一腳觸發就送出它的單，其他腳跟著作廢 —— 之後價格碰到另一腳也不會成交。"""
    broker = oca_broker(stk)
    broker.submit([Request(RequestType.NEW, 1, two_way(), T)])
    assert kinds(broker.step(bar_at(0, 100, 101, 99, 100))) == [R.ACCEPTED]
    assert list(broker.exchange._book) == []

    (filled,) = broker.step(bar_at(1, 100, 106, 99, 105))
    assert (filled.kind, filled.price, filled.order.side) == (R.FILLED, 105, BUY)
    assert broker.step(bar_at(2, 100, 100, 90, 92)) == []  # 跌到 95 的那一腳已經作廢
    assert list(broker._book) == [] and broker._children == {}


def test_oca_with_both_legs_in_one_bar_sends_the_first(stk):
    """bar 不知道誰先，照腳的順序 —— 停損排第一，成交在停損那一腳。"""
    broker = oca_broker(stk)
    broker.submit([Request(RequestType.NEW, 1, two_way(), T)])
    reports = broker.step(bar_at(0, 100, 110, 90, 100))
    assert [(r.kind, r.price) for r in reports] == [(R.ACCEPTED, None), (R.FILLED, 95)]


def test_oca_can_be_moved_and_cancelled_before_it_fires(stk):
    broker = oca_broker(stk)
    broker.submit([Request(RequestType.NEW, 1, two_way(), T)])
    broker.step(bar_at(0, 100, 101, 99, 100))

    broker.submit([Request(RequestType.REPLACE, 1, two_way(107, 93), T + timedelta(minutes=1))])
    assert kinds(broker.step(bar_at(1, 100, 101, 99, 100))) == [R.REPLACED]
    (held,) = broker._book
    assert [leg.trigger for leg in held.order.legs] == [93, 107]

    broker.submit([Request(RequestType.CANCEL, 1, None, T + timedelta(minutes=2))])
    assert kinds(broker.step(bar_at(2, 100, 101, 99, 100))) == [R.CANCELED]


def test_oca_cannot_be_replaced_after_it_fires(stk):
    """觸發後只能撤：子單還在往交易所的路上，改單由券商拒。"""
    broker = oca_broker(stk, exchange_latency=timedelta(seconds=30))
    broker.submit([Request(RequestType.NEW, 1, two_way(), T)])
    broker.step(bar_at(0, 100, 106, 99, 105))  # 觸發

    t = T + timedelta(seconds=10)
    broker.submit([Request(RequestType.REPLACE, 1, two_way(107, 93), t)])
    (report,) = broker._deliver(t)
    assert (report.kind, report.reason) == (R.REPLACE_REJECTED, "條件單已觸發")


def test_broker_rejects_an_oca_if_any_leg_breaks_the_exchange_rules(stk):
    """可能送出的每一張都要過交易所的規則 —— 買那一腳 2 口超過上限，整張不收。"""
    broker = oca_broker(stk, max_order_qty=1)
    broker.submit([Request(RequestType.NEW, 1, two_way(up_qty=2), T)])
    (report,) = broker.step(bar_at(0, 100, 101, 99, 100))
    assert (report.kind, report.reason) == (R.REJECTED, "單筆 2 口超過上限 1")


def test_a_tick_is_matched_as_a_degenerate_bar(stk):
    """tick 的 OHLC 都是成交價：市價單用它成交，停損看它有沒有穿過。"""
    ex = SimExchange(stk, section_bound=False, ticks_in=None, latency=timedelta(0))
    broker = SimBroker(ex, latency=timedelta(0))
    broker.submit([
        Request(RequestType.NEW, 1, MarketOrder(BUY, 1), T),
        Request(RequestType.NEW, 2, order(BUY, STOP, 101), T),
    ])
    reports = broker.step(tick_at(5, 100))
    filled = [(r.order_id, r.price) for r in reports if r.kind is R.FILLED]
    assert filled == [(1, 100)]  # 停損 101 沒被 100 穿過
