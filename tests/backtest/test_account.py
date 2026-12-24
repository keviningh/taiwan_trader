"""
`Account` 的記帳不變式測試 —— TODO 的 [0.2]。

為什麼需要這支：`verify_*.py` 跟 WT 對帳只看得到**最終的損益總和**。中間的記帳等式
有沒有成立、手續費有沒有攤分對、FIFO 有沒有照順序消化，它完全看不到 —— 只要總數
湊得起來，過程錯了也照樣顯示「完全一致 ✓」。

⚠️ docstring 列的三條等式（cash / position / equity）在現行實作下是**恆真的**，
因為 cash 和 position 都是算出來的 property 而不是獨立維護的欄位：

    cash     -> return self._initial_capital + self._realized - self._fee
    position -> return sum(lot.qty for lot in self._lots)

測它們等於在測 `a == a`。真正會失敗的不變式在下一層 —— `realized` 與 `fee` 有沒有
被正確累加。這支測的是那一層：

    P1  position == 所有 apply_fill 帶號 qty 的總和
    P2  realized == sum(t.gross_pnl for t in trades)
    P3  fee      == sum(t.fee for t in trades) + open_fee × |position|

P3 是攤分那行（`lot.fee * ratio`）的守門員。把 ratio 拿掉的話**總手續費不會變**
（所以只看總額的測試抓不到），但 P3 會炸 —— 因為已平倉的那筆會吃掉整批的開倉費，
留在帳上的批次就少算了。
"""

from datetime import datetime, timedelta

import pytest
from common.products import TaxRates
from core.account import Account, Commission
from hypothesis import given
from hypothesis import strategies as st

# 用 TX 的真實規格，數字看起來才有感覺。價格都取整十，損益一眼算得出來：
#   1 口 從 100 到 110 -> (110-100) x 1 x 200 = 2000
TX_MULTIPLIER = 200.0
NO_TAX = TaxRates(buy=0.0, sell=0.0, sell_daytrade=0.0)
TX_COMMISSION = Commission(amount=40.0, by_volume=True)

# 含稅。稅按**成交金額**計（price × multiplier × |qty|），所以不同價位的成本不同 ——
# 這正是為什麼 P3 的守恆式不能再寫成 `open_fee × |position|` 那種封閉形式。
# 稅率刻意取 0.001（不是真實的 0.00002），讓手算的期望值是整數好驗。
TAXED = TaxRates(buy=0.001, sell=0.001, sell_daytrade=0.001)

# 股票：手續費是**成交金額的比率**、證交稅只在賣出課、當沖減半。
# multiplier=1、數字取得整齊，好手算：成交金額 = price × qty。
STOCK_MULTIPLIER = 1.0
STOCK_TAX = TaxRates(buy=0.0, sell=0.003, sell_daytrade=0.0015)
STOCK_COMMISSION = Commission(amount=0.001, by_volume=False)  # 0.1%（真實是 0.1425%，取整好驗）
INITIAL = 500_000.0

# 金額比對的容差。`pytest.approx` 的預設絕對容差是 1e-12，**比浮點雜訊本身還小** ——
# 期望值剛好落在雜訊量級時就會誤報。實際踩過：序列 [(-2, 91.0), (3, 50.00000000000001)]
# 讓期望值變成 -1.42e-12，而實得是精確的 0.0，差 1.42e-12 > 1e-12，測試就紅了。
# 那不是記帳錯誤，是容差設得比要量的東西還細。1e-6 元遠低於任何有意義的金額。
MONEY_ABS = 1e-6
MONEY_REL = 1e-9
T0 = datetime(2026, 8, 3, 9, 0)


def at(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


@pytest.fixture
def acc() -> Account:
    return Account(INITIAL, multiplier=TX_MULTIPLIER, tax=NO_TAX, commission=TX_COMMISSION)


# ---------------------------------------------------------------- 情境


def test_open_long(acc):
    acc.apply_fill(at(0), 100.0, 1)

    assert acc.position == 1
    assert acc.fee == 40.0  # 只有開倉費
    assert acc.realized == 0.0  # 還沒平倉
    assert acc.trades == []
    assert acc.unrealized(100.0) == 0.0  # 用成本價評價 -> 0
    assert acc.unrealized(110.0) == 2000.0
    assert acc.cash == INITIAL - 40.0
    assert acc.equity(110.0) == INITIAL - 40.0 + 2000.0


def test_open_short_is_mirrored(acc):
    """做空的損益方向必須相反 —— 帶號 qty 一路貫穿到 _lot_pnl。"""
    acc.apply_fill(at(0), 100.0, -1)

    assert acc.position == -1
    assert acc.unrealized(90.0) == 2000.0  # 跌了才賺
    assert acc.unrealized(110.0) == -2000.0


def test_add_to_position(acc):
    """加碼：同向成交只會新增批次，不會產生交易。"""
    acc.apply_fill(at(0), 100.0, 1)
    acc.apply_fill(at(1), 110.0, 1)

    assert acc.position == 2
    assert acc.fee == 80.0
    assert acc.trades == []
    # 兩批各自用自己的成本評價：(120-100) + (120-110) = 30 點
    assert acc.unrealized(120.0) == 30.0 * 200.0


def test_full_close(acc):
    acc.apply_fill(at(0), 100.0, 1)
    acc.apply_fill(at(1), 110.0, -1)

    assert acc.position == 0
    assert acc.realized == 2000.0
    assert acc.fee == 80.0  # 開 40 + 平 40
    assert acc.unrealized(999.0) == 0.0  # 沒持倉，評價價格無關緊要
    assert acc.cash == INITIAL + 2000.0 - 80.0

    (t,) = acc.trades
    assert (t.qty, t.entry_price, t.exit_price) == (1, 100.0, 110.0)
    assert t.gross_pnl == 2000.0
    assert t.fee == 80.0


def test_partial_close(acc):
    """部分平倉：一批 2 口只平掉 1 口，剩下的要留在帳上。"""
    acc.apply_fill(at(0), 100.0, 2)
    acc.apply_fill(at(1), 110.0, -1)

    assert acc.position == 1
    assert acc.realized == 2000.0  # 只實現了平掉那 1 口
    assert acc.unrealized(110.0) == 2000.0  # 剩下那口的浮動

    (t,) = acc.trades
    assert t.qty == 1
    # 開倉費 80 元攤給平掉的那 1 口 -> 40，加上平倉費 40
    assert t.fee == 80.0


def test_reversal(acc):
    """
    反手：多 1 口時賣 2 口 —— 先 FIFO 消化掉多單，沒消化完的 1 口變成新的空單。
    這是 _reduce_lots 最危險的路徑，它同時改 _lots / _realized / _fee / _trades。
    """
    acc.apply_fill(at(0), 100.0, 1)
    acc.apply_fill(at(1), 110.0, -2)

    assert acc.position == -1  # 反手成功
    assert acc.realized == 2000.0  # 只實現原本那口多單
    assert len(acc.trades) == 1  # 新開的空單還沒平，不算交易
    assert acc.fee == 120.0  # 開 40 + 平 40 + 新倉開 40
    assert acc.unrealized(110.0) == 0.0  # 新空單的成本就是 110


def test_fifo_consumes_oldest_lot_first(acc):
    """
    多批時必須從最早的批次開始消化（Design 決策 #8：用 FIFO 不用加權平均）。
    兩批成本不同，所以順序錯了 gross_pnl 會不一樣 —— 這就是可觀察的差異。
    """
    acc.apply_fill(at(0), 100.0, 1)  # 第一批，成本 100
    acc.apply_fill(at(1), 110.0, 1)  # 第二批，成本 110
    acc.apply_fill(at(2), 120.0, -2)  # 全平

    first, second = acc.trades
    assert first.entry_price == 100.0  # 先進先出
    assert first.entry_dt == at(0)
    assert second.entry_price == 110.0
    assert first.gross_pnl == 20.0 * 200.0
    assert second.gross_pnl == 10.0 * 200.0
    assert acc.realized == 30.0 * 200.0


def test_fee_is_prorated_across_partial_closes(acc):
    """
    攤分那行（`lot.fee * ratio`）單獨一條測試 —— TODO [0.2] 明列。

    一批 2 口的開倉費是 80。平掉 1 口時只該帶走 40，另外 40 要留在帳上等第二口平倉。
    把 ratio 拿掉的話**總手續費完全不變**（第一筆吃 120、第二筆只剩 40），所以只斷言
    acc.fee 的測試抓不到；必須逐筆看 trade.fee。
    """
    acc.apply_fill(at(0), 100.0, 2)  # 開倉費 80（一批 2 口）
    acc.apply_fill(at(1), 110.0, -1)  # 平 1 口
    acc.apply_fill(at(2), 120.0, -1)  # 再平 1 口

    first, second = acc.trades
    assert first.fee == 80.0  # 攤到的開倉費 40 + 平倉費 40
    assert second.fee == 80.0  # 剩下的開倉費 40 + 平倉費 40
    assert acc.fee == 160.0  # 總額：開 80 + 平 80


def test_tax_is_charged_on_turnover_both_sides():
    """
    稅按**成交金額**計（price × multiplier × |qty|），開倉與平倉各課一次。
      買 1 口 @100：turnover 100×200×1 = 20,000 -> 稅 20
      賣 1 口 @110：turnover 110×200×1 = 22,000 -> 稅 22
    """
    acc = Account(INITIAL, multiplier=TX_MULTIPLIER, tax=TAXED, commission=TX_COMMISSION)
    acc.apply_fill(at(0), 100.0, 1)
    assert acc.tax == pytest.approx(20.0)
    assert acc.commission == 40.0

    acc.apply_fill(at(1), 110.0, -1)
    assert acc.tax == pytest.approx(42.0)
    assert acc.commission == 80.0
    assert acc.fee == pytest.approx(122.0)


def test_tax_uses_the_rate_of_the_fill_direction():
    """
    台股證交稅只在賣出課 —— 稅率要用**那一筆成交的方向**查，而平倉方向跟持倉相反
    （平多是賣、平空是買）。
    """
    sell_only = TaxRates(buy=0.0, sell=0.001, sell_daytrade=0.001)

    long_trip = Account(INITIAL, multiplier=TX_MULTIPLIER, tax=sell_only, commission=TX_COMMISSION)
    long_trip.apply_fill(at(0), 100.0, 1)   # 買進開倉 -> 不課
    assert long_trip.tax == 0.0
    long_trip.apply_fill(at(1), 110.0, -1)  # 賣出平倉 -> 課 22
    assert long_trip.tax == pytest.approx(22.0)

    short_trip = Account(INITIAL, multiplier=TX_MULTIPLIER, tax=sell_only, commission=TX_COMMISSION)
    short_trip.apply_fill(at(0), 100.0, -1)  # 賣出開倉 -> 課 20
    assert short_trip.tax == pytest.approx(20.0)
    short_trip.apply_fill(at(1), 110.0, 1)   # 買進平倉 -> 不課
    assert short_trip.tax == pytest.approx(20.0)


def test_tax_on_reversal_charges_both_legs():
    """反手：平掉舊倉 + 開新倉，兩筆都課稅，而且成交價相同。"""
    acc = Account(INITIAL, multiplier=TX_MULTIPLIER, tax=TAXED, commission=TX_COMMISSION)
    acc.apply_fill(at(0), 100.0, 1)     # 開多，稅 20
    acc.apply_fill(at(1), 110.0, -2)    # 平多 + 開空，各 22
    assert acc.position == -1
    assert acc.tax == pytest.approx(64.0)
    assert acc.commission == pytest.approx(120.0)


def test_zero_tax_rate_is_the_default():
    """不填稅率就是 0，行為跟加稅之前完全一樣 —— 既有呼叫端不受影響。"""
    acc = Account(INITIAL, multiplier=TX_MULTIPLIER, tax=NO_TAX, commission=TX_COMMISSION)
    acc.apply_fill(at(0), 100.0, 1)
    acc.apply_fill(at(1), 110.0, -1)
    assert acc.tax == 0.0
    assert acc.fee == acc.commission == 80.0


def test_rate_based_commission_scales_with_turnover():
    """
    股票的手續費是「成交金額的比率」而不是「每口固定額」。
    買 1000 股 @50：成交金額 50 × 1 × 1000 = 50,000 -> 手續費 50,000 × 0.001 = 50
    """
    acc = Account(INITIAL, multiplier=STOCK_MULTIPLIER, tax=STOCK_TAX, commission=STOCK_COMMISSION)
    acc.apply_fill(at(0), 50.0, 1000)
    assert acc.commission == pytest.approx(50.0)
    assert acc.tax == 0.0  # 台股買進不課證交稅

    # 隔天賣出 @60：成交金額 60,000 -> 手續費 60、證交稅 60,000 × 0.003 = 180
    acc.apply_fill(at(60 * 24), 60.0, -1000)
    assert acc.commission == pytest.approx(50.0 + 60.0)
    assert acc.tax == pytest.approx(180.0)


def test_daytrade_halves_the_sell_tax():
    """
    當沖（同一天開、同一天平）的賣出證交稅減半。
    非當沖：60,000 × 0.003 = 180；當沖：60,000 × 0.0015 = 90
    """
    same_day = Account(INITIAL, multiplier=STOCK_MULTIPLIER, tax=STOCK_TAX, commission=STOCK_COMMISSION)
    same_day.apply_fill(at(0), 50.0, 1000)
    same_day.apply_fill(at(30), 60.0, -1000)  # 同一天
    assert same_day.tax == pytest.approx(90.0)

    next_day = Account(INITIAL, multiplier=STOCK_MULTIPLIER, tax=STOCK_TAX, commission=STOCK_COMMISSION)
    next_day.apply_fill(at(0), 50.0, 1000)
    next_day.apply_fill(at(60 * 24), 60.0, -1000)  # 隔天
    assert next_day.tax == pytest.approx(180.0)


def test_daytrade_rate_defaults_to_the_normal_sell_rate():
    """沒有當沖優惠時 `sell_daytrade` 等於 `sell`（讀檔時補上）—— 當沖與否都課一樣的稅（台指期就是這樣）。"""
    no_discount = STOCK_TAX._replace(sell_daytrade=STOCK_TAX.sell)
    acc = Account(INITIAL, multiplier=STOCK_MULTIPLIER, tax=no_discount, commission=STOCK_COMMISSION)
    acc.apply_fill(at(0), 50.0, 1000)
    acc.apply_fill(at(30), 60.0, -1000)  # 同一天，但沒有優惠
    assert acc.tax == pytest.approx(180.0)


def test_commission_is_symmetric_between_open_and_close():
    """
    手續費買賣同價 —— 這是把 open_fee/close_fee 合併成單一 commission 的前提。
    （拆成兩個是 WonderTrader 的「平今倉」殘留，台灣沒有那回事。）
    """
    acc = Account(INITIAL, multiplier=TX_MULTIPLIER, tax=NO_TAX, commission=TX_COMMISSION)
    acc.apply_fill(at(0), 100.0, 1)
    opened = acc.commission
    acc.apply_fill(at(1), 110.0, -1)
    assert acc.commission - opened == pytest.approx(opened)


def test_trade_splits_commission_and_tax():
    """
    `Trade` 分開記手續費與稅，`fee` 是兩者之和。拆開是因為 WT 收不到稅 ——
    對帳時只有 commission 那一半比得起來（見 Design 決策 #16）。
    """
    acc = Account(INITIAL, multiplier=TX_MULTIPLIER, tax=TAXED, commission=TX_COMMISSION)
    acc.apply_fill(at(0), 100.0, 1)   # 手續費 40、稅 20
    acc.apply_fill(at(1), 110.0, -1)  # 手續費 40、稅 22

    (t,) = acc.trades
    assert t.commission == pytest.approx(80.0)
    assert t.tax == pytest.approx(42.0)
    assert t.fee == pytest.approx(122.0)


def test_partial_close_prorates_both_commission_and_tax():
    """
    部分平倉時，開倉的**手續費與稅各自**按比例攤分 —— 不能只攤其中一個。
    一批 2 口 @100：手續費 80、稅 40（100×200×2×0.001）。平 1 口就各帶走一半。
    """
    acc = Account(INITIAL, multiplier=TX_MULTIPLIER, tax=TAXED, commission=TX_COMMISSION)
    acc.apply_fill(at(0), 100.0, 2)
    acc.apply_fill(at(1), 110.0, -1)

    (t,) = acc.trades
    assert t.commission == pytest.approx(40.0 + 40.0)  # 攤到的 40 + 平倉 40
    assert t.tax == pytest.approx(20.0 + 22.0)  # 攤到的 20 + 平倉 22

    # 剩下那口身上還掛著另一半
    (lot,) = acc._lots
    assert lot.commission == pytest.approx(40.0)
    assert lot.tax == pytest.approx(20.0)


def test_notional_price_defaults_to_the_fill_price():
    """不給 `notional_price` 就跟 `price` 相同 —— 沒有復權的場合不需要特例。"""
    a, b = Account(INITIAL, multiplier=TX_MULTIPLIER, tax=TAXED, commission=TX_COMMISSION), Account(INITIAL, multiplier=TX_MULTIPLIER, tax=TAXED, commission=TX_COMMISSION)
    a.apply_fill(at(0), 100.0, 1)
    b.apply_fill(at(0), 100.0, 1, notional_price=100.0)
    assert a.tax == b.tax == pytest.approx(20.0)


def test_tax_uses_notional_price_not_fill_price():
    """
    稅按**真實合約金額**課。成交價可能是復權過的（損益要跨換月連續），所以計費
    基礎另外給。這裡 notional 是成交價的一半，稅就該減半，而毛損益不受影響。
    """
    acc = Account(INITIAL, multiplier=TX_MULTIPLIER, tax=TAXED, commission=TX_COMMISSION)
    acc.apply_fill(at(0), 100.0, 1, notional_price=50.0)
    assert acc.tax == pytest.approx(10.0)  # 50 × 200 × 0.001，不是 100 那個
    assert acc._lots[0].entry_price == 100.0  # 記帳仍用成交價


def test_rate_based_commission_also_uses_notional_price():
    """
    按金額計的手續費（股票）跟稅是同一個基礎，所以同一個參數要一起管 ——
    只修稅的話股票那條路會留著一樣的 bug。
    """
    acc = Account(INITIAL, multiplier=STOCK_MULTIPLIER, tax=STOCK_TAX, commission=STOCK_COMMISSION)
    acc.apply_fill(at(0), 100.0, 1000, notional_price=50.0)
    expected = 1000 * 50.0 * STOCK_MULTIPLIER * STOCK_COMMISSION.amount
    assert acc.commission == pytest.approx(expected)


def test_exit_leg_tax_uses_the_exit_notional():
    """
    平倉那一腿也要用自己的計費基礎價 —— 開倉與平倉的復權係數可能不同（換月點就在
    區間裡），只修開倉腿等於只修一半。
    """
    acc = Account(INITIAL, multiplier=TX_MULTIPLIER, tax=TAXED, commission=TX_COMMISSION)
    acc.apply_fill(at(0), 100.0, 1, notional_price=50.0)  # 稅 50×200×0.001 = 10
    acc.apply_fill(at(1), 110.0, -1, notional_price=55.0)  # 稅 55×200×0.001 = 11

    (t,) = acc.trades
    assert t.tax == pytest.approx(21.0)


def test_notional_price_does_not_move_pnl():
    """計費基礎只影響費用，不影響損益 —— 那是分開兩個價的全部理由。"""
    acc = Account(INITIAL, multiplier=TX_MULTIPLIER, tax=TAXED, commission=TX_COMMISSION)
    acc.apply_fill(at(0), 100.0, 1, notional_price=50.0)
    acc.apply_fill(at(1), 110.0, -1, notional_price=55.0)
    (t,) = acc.trades
    assert t.gross_pnl == pytest.approx((110.0 - 100.0) * 1 * 200.0)


def test_zero_qty_is_rejected(acc):
    with pytest.raises(ValueError):
        acc.apply_fill(at(0), 100.0, 0)


# ---------------------------------------------------------------- 不變式

# 成交序列：帶號口數 + 價格。qty 不得為 0（apply_fill 會擋）。
fills = st.lists(
    st.tuples(
        st.integers(min_value=-5, max_value=5).filter(lambda q: q != 0),
        st.floats(min_value=50.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    ),
    min_size=1,
    max_size=30,
)


def replay(seq, tax: TaxRates = NO_TAX) -> Account:
    acc = Account(INITIAL, multiplier=TX_MULTIPLIER, tax=tax, commission=TX_COMMISSION)
    for i, (qty, price) in enumerate(seq):
        acc.apply_fill(at(i), price, qty)
    return acc


@given(seq=fills)
def test_position_equals_sum_of_fills(seq):
    """P1：帳上部位必須等於所有成交的帶號總和。反手的 leftover 算錯就會炸。"""
    assert replay(seq).position == sum(qty for qty, _ in seq)


@given(seq=fills)
def test_realized_equals_sum_of_trade_pnl(seq):
    """P2：累計已實現損益必須等於每筆交易毛損益的總和。"""
    acc = replay(seq)
    assert acc.realized == pytest.approx(sum(t.gross_pnl for t in acc.trades))


@pytest.mark.parametrize("tax", [NO_TAX, TAXED], ids=["no_tax", "with_tax"])
@given(seq=fills)
def test_fee_is_conserved(seq, tax):
    """
    P3：總費用 = 已平倉交易帶走的 + 還留在未平倉批次上的。攤分邏輯的守門員。

    ⚠️ 原本寫的是 `still_open = open_fee × |position|`（封閉形式），因為每口未平倉部位
    身上剛好掛著一份固定的開倉費。**加入稅之後那個形式不再成立** —— 稅隨成交價浮動，
    不同批次的 fee 不相等。所以改成直接加總未平倉批次的 fee。

    讀 `_lots` 是刻意的：這條驗的是記帳的內部守恆，那些批次外面看不到。
    """
    acc = replay(seq, tax)
    from_trades = sum(t.fee for t in acc.trades)
    still_open = sum(lot.fee for lot in acc._lots)
    assert acc.fee == pytest.approx(from_trades + still_open)


@given(seq=fills)
def test_commission_and_tax_split_adds_up(seq):
    """手續費與稅分開記，兩者相加必須等於 fee —— 權益等式用的是 fee。"""
    acc = replay(seq, TAXED)
    assert acc.fee == pytest.approx(acc.commission + acc.tax)
    assert acc.cash == pytest.approx(INITIAL + acc.realized - acc.commission - acc.tax)


@given(seq=fills)
def test_commission_and_tax_are_each_conserved(seq):
    """
    守恆式對**兩個欄位各自**成立，不只對總和成立。
    只驗總和的話，「攤分時把稅算進手續費」這種錯會溜過去。
    """
    acc = replay(seq, TAXED)
    assert acc.commission == pytest.approx(
        sum(t.commission for t in acc.trades) + sum(lot.commission for lot in acc._lots)
    )
    assert acc.tax == pytest.approx(
        sum(t.tax for t in acc.trades) + sum(lot.tax for lot in acc._lots)
    )


@given(seq=fills, price=st.floats(min_value=50.0, max_value=200.0, allow_nan=False, allow_infinity=False))
def test_closing_everything_realizes_exactly_the_unrealized(seq, price):
    """
    把手上部位全部用同一個價格平掉，實現的損益必須剛好等於平倉前的浮動損益。

    這條把 unrealized() 和 _reduce_lots() 綁在一起 —— 兩邊都用 _lot_pnl，但如果哪天
    有人只改了其中一邊（例如平倉時多扣了什麼），這條會立刻失敗。
    """
    acc = replay(seq)
    if acc.position == 0:
        return

    before_unrealized = acc.unrealized(price)
    before_realized = acc.realized
    acc.apply_fill(at(999), price, -acc.position)

    assert acc.position == 0
    # 容差用 MONEY_ABS：這裡的期望值可以是任意金額，包含剛好接近 0 的情況。
    assert acc.realized - before_realized == pytest.approx(
        before_unrealized, rel=MONEY_REL, abs=MONEY_ABS
    )


@given(seq=fills)
def test_deterministic(seq):
    """同一組成交序列跑兩次，狀態必須完全相同（Design 決策 #13 的最後一條）。"""
    a, b = replay(seq), replay(seq)
    assert (a.position, a.realized, a.fee) == (b.position, b.realized, b.fee)
    assert a.trades == b.trades


# ---------------------------------------------------------------- tag 的流向


def test_tag_travels_from_fill_to_lot_and_trade():
    """
    `tag` 的用途是「這一趟是因為哪條規則進、哪條規則出」。進出各記一個 ——
    WT 的 `trades.csv` 是逐次成交一行、各帶一個 tag，一趟來回對應兩行。
    """
    a = Account(0.0, multiplier=TX_MULTIPLIER, tax=NO_TAX, commission=TX_COMMISSION)
    t0 = datetime(2026, 7, 6, 10, 0)
    a.apply_fill(t0, 100.0, +1, tag="enterlong")
    assert [lot.tag for lot in a._lots] == ["enterlong"]

    a.apply_fill(t0 + timedelta(minutes=1), 110.0, -1, tag="exitlong")
    (trade,) = a.trades
    assert (trade.entry_tag, trade.exit_tag) == ("enterlong", "exitlong")


def test_tag_defaults_to_empty_so_untagged_strategies_are_unaffected():
    """不傳就是空字串 —— 加這個欄位不能改變既有策略的行為。"""
    a = Account(0.0, multiplier=TX_MULTIPLIER, tax=NO_TAX, commission=TX_COMMISSION)
    t0 = datetime(2026, 7, 6, 10, 0)
    a.apply_fill(t0, 100.0, +1)
    a.apply_fill(t0 + timedelta(minutes=1), 110.0, -1)
    (trade,) = a.trades
    assert (trade.entry_tag, trade.exit_tag) == ("", "")


def test_partial_close_keeps_the_tag_on_the_remaining_lot():
    """部分平倉時剩下的批次還是同一批，開倉標籤不該被攤掉。"""
    a = Account(0.0, multiplier=TX_MULTIPLIER, tax=NO_TAX, commission=TX_COMMISSION)
    t0 = datetime(2026, 7, 6, 10, 0)
    a.apply_fill(t0, 100.0, +3, tag="enterlong")
    a.apply_fill(t0 + timedelta(minutes=1), 110.0, -1, tag="partial")

    assert [lot.tag for lot in a._lots] == ["enterlong"]
    assert a.position == 2
    (trade,) = a.trades
    assert (trade.entry_tag, trade.exit_tag) == ("enterlong", "partial")


def test_reversal_tags_the_new_lot_with_the_order_that_reversed():
    """
    一張單同時平掉舊部位又開了新的（`dual_thrust_stop` 的 qty=2 就是這樣）。
    那張單只有一個 tag，所以新批次的開倉標籤就是它。
    """
    a = Account(0.0, multiplier=TX_MULTIPLIER, tax=NO_TAX, commission=TX_COMMISSION)
    t0 = datetime(2026, 7, 6, 10, 0)
    a.apply_fill(t0, 100.0, +1, tag="enterlong")
    a.apply_fill(t0 + timedelta(minutes=1), 110.0, -2, tag="reverse")

    assert a.position == -1
    assert [lot.tag for lot in a._lots] == ["reverse"]
    (trade,) = a.trades
    assert (trade.entry_tag, trade.exit_tag) == ("enterlong", "reverse")
