"""
`core.market.aggregator` 的測試 —— TODO [2.3] 階段二。

全部用合成資料：彙總是純函式（`Bar`/`Tick` 進、`Bar` 出），不需要檔案也不需要
`Instrument`，所以用真實資料只會讓測試綁上會變動的數值。

驗的是**不變式**，不是某次跑出來的根數：
  - 只對外給收完的 bar，進行中那根沒有存取管道（前視在結構上不可能）
  - 粗 bar 不可跨交易日（決策 #10）
  - 時間版的時間戳是**視窗起點**、量別版是**第一筆的時間**
"""

from datetime import date, datetime, time, timedelta

import pytest
from core.instrument import Session
from core.market.aggregator import TimeAggregator, VolumeAggregator
from model.market import Period, Tick

from tests.backtest.helpers import TW_FUTURES, make_bar, no_section

TD = date(2026, 7, 6)
NEXT_TD = date(2026, 7, 7)


def m1(minute: int, *, o=10.0, h=10.0, low=10.0, c=10.0, v=1.0, td=TD):
    """一根 m1，時間是 10:00 起算第 `minute` 分鐘。價格預設全等，只想驗分桶時用。"""
    return make_bar(
        datetime(2026, 7, 6, 10, 0) + timedelta(minutes=minute),
        open=o, high=h, low=low, close=c, volume=v, trading_date=td,
    )


def tick(minute: int, *, price=10.0, volume=1.0, td=TD):
    return Tick(
        dt=datetime(2026, 7, 6, 10, 0) + timedelta(minutes=minute),
        price=price,
        volume=volume,
        trading_date=td,
    )


def agg(base="m1", target="m5", count=10):
    # 這裡的底料不含收盤那一刻的資料，收盤合併另外測
    return TimeAggregator(
        Period.parse(base), Period.parse(target), count, section_at=no_section, day_end=TW_FUTURES.day_end
    )


# ---------------------------------------------------------------- 彙總方向


def test_rejects_aggregating_to_a_finer_period():
    """細的資料在合併時就沒了，往回走永遠不行 —— 要在建構時就擋，不是跑到一半才錯。"""
    with pytest.raises(ValueError, match="彙總不出"):
        agg("m5", "m1")


def test_tick_base_does_not_crash_on_push():
    """
    回歸測試：`can_aggregate_to(tick -> m5)` 說可以，但 `_window_is_full` 曾經去算
    `base.minutes`，而 tick 是 `None` —— 型別說行、實作做不到，`push` 一呼叫就
    `TypeError`。tick 沒有固定長度，只能走退路收根。
    """
    a = agg("tick", "m5")
    a.push(m1(0))
    a.push(m1(1))
    assert len(a.completed) == 0  # 填不滿，等退路
    a.push(m1(5))  # 屬於下一個視窗 -> 收掉前一根
    assert len(a.completed) == 1


def test_time_aggregator_takes_ticks_directly():
    """
    tick 進、bar 出：一筆成交就是退化的 bar（OHLC 都是成交價），所以彙總邏輯不必
    知道輸入是哪一種。base=tick 而策略要 m5 時，引擎得**線上**從 tick 組 bar ——
    `bar_builder` 是離線批次工具，幫不上忙。
    """
    a = agg("tick", "m5")
    for m, p in ((0, 10.0), (1, 13.0), (2, 9.0), (3, 11.0)):
        a.push(tick(m, price=p, volume=2.0))
    assert len(a.completed) == 0
    a.push(tick(5, price=12.0))  # 下一個視窗 -> 收掉前一根

    got = a.completed[0]
    assert (got.open, got.high, got.low, got.close, got.volume) == (10, 13, 9, 11, 8)
    assert got.dt == datetime(2026, 7, 6, 10, 0)  # 視窗起點
    assert got.trading_date == TD  # 從 Tick 自己帶的欄位來


def test_volume_aggregator_rejects_bars_loudly():
    """
    量別彙總餵比 tick 粗的底料會**靜默退化**（實測 m1 配門檻 200 口 -> 最大 19 倍），
    所以它刻意只讀 `.price` —— 餵 Bar 進來當場 AttributeError，而不是算出漂亮的錯數字。
    """
    a = VolumeAggregator(100, count=10)
    with pytest.raises(AttributeError, match="price"):
        a.push(m1(0, v=50))


# ---------------------------------------------------------------- 交付時機


def test_in_progress_bar_is_not_visible():
    """進行中那根是內部狀態。看得到它就等於把未完成的高低點交出去了。"""
    a = agg()
    for i in range(4):  # 10:00~10:03，視窗要五根才滿
        a.push(m1(i))
    assert len(a.completed) == 0


def test_closes_as_soon_as_the_window_fills():
    """
    視窗一填滿就交付，不早也不晚。**這不是前視** —— 交付的時刻正是視窗結束的時刻，
    裡面沒有任何那之後的東西（決策 #21）。
    """
    a = agg()
    for i in range(5):  # 10:00~10:04 -> [10:00, 10:05) 滿了
        a.push(m1(i))
    assert len(a.completed) == 1


def test_falls_back_to_the_next_bucket_when_the_window_never_fills():
    """有缺口時視窗填不滿，靠「來了屬於新桶的」收掉 —— 交付會晚，但不會漏。"""
    a = agg()
    a.push(m1(0))
    a.push(m1(2))  # 10:01 缺席，[10:00, 10:05) 永遠填不滿
    assert len(a.completed) == 0
    a.push(m1(5))
    assert len(a.completed) == 1
    assert a.completed[0].volume == 2  # 兩根都在裡面，缺的那根沒有被補零


# ---------------------------------------------------------------- 時間戳與內容


def test_timestamp_is_the_window_start_not_the_first_bar():
    """
    有缺口時兩者不同：視窗是 10:00-10:05 但第一根可能是 10:02。`ticks_in` 靠
    `bar.dt` 取區間，用第一根的時間會取錯區間。
    """
    a = agg()
    a.push(m1(2))
    a.push(m1(5))  # 收掉前一根
    assert a.completed[0].dt == datetime(2026, 7, 6, 10, 0)


def test_ohlcv_merges_correctly():
    a = agg()
    a.push(m1(0, o=10, h=12, low=9, c=11, v=3))
    a.push(m1(1, o=11, h=15, low=10, c=14, v=5))
    a.push(m1(5))  # 收掉前一根
    got = a.completed[0]
    assert (got.open, got.high, got.low, got.close, got.volume) == (10, 15, 9, 14, 8)


# ---------------------------------------------------------------- 交易日


def test_a_coarse_bar_never_spans_two_trading_dates():
    """
    決策 #10：夜盤的掛鐘時間落在前一個日曆日，只看時鐘會把它併進前一天。所以交易日
    一定在桶鍵裡 —— 同一個時鐘視窗、不同交易日，要是兩根。
    """
    a = agg()
    a.push(m1(0, td=TD))
    a.push(m1(1, td=NEXT_TD))  # 同一個 [10:00, 10:05) 視窗，但換交易日了
    a.push(m1(2, td=NEXT_TD))
    assert len(a.completed) == 1
    assert a.completed[0].trading_date == TD


def test_daily_always_waits_for_the_next_trading_date():
    """
    日線沒有「視窗終點」可以比對（不是 1440 分鐘），只能靠退路。時間戳跟
    market_updater 的 `aggregate` 一樣：第一根所在的那一分鐘。
    """
    a = TimeAggregator(
        Period.parse("m1"), Period.parse("d"), 10, section_at=TW_FUTURES.section_at, day_end=TW_FUTURES.day_end
    )
    for i in range(5):
        a.push(m1(i, td=TD))
    assert len(a.completed) == 0  # 填不滿的概念不存在，一律等退路
    a.push(m1(0, td=NEXT_TD))
    assert len(a.completed) == 1
    assert a.completed[0].dt == datetime(2026, 7, 6, 10, 0)


# ---------------------------------------------------------------- 量別


@pytest.mark.parametrize("bad", [0, -1, -0.5], ids=["zero", "negative", "fractional"])
def test_volume_threshold_must_be_positive(bad):
    with pytest.raises(ValueError, match="門檻要是正數"):
        VolumeAggregator(bad, count=10)


def test_volume_bar_is_never_short_of_the_threshold():
    """
    **不切單**：跨過門檻的那一筆整筆算進去，所以量只會 >= 門檻。切的話等於捏造沒發生
    過的成交，`count` 也不再是真實筆數。
    """
    a = VolumeAggregator(50, count=10)
    a.push(tick(0, volume=49))
    assert len(a.completed) == 0  # 還差 1 口
    a.push(tick(1, volume=5))  # 一次跨過去
    assert len(a.completed) == 1
    assert a.completed[0].volume == 54  # 不是 50，跨過門檻的那 5 口沒有被切開
    a.push(tick(2, volume=1))
    assert len(a.completed) == 1  # 也沒有留 4 口的零頭到下一根


def test_volume_bar_closes_on_landing_exactly_on_the_threshold():
    """邊界：**剛好**到量就收，不是「超過」才收。"""
    a = VolumeAggregator(50, count=10)
    a.push(tick(0, volume=49))
    a.push(tick(1, volume=1))
    assert len(a.completed) == 1
    assert a.completed[0].volume == 50


def test_volume_bar_closes_when_the_trading_date_changes():
    """
    決策 #10 在量別版的樣子：換交易日強制收，所以**每個交易日至多一根低於門檻的**。
    """
    a = VolumeAggregator(100, count=10)
    a.push(tick(0, volume=30))
    a.push(tick(1, volume=40, td=NEXT_TD))  # 換日 -> 把 30 那根收掉
    assert len(a.completed) == 1
    assert a.completed[0].volume == 30  # 低於門檻，但不能丟
    assert a.completed[0].trading_date == TD


def test_volume_bar_timestamp_is_the_first_tick():
    """量別沒有時鐘可以對齊，所以時間戳只能是第一筆的時間（時間版是視窗起點）。"""
    a = VolumeAggregator(10, count=10)
    a.push(tick(3, volume=4))
    a.push(tick(7, volume=9))
    assert a.completed[0].dt == datetime(2026, 7, 6, 10, 3)


def test_volume_bar_ohlc_comes_from_tick_prices():
    """一筆成交是退化的 bar（OHLC 都是成交價），併起來才有高低。"""
    a = VolumeAggregator(10, count=10)
    for p, v in ((10.0, 4), (13.0, 3), (9.0, 2), (11.0, 5)):
        a.push(tick(0, price=p, volume=v))
    got = a.completed[0]
    assert (got.open, got.high, got.low, got.close, got.volume) == (10, 13, 9, 11, 14)


def test_volume_aggregator_in_progress_bar_is_not_visible():
    a = VolumeAggregator(100, count=10)
    a.push(tick(0, volume=99))
    assert len(a.completed) == 0


# ---------------------------------------------------------------- 有界與唯讀


@pytest.mark.parametrize("bad", [0, -1], ids=["zero", "negative"])
def test_count_must_be_positive(bad):
    """「無界」不該是忘記傳參數的後果，所以 count 沒有預設值也不接受 0。"""
    with pytest.raises(ValueError, match="count 要是正數"):
        agg(count=bad)
    with pytest.raises(ValueError, match="count 要是正數"):
        VolumeAggregator(100, count=bad)


def test_completed_keeps_only_the_declared_count():
    """
    實測一根 `Bar` 約 296 bytes —— 無界的話 m1 跑 10 年是 787 MB。策略宣告幾根就留
    幾根，順帶讓它拿到的數量就是自己要的，不必再從尾端切。
    """
    a = agg("m1", "m1", count=3)  # 直通，這條驗的是視窗不是彙總
    for i in range(20):
        a.push(m1(i, c=float(i)))
    assert len(a.completed) == 3
    assert [b.close for b in a.completed] == [17, 18, 19]  # 最舊的被丟掉


def test_volume_completed_keeps_only_the_declared_count():
    a = VolumeAggregator(10, count=2)
    for i in range(8):
        a.push(tick(i, price=float(i), volume=10))
    assert len(a.completed) == 2
    assert [b.close for b in a.completed] == [6, 7]


def test_completed_is_the_internal_list_read_only_by_convention():
    """
    刻意回傳內部 list 而不包一層（量過：`tuple` 每次要複製、自製 `Sequence` 讓
    `np.array` 慢 3 倍）。代價是唯讀只是**約定** —— 這條把那個約定釘住，順便標出
    違反時的症狀：修剪會刪錯那根，而且不會拋例外。
    """
    a = agg("m1", "m1", count=3)
    for i in range(4):
        a.push(m1(i, c=float(i)))
    assert a.completed is a._bars  # 同一個物件，不是複本
    assert [b.close for b in a.completed] == [1, 2, 3]

    a.completed.reverse()  # 策略手滑
    a.push(m1(4, c=4.0))
    # 修剪刪掉的是「現在排最前」的那根，而它其實是最新的 -> 順序壞掉且不報錯
    assert [b.close for b in a.completed] == [2, 1, 4]


def test_completed_supports_the_slicing_strategies_actually_do():
    """`dual_thrust` 用 `history[-days:-1]` —— 所以回傳值必須可切片（deque 不行）。"""
    a = agg("m1", "m1", count=5)
    for i in range(6):
        a.push(m1(i, c=float(i)))
    w = a.completed
    assert [b.close for b in w[-3:-1]] == [3, 4]
    assert w[-1].close == 5
    assert len(list(w)) == 5


def test_completed_is_live_not_a_snapshot():
    """回傳的是內部那個 list，所以拿到之後彙總器再收根，手上那份會跟著變。"""
    a = agg("m1", "m1", count=5)
    w = a.completed
    assert len(w) == 0
    a.push(m1(0))
    assert len(w) == 1  # 同一個 w，不用重新取
    a.push(m1(1))
    assert len(w) == 2


# ---------------------------------------------------------------- 收盤那一刻（決策 #20）

def tick_at(h, m, s=0, *, price=10.0):
    return Tick(dt=datetime(2026, 7, 6, h, m, s), price=price, volume=1.0, trading_date=TD)


def feed(a, ticks):
    for t in ticks:
        a.push(t)
    return a.completed


@pytest.mark.parametrize("target, label", [("m1", time(13, 44)), ("m5", time(13, 40))])
def test_closing_instant_joins_the_last_window(target, label):
    """13:45:00 的成交屬於日盤最後一分鐘，不自己開一根 —— 跟 CSV（bar_builder）一致。"""
    a = TimeAggregator(Period.parse("tick"), Period.parse(target), 10, section_at=TW_FUTURES.section_at, day_end=TW_FUTURES.day_end)
    done = feed(a, [tick_at(13, 44, 30, price=10), tick_at(13, 45, 0, price=12),
                    Tick(trading_date=NEXT_TD, dt=datetime(2026, 7, 6, 15, 0), price=11.0, volume=1.0)])
    (last,) = [b for b in done if b.trading_date == TD]
    assert last.dt.time() == label
    assert (last.close, last.volume) == (12, 2)


def test_outside_any_section_the_closing_instant_is_its_own_bar():
    """不在任何一節（沒有收盤）就是舊行為 —— 正是 tick 合成的 m1 跟 CSV 對不上的原因。"""
    a = TimeAggregator(Period.parse("tick"), Period.parse("m1"), 10, section_at=no_section, day_end=TW_FUTURES.day_end)
    done = feed(a, [tick_at(13, 44, 30), tick_at(13, 45, 0),
                    Tick(trading_date=NEXT_TD, dt=datetime(2026, 7, 6, 15, 0), price=11.0, volume=1.0)])
    assert [b.dt.time() for b in done if b.trading_date == TD] == [time(13, 44), time(13, 45)]


# ---------------------------------------------------------------- end_dt 與時鐘（決策 #36）


def at(h, m, *, td=TD):
    """一根 m1，時間直接給（要碰到收盤時用）。"""
    return make_bar(datetime(2026, 7, 6, h, m), open=10, high=10, low=10, close=10, trading_date=td)


def test_window_end_is_the_clock_not_the_last_bar():
    """缺了 10:04：最後一根是 10:03，但視窗到 10:05 才結束 —— 實盤也是 10:05 才收。"""
    a = agg("m1", "m5")
    for i in (0, 1, 2, 3, 5):
        a.push(m1(i))
    assert a.completed[0].end_dt == datetime(2026, 7, 6, 10, 5)


def test_window_straddling_the_close_ends_at_the_close_and_closes_on_the_spot():
    """m60 的 13:00 那根到 13:45 就完整了 —— 不能等 14:00，也不該等到 15:00 走退路。"""
    a = TimeAggregator(Period.parse("m1"), Period.parse("m60"), 10, section_at=TW_FUTURES.section_at, day_end=TW_FUTURES.day_end)
    for m in range(45):
        a.push(at(13, m))
    (bar,) = a.completed
    assert bar.end_dt == datetime(2026, 7, 6, 13, 45)


def test_closing_instant_bar_fills_the_window_it_joins():
    """m1 base 的 13:45 那根併進 13:44 —— 它的終點跟著變成 13:45，視窗才算填滿。"""
    a = TimeAggregator(Period.parse("m1"), Period.parse("m5"), 10, section_at=TW_FUTURES.section_at, day_end=TW_FUTURES.day_end)
    for m in (40, 41, 42, 43, 45):
        a.push(at(13, m))
    (bar,) = a.completed
    assert (bar.dt, bar.end_dt) == (datetime(2026, 7, 6, 13, 40), datetime(2026, 7, 6, 13, 45))


def test_daily_bar_ends_at_the_last_close_of_its_trading_date():
    """日線收在交易日最後一節的收盤：夜盤 05:00 也是收盤，但不是最後一個。"""
    a = TimeAggregator(
        Period.parse("m1"), Period.parse("d"), 10,
        section_at=TW_FUTURES.section_at, day_end=TW_FUTURES.day_end,
    )
    a.push(at(10, 0))
    a.push(at(15, 0, td=NEXT_TD))
    assert a.completed[0].end_dt == datetime(2026, 7, 6, 13, 45)


def test_advance_closes_once_the_clock_reaches_the_deadline():
    """tick base 不必等下一筆：時間走到 10:01，10:00 那根就收。"""
    a = TimeAggregator(Period.parse("tick"), Period.parse("m1"), 10, section_at=TW_FUTURES.section_at, day_end=TW_FUTURES.day_end)
    assert a.deadline is None
    a.push(tick_at(10, 0, 10))
    assert a.deadline == datetime(2026, 7, 6, 10, 1)
    assert not a.advance(datetime(2026, 7, 6, 10, 0, 59))
    assert a.completed == []
    assert a.advance(datetime(2026, 7, 6, 10, 1))
    assert [b.end_dt for b in a.completed] == [datetime(2026, 7, 6, 10, 1)]
    assert a.deadline is None
    assert not a.advance(datetime(2026, 7, 6, 10, 5))  # 沒有進行中的，不會再收一次


def test_volume_bar_ends_at_its_last_tick_and_the_clock_cannot_close_it():
    """量別 bar 沒有時間終點：`end_dt` 是最後一筆，時鐘收不了它。"""
    a = VolumeAggregator(3, 10)
    for s in (0, 5, 9):
        a.push(tick_at(10, 0, s))
        assert a.deadline is None
    assert a.completed[0].end_dt == datetime(2026, 7, 6, 10, 0, 9)
    assert not a.advance(datetime(2026, 7, 7))


# ---------------------------------------------------------------- 照那一天實際的時段

# 日盤 13:30 就收的一天（結算日）
EARLY = Session(
    name="EARLY",
    day_boundary=time(15, 0),
    sections=(("night", time(15, 0), time(5, 0)), ("day", time(8, 45), time(13, 30))),
)


def test_window_is_cut_at_that_days_close():
    """m60 的 13:00 那根在結算日收在 13:30 —— 不等平常的 13:45。"""
    a = TimeAggregator(Period.parse("m1"), Period.parse("m60"), 10, section_at=EARLY.section_at, day_end=EARLY.day_end)
    for m in range(30):
        a.push(at(13, m))
    (done,) = a.completed
    assert done.end_dt == datetime(2026, 7, 6, 13, 30)


def test_daily_bar_ends_at_day_end():
    a = TimeAggregator(Period.parse("m1"), Period.parse("d"), 10, section_at=EARLY.section_at, day_end=EARLY.day_end)
    a.push(at(10, 0))
    a.push(at(15, 0, td=NEXT_TD))
    assert a.completed[0].end_dt == datetime(2026, 7, 6, 13, 30)


def test_full_day_boundary_is_not_merged():
    """7×24 的分界不是收盤：那一刻的 tick 開新的一根，屬於下一個交易日。"""
    fx = Session("FX", time(17, 0), (("all_day", time(17, 0), time(17, 0)),))
    a = TimeAggregator(Period.parse("tick"), Period.parse("m1"), 10, section_at=fx.section_at, day_end=fx.day_end)
    for dt, td in [(datetime(2026, 7, 6, 16, 59, 30), TD), (datetime(2026, 7, 6, 17, 0), NEXT_TD),
                   (datetime(2026, 7, 6, 17, 1), NEXT_TD)]:
        a.push(Tick(dt=dt, price=1.0, volume=1.0, trading_date=td))
    assert [(b.dt.time(), b.trading_date) for b in a.completed] == [(time(16, 59), TD), (time(17, 0), NEXT_TD)]
