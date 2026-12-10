"""
委託簿與生命週期 —— TODO [2.1] 步驟 2（決策 #27）。

分四層驗：狀態轉換規則（單獨測）、同一張單上的改單、客戶端 `OrderManager.reconcile`
送出的請求、經券商送到交易所後 `SimExchange.deliver` 帶回的回報。後兩者直接呼叫，才看得到「請求送出、還沒回報」之間的狀態；
端到端的測試確認整條流程接得起來。
"""

from datetime import datetime, timedelta
from functools import partial
from types import SimpleNamespace

import pytest
from core.account import Account, Commission
from core.execution.client_order import ClientOrder, OrderStatus
from core.execution.messages import Report, ReportType
from core.execution.order_manager import OrderManager
from core.execution.risk_manager import RiskManager
from core.instrument import Instrument
from core.sim.broker import SimBroker
from core.sim.exchange import SimExchange
from model.market import Period
from model.order import (
    Cross,
    LimitOrder,
    MarketOrder,
    OCAOrder,
    OrderSide,
    ReservedOrder,
    TouchOrder,
)

from tests.backtest.helpers import FLAT, NO_LIMITS, Desk, make_bar, run, stop

S = OrderStatus
M1 = Period.parse("m1")
T0 = datetime(2026, 7, 6, 10, 0)
T1 = T0 + timedelta(minutes=1)


@pytest.fixture(scope="module")
def tx() -> Instrument:
    return Instrument("TAIFEX", "TX", contract="HOT")


def on_grid(tx, price):
    """
    OMS 比對前會把宣告的單貼回網格（[1.8]），停損買往上取整 —— 經過 OMS 的單，
    斷言要跟這個比，不是跟策略寫的原始價。
    """
    return tx.snap(price, up=True, trading_date=T0.date())


def flat_bars(n):
    """價格一直在 100 附近 —— 停損掛在 150 / 50 永遠不會觸發。"""
    return [
        make_bar(datetime(2026, 7, 6, 10, 0) + timedelta(minutes=i),
                 open=100, high=101, low=99, close=100)
        for i in range(n)
    ]


# ---------------------------------------------------------------- 狀態轉換


@pytest.mark.parametrize(
    "path",
    [
        [S.FILLED],
        [S.PENDING_CANCEL, S.CANCELED],
        [S.PENDING_REPLACE, S.NEW],  # 改單確認後回到 NEW，不是新的一張
        [S.PARTIALLY_FILLED, S.PARTIALLY_FILLED, S.FILLED],
        [S.PENDING_CANCEL, S.FILLED],  # 撤單在路上時交易所先撮到了
        [S.PENDING_REPLACE, S.FILLED],  # 改單在路上時先成交
    ],
    ids=["fill", "cancel", "replace", "partial", "cancel_race", "replace_race"],
)
def test_legal_transitions_from_new(path):
    w = ClientOrder(1, stop(OrderSide.BUY, 150), T0, status=S.NEW)
    for to in path:
        w.transition(to)
    assert w.status is path[-1]


@pytest.mark.parametrize("to", [S.NEW, S.REJECTED])
def test_pending_new_is_acknowledged_or_rejected(to):
    w = ClientOrder(1, stop(OrderSide.BUY, 150), T0)
    w.transition(to)
    assert w.status is to


@pytest.mark.parametrize(
    "start,to",
    [
        (S.NEW, S.CANCELED),  # 撤單要先送請求
        (S.PENDING_NEW, S.FILLED),  # 還沒到交易所，撮不到
        (S.PENDING_NEW, S.PENDING_REPLACE),  # 還沒確認的單不能改
        (S.PENDING_NEW, S.PENDING_CANCEL),  # 也不能撤 —— 等回報後再說
    ],
    ids=["cancel_without_request", "fill_before_ack", "amend_before_ack",
         "cancel_before_ack"],
)
def test_illegal_shortcuts(start, to):
    w = ClientOrder(1, stop(OrderSide.BUY, 150), T0, status=start)
    with pytest.raises(ValueError, match="不能從"):
        w.transition(to)


@pytest.mark.parametrize("terminal", [S.FILLED, S.CANCELED, S.REJECTED, S.EXPIRED])
def test_terminal_states_reject_everything(terminal):
    """終態不能再動 —— 已成交的單被撤、已撤的單又成交，都是靜默算錯的來源。"""
    w = ClientOrder(1, stop(OrderSide.BUY, 150), T0, status=terminal)
    for to in S:
        with pytest.raises(ValueError, match="不能從"):
            w.transition(to)


def test_new_order_starts_as_pending_new():
    assert ClientOrder(1, stop(OrderSide.BUY, 150), T0).status is S.PENDING_NEW


# ---------------------------------------------------------------- 同一張單上改單


def test_replace_keeps_the_id_and_swaps_content_only_on_ack():
    """改單是同一張單上的修改：id 不變，確認前交易所上仍是舊內容。"""
    w = ClientOrder(7, stop(OrderSide.BUY, 150), T0, status=S.NEW)
    w.request_replace(stop(OrderSide.BUY, 160), T1)

    assert (w.id, w.status, w.order.trigger) == (7, S.PENDING_REPLACE, 150)
    w.acknowledge()
    assert (w.id, w.status, w.order.trigger) == (7, S.NEW, 160)
    assert [v.trigger for v in w.versions] == [150, 160]


def test_replace_resumes_partially_filled():
    """改的是剩下的量 —— 確認後回到 PARTIALLY_FILLED，不是 NEW。"""
    w = ClientOrder(1, stop(OrderSide.BUY, 150, qty=3), T0, status=S.PARTIALLY_FILLED)
    w.request_replace(stop(OrderSide.BUY, 160, qty=3), T1)
    w.acknowledge()
    assert w.status is S.PARTIALLY_FILLED


def test_replace_is_void_if_the_order_fills_first():
    """
    改單是原子的：在路上時舊內容先成交，改單就失效，單維持 FILLED、內容不換。
    零延遲下到不了（回報排在撮合之前），[L.4] 加延遲後才會發生。
    """
    w = ClientOrder(1, stop(OrderSide.BUY, 150), T0, status=S.NEW)
    w.request_replace(stop(OrderSide.BUY, 160), T1)
    w.transition(S.FILLED)

    w.acknowledge()
    assert (w.status, w.order.trigger) == (S.FILLED, 150)
    assert len(w.versions) == 1


def test_request_times_are_recorded():
    """created_dt 不變；request_dt 跟著最近一次請求 —— [L.4] 的回報時間從它算。"""
    w = ClientOrder(1, stop(OrderSide.BUY, 150), T0)
    assert (w.created_dt, w.request_dt) == (T0, T0)  # 開單本身就是第一個請求
    w.acknowledge()
    w.request_cancel(T1)
    assert (w.created_dt, w.request_dt) == (T0, T1)


# ---------------------------------------------------------------- 客戶端 -> 券商端


@pytest.fixture
def desk(tx):
    return Desk(tx, risk=NO_LIMITS)


def matchable(book):
    return [w for w in book if w.is_live]


def statuses(book):
    return [w.status for w in book]


def test_new_order_is_matchable_only_after_ack(desk):
    """還沒到交易所的單撮不到 —— 回報要排在撮合之前，這一根才撮得到。"""
    book = desk.declare([stop(OrderSide.BUY, 150)], T0)
    assert statuses(book) == [S.PENDING_NEW]
    assert matchable(book) == []

    desk.deliver(T1)
    assert statuses(book) == [S.NEW]
    assert matchable(book) == book


def test_identical_redeclaration_sends_nothing(desk):
    book = desk.declare([stop(OrderSide.BUY, 150)], T0)
    desk.deliver(T1)
    book = desk.declare([stop(OrderSide.BUY, 150)], T1)

    assert statuses(book) == [S.NEW]
    assert len(desk.oms.orders) == 1


def test_amendment_is_a_replace_request_on_the_same_order(desk, tx):
    """改價 -> 同一張單送 PENDING_REPLACE；確認前交易所上仍是舊內容、仍可撮。"""
    book = desk.declare([stop(OrderSide.BUY, 150)], T0)
    desk.deliver(T1)
    book = desk.declare([stop(OrderSide.BUY, 160)], T1)

    (w,) = book
    assert (w.status, w.order.trigger) == (S.PENDING_REPLACE, on_grid(tx, 150))
    assert matchable(book) == [w]

    desk.deliver(T1)
    assert (w.status, w.order.trigger) == (S.NEW, on_grid(tx, 160))
    assert len(desk.oms.orders) == 1


def test_qty_change_is_also_an_amendment(desk):
    """口數精確比 —— 離散的東西沒有「差不多」（決策 #27）。"""
    book = desk.declare([stop(OrderSide.BUY, 150, qty=1)], T0)
    desk.deliver(T1)
    book = desk.declare([stop(OrderSide.BUY, 150, qty=2)], T1)
    assert statuses(book) == [S.PENDING_REPLACE]


def test_requests_go_out_cancel_then_replace_then_new(desk):
    """
    送出順序照用途：先撤、再改、最後下新單 —— 不是照單號、也不是照宣告的順序。
    撤的是 #2、改的是 #1，宣告時新單寫在最前面，三種排法的結果都不一樣。有撤單時新單等撤單有結果
    （先撤、後送），下一筆資料（`on_clock`）才送。
    """
    desk.declare([stop(OrderSide.BUY, 150), stop(OrderSide.SELL, 50)], T0)
    desk.deliver(T1)
    limit = LimitOrder(side=OrderSide.BUY, qty=1, price=90)

    requests = desk.oms.reconcile([limit, stop(OrderSide.BUY, 160)], T1, prices=FLAT)
    assert [(r.kind.name, r.order_id) for r in requests] == [("CANCEL", 2), ("REPLACE", 1)]

    desk.broker.submit(requests)
    desk.deliver(T1)
    assert [(r.kind.name, r.order_id) for r in desk.oms.on_clock(T1, prices=FLAT)] == [("NEW", 3)]


def test_undeclared_order_is_a_cancel_request_then_ack(desk):
    """宣告式：不在回傳集合裡就送撤單。確認前那張單在交易所上仍然有效。"""
    book = desk.declare([stop(OrderSide.BUY, 150)], T0)
    desk.deliver(T1)
    book = desk.declare([], T1)

    assert statuses(book) == [S.PENDING_CANCEL]
    assert matchable(book) == book
    desk.deliver(T1)
    assert statuses(book) == [S.CANCELED]


def test_different_slot_cancels_the_old_and_opens_a_new_one(desk):
    """槽位是 (單的類別, side) —— 方向換了就是另一張，舊的被撤而不是被改；新的等撤單有結果才開。"""
    book = desk.declare([stop(OrderSide.BUY, 150)], T0)
    desk.deliver(T1)
    book = desk.declare([stop(OrderSide.SELL, 50)], T1)
    assert statuses(book) == [S.PENDING_CANCEL]

    desk.deliver(T1)
    desk.broker.submit(desk.oms.on_clock(T1, prices=FLAT))
    assert statuses(desk.oms.open_orders) == [S.PENDING_NEW]
    assert len(desk.oms.orders) == 2


# ---------------------------------------------------------------- 請求在路上時


def test_unacknowledged_new_order_still_occupies_its_slot(desk):
    """
    還沒回報的新單也佔著槽位 —— 否則券商回報一延遲，策略再宣告一次就會重複開單，
    部位多一倍而且不報錯。
    """
    book = desk.declare([stop(OrderSide.BUY, 150)], T0)
    book = desk.declare([stop(OrderSide.BUY, 150)], T1)  # 回報前又宣告

    assert statuses(book) == [S.PENDING_NEW]
    assert len(desk.oms.orders) == 1


def test_unacknowledged_new_order_is_not_amended_yet(desk, tx):
    """還沒確認的單不能改 —— 先不動，回報後的下一次比對再處理。"""
    book = desk.declare([stop(OrderSide.BUY, 150)], T0)
    book = desk.declare([stop(OrderSide.BUY, 160)], T1)

    (w,) = book
    assert (w.status, w.order.trigger) == (S.PENDING_NEW, on_grid(tx, 150))
    assert len(desk.oms.orders) == 1


def test_requests_are_not_sent_twice_while_in_flight(desk):
    book = desk.declare([stop(OrderSide.BUY, 150)], T0)
    desk.deliver(T1)
    book = desk.declare([], T1)  # -> PENDING_CANCEL
    book = desk.declare([], T1)  # 回報前又跑一次

    assert statuses(book) == [S.PENDING_CANCEL]


def test_slot_being_canceled_is_not_reopened_until_ack(desk):
    """撤單在路上時又宣告同一槽位 -> 不開新單，等撤單確認、槽位空了再開。"""
    book = desk.declare([stop(OrderSide.BUY, 150)], T0)
    desk.deliver(T1)
    book = desk.declare([], T1)
    book = desk.declare([stop(OrderSide.BUY, 150)], T1)

    assert statuses(book) == [S.PENDING_CANCEL]
    assert len(desk.oms.orders) == 1


# ---------------------------------------------------------------- 照回報更新（決策 #31）


def oms_in(tx, status):
    """一張停損買 150，推到指定的狀態。只用 OMS 自己 —— 回報手動餵。"""
    oms = OrderManager(Account(0.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key)), instrument=tx, risk=RiskManager())
    oms.reconcile([stop(OrderSide.BUY, 150)], T0, prices=FLAT)
    (w,) = oms.open_orders
    if status is not S.PENDING_NEW:
        oms.on_report(Report(ReportType.ACCEPTED, w.id, T0))
    if status is S.PENDING_CANCEL:
        oms.reconcile([], T1, prices=FLAT)
    elif status is S.PENDING_REPLACE:
        oms.reconcile([stop(OrderSide.BUY, 160)], T1, prices=FLAT)
    assert w.status is status
    return oms, w


@pytest.mark.parametrize(
    "start, kind, expected, price",
    [
        (S.PENDING_NEW, ReportType.ACCEPTED, S.NEW, 150),
        (S.PENDING_NEW, ReportType.REJECTED, S.REJECTED, 150),
        (S.PENDING_CANCEL, ReportType.CANCELED, S.CANCELED, 150),
        (S.PENDING_CANCEL, ReportType.FILLED, S.FILLED, 150),  # 撤單在路上時先成交
        (S.PENDING_REPLACE, ReportType.REPLACED, S.NEW, 160),
        (S.PENDING_REPLACE, ReportType.REPLACE_REJECTED, S.NEW, 150),  # 留著舊內容
        (S.NEW, ReportType.FILLED, S.FILLED, 150),
        (S.NEW, ReportType.EXPIRED, S.EXPIRED, 150),
    ],
)
def test_report_drives_the_client_order(tx, start, kind, expected, price):
    """客戶端那份只照回報變 —— 每一種回報對應一個轉換。"""
    oms, w = oms_in(tx, start)
    oms.on_report(Report(kind, w.id, T1, reason="x"))
    assert (w.status, w.order.trigger) == (expected, on_grid(tx, price))


def test_report_for_a_finished_order_is_ignored(tx):
    """先成交、後到的撤單被拒：單已經結束，不再變，也不報錯。"""
    oms, w = oms_in(tx, S.PENDING_CANCEL)
    oms.on_report(Report(ReportType.FILLED, w.id, T1))
    oms.on_report(Report(ReportType.CANCEL_REJECTED, w.id, T1, reason="單已不在簿上"))
    assert w.status is S.FILLED


# ---------------------------------------------------------------- 端到端


def test_identical_redeclaration_keeps_one_order_through_a_run(tx):
    """沒有 diff 的話每根都是「全撤重掛」，改單歷史與「在外多久」都會被重置。"""
    eng = run(tx, [[stop(OrderSide.BUY, 150)]] * 5, flat_bars(5), risk=NO_LIMITS)

    (only,) = eng.results().orders
    assert only.status is S.NEW


def test_amendment_keeps_one_order_through_a_run(tx):
    bars = flat_bars(3)
    script = [[stop(OrderSide.BUY, 150)], [stop(OrderSide.BUY, 160)], [stop(OrderSide.BUY, 160)]]
    eng = run(tx, script, bars, risk=NO_LIMITS)

    (only,) = eng.results().orders
    # OMS 比對前先對齊網格，所以版本是對齊後的值
    snap = partial(tx.snap, trading_date=bars[0].trading_date)
    v150, v160 = (stop(OrderSide.BUY, p).aligned(snap) for p in (150, 160))
    assert (only.status, only.order) == (S.NEW, v160)
    assert only.versions == [v150, v160]
    # 決策時間是這根收完的時刻，不是起點標籤
    end = timedelta(minutes=1)
    assert (only.created_dt, only.request_dt) == (bars[0].dt + end, bars[1].dt + end)


def test_undeclared_order_ends_canceled_through_a_run(tx):
    eng = run(tx, [[stop(OrderSide.BUY, 150)], []], flat_bars(4), risk=NO_LIMITS)

    (only,) = eng.results().orders
    assert only.status is S.CANCELED


def test_fill_marks_filled_and_trade_traces_both_orders(tx):
    """成交 -> FILLED，而且 Trade 追得到是哪兩張單開、平的。"""
    buy = MarketOrder(side=OrderSide.BUY, qty=1)
    sell = MarketOrder(side=OrderSide.SELL, qty=1)
    acc = Account(500_000.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key))
    eng = run(tx, [[buy], [], [sell]], flat_bars(5), account=acc, risk=NO_LIMITS)

    entry, exit_ = eng.results().orders
    assert entry.status is exit_.status is S.FILLED
    (trade,) = acc.trades
    assert (trade.entry_order_id, trade.exit_order_id) == (entry.id, exit_.id)


def test_order_ids_are_unique_and_increasing(tx):
    """改單不換 id，所以只有換槽位（這裡是每兩根換一次方向）才會發新 id。"""
    side = [OrderSide.BUY, OrderSide.SELL]
    script = [[stop(side[i // 2 % 2], 150 if i // 2 % 2 == 0 else 50)] for i in range(8)]
    eng = run(tx, script, flat_bars(8), risk=NO_LIMITS)

    ids = [o.id for o in eng.results().orders]
    assert len(ids) > 1
    assert ids == sorted(set(ids))


# ---------------------------------------------------------------- 決策時間與回報延遲


def test_negative_latency_is_rejected(tx):
    with pytest.raises(ValueError):
        SimBroker(SimExchange(tx), latency=timedelta(seconds=-1))


def test_ack_waits_for_latency(tx):
    """送出滿 latency 才回報；剛好滿也算。"""
    desk = Desk(tx, latency=timedelta(seconds=90), risk=NO_LIMITS)
    book = desk.declare([stop(OrderSide.BUY, 150)], T0)

    desk.deliver(T0 + timedelta(seconds=89))
    assert statuses(book) == [S.PENDING_NEW]
    desk.deliver(T0 + timedelta(seconds=90))
    assert statuses(book) == [S.NEW]


@pytest.mark.parametrize(
    "latency, filled_on",
    [
        (timedelta(0), 1),  # 零延遲 = 改版前的行為：下一根開盤
        (timedelta(seconds=60), 2),
        (timedelta(seconds=90), 3),  # bar 不能切，回報落在一根中間就等下一根
    ],
)
def test_latency_delays_the_fill_by_whole_bars(tx, latency, filled_on):
    bars = flat_bars(5)
    buy = MarketOrder(side=OrderSide.BUY, qty=1)
    acc = Account(500_000.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key))
    run(tx, [[buy]], bars, account=acc, latency=latency, risk=NO_LIMITS)

    assert acc._lots[0].entry_dt == bars[filled_on].dt


@pytest.mark.parametrize(
    "latency, expected",
    [(timedelta(0), S.CANCELED), (timedelta(seconds=90), S.FILLED)],
)
def test_order_can_fill_while_its_cancel_is_in_flight(tx, latency, expected):
    """
    第 4 根收完撤單，第 5 根價格衝過停損。零延遲時撤單先回報；有延遲時
    交易所上那張仍然有效，先成交、撤單落空。
    """
    bars = flat_bars(8)
    bars[5] = make_bar(bars[5].dt, open=100, high=160, low=99, close=150)
    eng = run(tx, [[stop(OrderSide.BUY, 150)]] * 4 + [[]], bars, latency=latency, risk=NO_LIMITS)

    (only,) = eng.results().orders
    assert only.status is expected


# ---------------------------------------------------------------- 盤別失效（決策 #29）


def close_bars():
    """日盤最後兩根 + 夜盤第一根。15:00 那根衝到 160，掛在 150 的停損買會被觸發。"""
    flat = dict(open=100, high=101, low=99, close=100)
    return [
        make_bar(datetime(2026, 7, 6, 13, 43), **flat),
        make_bar(datetime(2026, 7, 6, 13, 44), **flat),
        make_bar(datetime(2026, 7, 6, 15, 0), open=100, high=160, low=99, close=150),
    ]


@pytest.mark.parametrize("bound, expected", [(True, S.EXPIRED), (False, S.FILLED)])
def test_working_order_expires_at_section_close(tx, bound, expected):
    """日盤掛的單收盤失效，夜盤的價格碰不到它。關掉開關 = WT 的行為，單一直掛著。"""
    eng = run(tx, [[stop(OrderSide.BUY, 150)]] * 3, close_bars(),
              risk=NO_LIMITS, section_bound=bound)

    # 15:00 那根的宣告會再開一張（槽位空了），看的是日盤那張
    assert eng.results().orders[0].status is expected


def test_resting_order_can_still_fill_at_the_closing_instant(tx):
    """
    收盤那一瞬間（13:45:00）的成交是真的，交易所上掛著的單要撮得到，之後才失效。用限價：
    停損在券商，那一刻才觸發的子單送到時已經收盤（決策 #38）。
    """
    bars = [
        make_bar(datetime(2026, 7, 6, 13, 43), open=100, high=101, low=99, close=100),
        make_bar(datetime(2026, 7, 6, 13, 44), open=100, high=101, low=99, close=100),
        make_bar(datetime(2026, 7, 6, 13, 45), open=160, high=160, low=160, close=160),
    ]
    sell = LimitOrder(side=OrderSide.SELL, qty=1, price=150)
    eng = run(tx, [[sell]] * 3, bars, risk=NO_LIMITS)
    assert eng.results().orders[0].status is S.FILLED


def test_order_arriving_before_close_belongs_to_that_session(tx):
    """
    13:44 決策、延遲 30 秒 -> 13:44:30 到達，屬於日盤。bar 不能切，回報要等 15:00
    那根，而那時日盤已經收了 -> 直接失效，不會被夜盤撮到。
    """
    eng = run(tx, [[stop(OrderSide.BUY, 150)]] * 3, close_bars(),
              risk=NO_LIMITS, latency=timedelta(seconds=30))

    # 屬於夜盤的話會被 15:00 那根撮到 —— 失效就表示它屬於日盤
    assert eng.results().orders[0].status is S.EXPIRED


def test_order_decided_at_close_is_rejected(tx):
    """
    13:44 那根收完（13:45:00）下的市價單：送達時日盤已不收單 -> 交易所拒單，
    不會被排進夜盤在 15:00 成交（預約單是券商的服務，交易所不做）。
    """
    buy = MarketOrder(side=OrderSide.BUY, qty=1)
    acc = Account(500_000.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key))
    eng = run(tx, [[], [buy]], close_bars(), account=acc, risk=NO_LIMITS)

    (only,) = eng.results().orders
    assert (only.status, only.reject_reason) == (S.REJECTED, "非交易時段")
    assert acc.position == 0


def test_reserved_order_decided_at_close_fills_at_the_next_open(tx):
    """同一張市價單包成預約單：券商扣到夜盤開盤才送，15:00 那根以開盤價成交。"""
    buy = ReservedOrder(MarketOrder(side=OrderSide.BUY, qty=1))
    acc = Account(500_000.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key))
    eng = run(tx, [[], [buy]], close_bars(), account=acc, risk=NO_LIMITS)

    (only,) = eng.results().orders
    assert only.status is S.FILLED
    assert acc.position == 1
    assert acc.unrealized(100) == 0  # 成交在 15:00 那根的開盤 100


def test_cancel_arriving_after_close_leaves_the_order_expired(tx):
    """撤單在收盤後才到 -> 單已經失效，結果是 EXPIRED 而不是 CANCELED。"""
    eng = run(tx, [[stop(OrderSide.BUY, 150)], []], close_bars(), risk=NO_LIMITS)

    (only,) = eng.results().orders
    assert only.status is S.EXPIRED


def test_exchange_rejects_order_over_qty_cap(tx):
    eng = run(tx, [[stop(OrderSide.BUY, 150, qty=2)]], flat_bars(3), max_order_qty=1, risk=NO_LIMITS)

    (only,) = eng.results().orders
    assert only.status is S.REJECTED
    assert "上限" in only.reject_reason


def test_rejected_replace_keeps_the_old_content(tx):
    """改單被拒 -> 單維持原內容與原狀態（FIX OrderCancelReject），不是 REJECTED。"""
    desk = Desk(tx, max_order_qty=1, risk=NO_LIMITS)
    book = desk.declare([stop(OrderSide.BUY, 150)], T0)
    desk.deliver(T1)
    book = desk.declare([stop(OrderSide.BUY, 160, qty=2)], T1)
    desk.deliver(T1)

    (w,) = book
    assert (w.status, w.order.trigger, w.order.qty) == (S.NEW, on_grid(tx, 150), 1)
    assert [v.trigger for v in w.versions] == [on_grid(tx, 150)]
    assert w.reject_reason


# ---------------------------------------------------------------- 客戶端事前檢查（決策 #29）


def working(order_id, order, status=S.NEW):
    return ClientOrder(order_id, order, T0, status)


def risk_desk(tx, max_position, position=0):
    acc = Account(500_000.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key))
    if position:
        acc.apply_fill(T0, 100.0, position)
    return Desk(tx, account=acc, risk=RiskManager(max_position=max_position))


def test_position_limit_counts_open_orders_on_the_same_side(tx):
    """最壞情況：在外的同向單全部成交。只看這一張的話兩張各自都過得了。"""
    oms = risk_desk(tx, max_position=1).oms
    others = [working(1, LimitOrder(OrderSide.BUY, 1, 90))]

    assert not oms._risk_allows(stop(OrderSide.BUY, 150), others, T0, FLAT)
    assert oms._risk_allows(stop(OrderSide.SELL, 50), others, T0, FLAT)  # 反向不疊加
    assert len(oms.blocked) == 1


def holding(position):
    """風控只讀帳戶的部位：真的 `Account` 不能直接設部位，用一個只有 `position` 的替身。"""
    return SimpleNamespace(position=position)


def test_worst_case_counts_each_direction_separately():
    """
    最壞情況分方向算：往買那邊推的全部成交、往賣那邊推的都不成交（反之亦然）—— 用淨額會讓
    限價買與限價賣互相抵掉。觸價看它觸發後送的那張。
    """
    risk = RiskManager(max_position=5)
    others = [
        working(1, MarketOrder(OrderSide.BUY, 1)),
        working(2, LimitOrder(OrderSide.SELL, 2, 110)),
        working(3, TouchOrder(trigger=120, cross=Cross.UP,
                              order=MarketOrder(OrderSide.BUY, 3))),
    ]
    # 買方向：1（部位）+ 1 + 3 = 5；賣方向：1 - 2 = -1
    assert risk.check(LimitOrder(OrderSide.BUY, 1, 90), others, holding(1), prices=FLAT)  # 6 > 5
    assert not risk.check(LimitOrder(OrderSide.SELL, 4, 110), others, holding(1), prices=FLAT)  # -5
    assert risk.check(LimitOrder(OrderSide.SELL, 5, 110), others, holding(1), prices=FLAT)  # -6


def oca(*legs):
    """(trigger, cross, side, qty) -> 一張 OCA。"""
    return OCAOrder(legs=tuple(
        TouchOrder(trigger=t, cross=c, order=MarketOrder(side, q)) for t, c, side, q in legs
    ))


def test_an_oca_is_checked_leg_by_leg():
    """
    OCA 只會有一腳成交：每一腳各算一次最壞部位，任何一腳超過就擋整張（不能只送一半）。
    在外的 OCA 往一個方向只算它最大的那一腳。部位 +1、上限 5：
    買方向 1 + 1（市價買）+ 3（OCA 的買腳）= 5；賣方向 1 - 2（限價賣）- 2（OCA 的賣腳）= -3。
    """
    B, S, UP, DN = OrderSide.BUY, OrderSide.SELL, Cross.UP, Cross.DOWN
    risk = RiskManager(max_position=5)
    others = [
        working(1, MarketOrder(B, 1)),
        working(2, LimitOrder(S, 2, 110)),
        working(3, oca((120, UP, B, 3), (80, DN, S, 2))),
    ]
    assert risk.check(oca((120, UP, B, 1), (80, DN, S, 3), (90, DN, S, 1)), others, holding(1), prices=FLAT)  # 買 1 -> 6
    assert risk.check(oca((80, DN, S, 3), (90, DN, S, 1)), others, holding(1), prices=FLAT)  # 賣 3 -> -6
    assert not risk.check(oca((80, DN, S, 2), (90, DN, S, 1)), others, holding(1), prices=FLAT)  # 最壞 -5
    assert risk.check(oca((90, DN, S, 1), (80, DN, S, 3)), others, holding(1), prices=FLAT)  # 第一腳 -4 過、第二腳 -6 不過


def test_an_open_oca_counts_its_largest_leg_not_their_sum():
    """同方向的兩腳不會都成交：賣 3 或賣 1，往賣那邊最多是 3，不是 4。"""
    risk = RiskManager(max_position=4)
    others = [working(1, oca((80, Cross.DOWN, OrderSide.SELL, 3),
                             (120, Cross.UP, OrderSide.SELL, 1)))]
    assert not risk.check(LimitOrder(OrderSide.SELL, 1, 110), others, holding(0), prices=FLAT)  # -4


def test_declaring_an_oca_every_bar_moves_it_then_fills_one_leg(tx):
    """
    宣告式：每根重講一張價位移動的 OCA，OMS 看到同樣結構就送改單（同一張單、id 不變）；
    觸發那一腳成交後部位就是它的方向，另一腳不會再成交。成交後策略不再宣告（不然 OMS 會開
    一張新的 OCA —— 那是另一張單）。
    """
    def declare(i):
        return [oca((150 + i, Cross.UP, OrderSide.BUY, 1), (50 - i, Cross.DOWN, OrderSide.SELL, 1))]

    bars = flat_bars(3) + [
        make_bar(datetime(2026, 7, 6, 10, 3), open=100, high=160, low=99, close=155),
        make_bar(datetime(2026, 7, 6, 10, 4), open=150, high=150, low=40, close=45),
    ]
    eng = run(tx, [declare(i) for i in range(3)], bars, risk=NO_LIMITS)

    (w,) = eng.results().orders
    assert w.status is S.FILLED
    assert len(w.versions) == 3  # 宣告了 3 次、價位都不同：開單一次、改單兩次
    assert eng._account.position == 1  # 漲到那一腳；隔一根跌破 50 也沒有再賣


def test_reducing_order_passes_even_when_over_limit(tx):
    """部位已經超限時，減倉的單照樣放行 —— 擋它只會讓風險更大。"""
    oms = risk_desk(tx, max_position=1, position=3).oms
    assert oms._risk_allows(stop(OrderSide.SELL, 50), [], T0, FLAT)
    assert not oms._risk_allows(stop(OrderSide.BUY, 150), [], T0, FLAT)


def test_blocked_new_order_never_reaches_the_book(tx):
    eng = run(tx, [[stop(OrderSide.BUY, 150, qty=2)]], flat_bars(3),
              risk=RiskManager(max_position=1))

    assert eng.results().orders == []
    (blocked,) = eng.results().blocked
    assert blocked.order.qty == 2


def test_blocked_replace_keeps_the_old_order(tx):
    """擋的是請求，不是宣告 —— 改單被擋時舊單留著，不會被當成「沒宣告」而撤掉。"""
    desk = risk_desk(tx, max_position=1)
    book = desk.declare([stop(OrderSide.BUY, 150)], T0)
    desk.deliver(T1)
    book = desk.declare([stop(OrderSide.BUY, 160, qty=2)], T1)

    (w,) = book
    assert (w.status, w.order.trigger) == (S.NEW, on_grid(tx, 150))
    assert len(desk.oms.blocked) == 1
