"""
`SimExchange._try_fill` 的撮合測試 —— TODO 的 [0.1]。停損先 `release` 成子單再撮，跟交易所一樣。

為什麼需要這支：verify_futures.py 的四階段對帳雖然是真實資料的回歸測試，但基準策略
（DualThrust）只用市價單、只做 1 口。也就是說 LIMIT 的兩條分支、STOP 的兩條分支、
以及所有「跳空」路徑，**寫完之後從來沒有被執行過**。

斷言的重點是**成交價**而不是「有沒有成交」。把 min 寫成 max 不會讓任何一筆交易消失，
只會讓每一筆都便宜或貴一點 —— 那正是回測最危險的失敗模式：不報錯，安靜地給你錯的
答案。只驗「有沒有成交」的測試完全擋不住這種改動。

分成兩層（依據 Design 決策 #13）：
  - 個案表：釘住每條分支「該成交在哪個價位」，包含跳空與邊界值。
  - 不變式：Design 把「成交價落在 [low, high] 之外」「限價買單成交在高於委託價」
    列為**客觀錯誤**（有標準答案的 bug，不是假設的選擇）。那種東西該用隨機輸入去轟，
    不是列舉個案。
"""

from datetime import datetime

import pytest
from core.instrument import Instrument
from core.sim.exchange import SimExchange
from hypothesis import given
from hypothesis import strategies as st
from model.order import Cross, LimitOrder, MarketOrder, Order, OrderSide, TouchOrder

from tests.backtest.helpers import make_bar

DT = datetime(2026, 8, 3, 9, 0)

# 刻意用整數且彼此拉開的價位，讓每個斷言一眼看得出是哪條路徑：
#   low 90 ---- open 100 ---- close 105 ---- high 110
BAR = make_bar(DT, open=100.0, high=110.0, low=90.0, close=105.0)
TX = Instrument("TAIFEX", "TX", contract="HOT")  # tick=1、multiplier=200，剛好符合下面的假價位


@pytest.fixture(scope="module")
def fill():
    """
    回傳一個 `fill(order, bar)`。

    建一個真的 `SimExchange` 來呼叫，而不是用未綁定的方式傳 None —— 這樣哪天它
    開始依賴更多 self 的狀態，這支測試不會因為呼叫方式取巧而漏掉。
    """
    return _filler(SimExchange(TX), factor=1.0)


def _filler(exchange: SimExchange, *, factor: float):
    """單張的撮合：停損先 `release`，沒觸發不成交、觸發了用到達價撮子單。"""

    def fill(order: Order, bar=BAR) -> float | None:
        if isinstance(order, TouchOrder):
            released = order.release(bar)
            if released is None:
                return None
            return exchange._try_fill(released.order, bar, factor, released.price)
        return exchange._try_fill(order, bar, factor)

    return fill


def order(side: OrderSide, kind: str, price: float | None = None) -> Order:
    """個案表用 MARKET / LIMIT / STOP 標記單別，這裡對到實際的類別（停損是停損市價）。"""
    if kind == MARKET:
        return MarketOrder(side=side, qty=1)
    if kind == LIMIT:
        return LimitOrder(side=side, qty=1, price=price)
    return TouchOrder(
        trigger=price,
        cross=Cross.UP if side == OrderSide.BUY else Cross.DOWN,
        order=MarketOrder(side=side, qty=1),
    )


BUY, SELL = OrderSide.BUY, OrderSide.SELL
MARKET, LIMIT, STOP = "market", "limit", "stop"


# ---------------------------------------------------------------- 個案表

# (說明, side, 類型, 委託價, 期望成交價 None=不成交)
# 第一欄是測試 ID，用英文。它同時是命令列的選擇器 —— 想單獨重跑一條時是
# `pytest "...::test_fill_price[stop_buy_gap_up_fills_at_open]"`，中文打不進去，
# 而且 pytest 預設會把非 ASCII escape 成 \uXXXX，反而更難讀。中文說明留在行末註解。
#
#  (id, side, 類型, 委託價, 期望成交價 None=不成交)
CASES = [
    # 市價：永遠成交在 open，跟 high/low 在哪無關
    ("market_buy", BUY, MARKET, None, 100.0),
    ("market_sell", SELL, MARKET, None, 100.0),
    # 限價買：觸發 low <= price，成交 min(price, open)
    ("limit_buy_at_price", BUY, LIMIT, 95.0, 95.0),  # 價格回落到 95，成交在委託價
    (
        "limit_buy_gap_down_fills_at_open",
        BUY,
        LIMIT,
        105.0,
        100.0,
    ),  # 開盤就低於委託價，撿到 open（比掛的好）
    (
        "limit_buy_price_equals_low",
        BUY,
        LIMIT,
        90.0,
        90.0,
    ),  # 邊界：正好等於 low，判斷式是 <=
    ("limit_buy_price_equals_open", BUY, LIMIT, 100.0, 100.0),  # 邊界：正好等於 open
    ("limit_buy_below_low_no_fill", BUY, LIMIT, 89.99, None),  # 價格沒跌到
    # 限價賣：觸發 price <= high，成交 max(price, open)
    ("limit_sell_at_price", SELL, LIMIT, 105.0, 105.0),  # 價格漲上來，成交在委託價
    (
        "limit_sell_gap_up_fills_at_open",
        SELL,
        LIMIT,
        95.0,
        100.0,
    ),  # 開盤就高於委託價，撿到 open（比掛的好）
    ("limit_sell_price_equals_high", SELL, LIMIT, 110.0, 110.0),  # 邊界：正好等於 high
    ("limit_sell_above_high_no_fill", SELL, LIMIT, 110.01, None),  # 價格沒漲到
    # 停損買（突破追價）：觸發 price <= high，成交 max(price, open)
    ("stop_buy_at_price", BUY, STOP, 105.0, 105.0),  # 盤中突破，成交在停損價
    (
        "stop_buy_gap_up_fills_at_open",
        BUY,
        STOP,
        95.0,
        100.0,
    ),  # 開盤就跳過停損價，只能吃 open（比掛的差）
    ("stop_buy_price_equals_high", BUY, STOP, 110.0, 110.0),  # 邊界：正好等於 high
    ("stop_buy_above_high_no_fill", BUY, STOP, 110.01, None),  # 沒被觸發
    # 停損賣：觸發 low <= price，成交 min(price, open)
    ("stop_sell_at_price", SELL, STOP, 95.0, 95.0),  # 盤中跌破，成交在停損價
    (
        "stop_sell_gap_down_fills_at_open",
        SELL,
        STOP,
        105.0,
        100.0,
    ),  # 開盤就跳過停損價，只能吃 open（比掛的差）
    ("stop_sell_price_equals_low", SELL, STOP, 90.0, 90.0),  # 邊界：正好等於 low
    ("stop_sell_below_low_no_fill", SELL, STOP, 89.99, None),  # 沒被觸發
]


@pytest.mark.parametrize(
    "side,order_type,price,expected",
    [c[1:] for c in CASES],
    ids=[c[0] for c in CASES],
)
def test_fill_price(fill, side, order_type, price, expected):
    assert fill(order(side, order_type, price), BAR) == expected


def test_gap_helps_limit_but_hurts_stop(fill):
    """
    同一根跳空的 bar，限價與停損的方向相反 —— 這是整個 min/max 設計的重點，
    值得一條獨立的測試把它釘死，而不是散在上面的表格裡。
    """
    # 開盤 100。掛在 105：
    #   限價買（想買便宜）-> 撿到 100，比 105 好
    #   停損賣（想跌破就跑）-> 只能賣 100，比 105 差
    assert fill(order(BUY, LIMIT, 105.0), BAR) == 100.0
    assert fill(order(SELL, STOP, 105.0), BAR) == 100.0

    # 掛在 95：
    #   限價賣（想賣貴）-> 撿到 100，比 95 好
    #   停損買（想突破就追）-> 只能買 100，比 95 差
    assert fill(order(SELL, LIMIT, 95.0), BAR) == 100.0
    assert fill(order(BUY, STOP, 95.0), BAR) == 100.0


def test_market_ignores_the_rest_of_the_bar(fill):
    """市價單只看 open。把 high/low/close 換掉不該影響結果。"""
    wild = make_bar(DT, open=100.0, high=9999.0, low=0.01, close=42.0)
    assert fill(order(BUY, MARKET), wild) == 100.0
    assert fill(order(SELL, MARKET), wild) == 100.0


# ---------------------------------------------------------------- 不變式


@st.composite
def bars(draw):
    """合法的 bar：low <= open <= high 且 low <= close <= high。"""
    px = st.floats(
        min_value=1.0, max_value=10_000.0, allow_nan=False, allow_infinity=False
    )
    low = draw(px)
    high = draw(
        st.floats(
            min_value=low,
            max_value=low + 1_000.0,
            allow_nan=False,
            allow_infinity=False,
        )
    )
    inside = st.floats(
        min_value=low, max_value=high, allow_nan=False, allow_infinity=False
    )
    return make_bar(
        dt=DT, open=draw(inside), high=high, low=low, close=draw(inside), volume=1.0
    )


prices = st.floats(
    min_value=0.5, max_value=12_000.0, allow_nan=False, allow_infinity=False
)
sides = st.sampled_from([BUY, SELL])


@given(bar=bars(), side=sides, order_type=st.sampled_from([LIMIT, STOP]), price=prices)
def test_fill_price_never_leaves_the_bar(fill, bar, side, order_type, price):
    """
    Design 決策 #13 把「成交價落在 bar 的 [low, high] 之外」列為**客觀錯誤** ——
    有標準答案的 bug，不是假設的選擇。所以用隨機輸入去轟，不是列舉個案。
    """
    got = fill(order(side, order_type, price), bar)
    if got is not None:
        assert bar.low <= got <= bar.high


@given(bar=bars(), price=prices)
def test_limit_never_fills_worse_than_its_price(fill, bar, price):
    """
    同樣出自決策 #13：「限價買單成交在高於委託價」是 bug。
    限價的意義就是「這個價或更好」，所以買不會買貴、賣不會賣便宜。
    """
    got = fill(order(BUY, LIMIT, price), bar)
    if got is not None:
        assert got <= price

    got = fill(order(SELL, LIMIT, price), bar)
    if got is not None:
        assert got >= price


@given(bar=bars(), price=prices)
def test_stop_never_fills_better_than_its_price(fill, bar, price):
    """
    停損的方向相反：它是「觸發後用當時能拿到的價成交」，所以只會等於或**差於**委託價。
    若哪天出現比委託價好的成交，代表撮合偷跑了對自己有利的一邊 —— 那是 [1.1] 想抓的
    樂觀偏差，這條測試讓它不會無聲發生。
    """
    got = fill(order(BUY, STOP, price), bar)
    if got is not None:
        assert got >= price

    got = fill(order(SELL, STOP, price), bar)
    if got is not None:
        assert got <= price


@given(
    bar=bars(),
    side=sides,
    order_type=st.sampled_from([MARKET, LIMIT, STOP]),
    price=prices,
)
def test_deterministic(fill, bar, side, order_type, price):
    """
    決策 #13 的最後一條客觀錯誤：「同輸入跑兩次結果不同」。
    引擎現在是純 Python、單執行緒、無亂數，所以這條應該恆成立 —— 但沒測過就只是推測。
    """
    o = order(side, order_type, None if order_type is MARKET else price)
    assert fill(o, bar) == fill(o, bar)


# ---------------------------------------------------------------- 滑價（[1.1]）


def fill_with(slippage_ticks: int, factor: float = 1.0):
    """回傳一個套用了指定滑價的 `fill(order, bar)`。"""
    return _filler(SimExchange(TX, slippage_ticks=slippage_ticks), factor=factor)


@pytest.mark.parametrize(
    "side,order_type,price",
    [
        (BUY, MARKET, None),
        (SELL, MARKET, None),
        (BUY, LIMIT, 95.0),
        (SELL, LIMIT, 105.0),
        (BUY, STOP, 105.0),
        (SELL, STOP, 95.0),
    ],
    ids=["mkt_buy", "mkt_sell", "lmt_buy", "lmt_sell", "stp_buy", "stp_sell"],
)
def test_zero_slippage_changes_nothing(fill, side, order_type, price):
    """
    滑價 0 必須跟加這個功能之前**逐位元相同** —— verify_*.py 的四階段對帳靠這個前提。
    """
    o = order(side, order_type, price)
    assert fill_with(0)(o) == fill(o, BAR)


def test_market_slips_against_you():
    """市價買貴、市價賣便宜。方向搞反的話損益會憑空變好，而且不會報錯。"""
    assert fill_with(1)(order(BUY, MARKET)) == pytest.approx(101.0)  # open 100 + 1
    assert fill_with(1)(order(SELL, MARKET)) == pytest.approx(99.0)


def test_slippage_is_not_capped_by_the_bar():
    """
    滑價**不夾**在 bar 範圍內 —— 刻意對齊 WT（決策 #18）。

    理由：bar 記的是**成交**，買賣價差在它的外圍。下市價單吃的是 ask，若那一分鐘
    沒人打到 ask，它就不會出現在 bar 裡 —— 但你確實付了那個價。

    實測 WT 的成交價有 14.5% 落在 bar 之外，每筆剛好超出一跳，證實它就是這樣做的。

    曾經做成夾住（保住舊的不變式），結果實得滑價只有 85.5%，而且階段二/三
    對帳出現 32% / 86% 的差異 —— 那會讓對帳失去偵錯能力。取捨寫在決策 #17。
    """
    # bar: low 90 / open 100 / high 110
    assert fill_with(50)(order(BUY, MARKET)) == pytest.approx(150.0)
    assert fill_with(50)(order(SELL, MARKET)) == pytest.approx(50.0)


def test_slippage_does_not_change_whether_an_order_fills():
    """
    滑價只調整成交價，**不影響成不成交** —— 觸發條件與滑價 0 時完全相同。

    另一種做法是讓滑價收緊觸發（「滑太多就不成交」），那樣成交價必然留在 bar 內；
    但 WT 不是那樣做的，而且那會讓成交筆數隨滑價變動，混淆「成本」與「母體」
    兩件事。決策 #18 選擇對齊 WT。
    """
    o = order(BUY, STOP, 108.0)  # 觸發：108 <= high(110)
    assert fill_with(0)(o) == pytest.approx(108.0)
    assert fill_with(1)(o) == pytest.approx(109.0)
    assert fill_with(3)(o) == pytest.approx(111.0)  # 超出 high，照樣成交

    never = order(BUY, STOP, 120.0)  # 不觸發：120 > high
    assert fill_with(0)(never) is None
    assert fill_with(9)(never) is None  # 滑價不會讓它變成成交


def test_stop_sell_slippage_is_mirrored():
    """賣方向鏡像：停損賣 @92 觸發後成交在 92，滑價往下扣，可以低於 low。"""
    o = order(SELL, STOP, 92.0)
    assert fill_with(0)(o) == pytest.approx(92.0)
    assert fill_with(2)(o) == pytest.approx(90.0)
    assert fill_with(3)(o) == pytest.approx(89.0)  # 低於 low(90)，照樣成交


def test_limit_is_untouched_by_slippage():
    """
    限價單不滑價 —— 成交就是拿到自己的價或更好。給它加價格滑價是**錯的**；
    它正確的悲觀是降低成交機率（[1.4]「要求穿過而非觸及」）。
    """
    for o in (order(BUY, LIMIT, 95.0), order(SELL, LIMIT, 105.0)):
        assert fill_with(0)(o) == fill_with(3)(o)


def test_slippage_on_tiered_ticks_walks_across_levels():
    """
    股票分級跳動：滑價沿著網格走，可能跨過級距 —— 999 元往上兩跳是 999 -> 1000 -> 1005，不是 1001；
    往下兩跳是 997（還在一跳 1 元那一級）。
    """
    stk = Instrument("TWSE", "STK", contract="2330")
    bar = make_bar(DT, open=999.0, high=1010.0, low=990.0, close=1000.0)
    fill = _filler(SimExchange(stk, slippage_ticks=2), factor=1.0)
    assert fill(order(BUY, MARKET), bar) == 1005.0
    assert fill(order(SELL, MARKET), bar) == 997.0


def test_slippage_scales_with_the_hot_factor():
    """
    tick 是 RAW 空間的量，HOT 上一跳是 tick × factor。不乘的話成交價會落在
    網格外，把 [1.8] 做的事抵消掉 —— 而且滑價為 0 時任何測試都抓不到。
    """
    f = 1.002908409
    assert fill_with(1, factor=f)(order(BUY, MARKET)) == pytest.approx(100.0 + f)
    assert fill_with(1, factor=f)(order(SELL, MARKET)) == pytest.approx(100.0 - f)


@given(
    bar=bars(),
    side=sides,
    order_type=st.sampled_from([MARKET, LIMIT, STOP]),
    price=prices,
    slip=st.integers(min_value=0, max_value=5),
)
def test_fill_price_is_never_better_than_the_bar(bar, side, order_type, price, slip):
    """
    加了滑價之後，`[low, high]` 這條不變式要**重述**（決策 #17）：

        舊：low <= fill <= high
        新：買不得低於 low、賣不得高於 high —— 成交價不得**優於** bar 的範圍

    原本的雙邊界限制其實過嚴。真正要防的是「用資料裡沒發生過的價格**占便宜**」；
    往不利方向跑出範圍是滑價的正常結果，不是 bug。舊版的雙邊形式在滑價 0 時
    仍然成立，由既有的 `test_fill_price_never_leaves_the_bar` 繼續守著。
    """
    o = order(side, order_type, None if order_type is MARKET else price)
    got = fill_with(slip)(o, bar)
    if got is not None:
        if side is BUY:
            assert got >= bar.low
        else:
            assert got <= bar.high
