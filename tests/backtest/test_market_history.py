"""
`core.market.history.MarketHistory` 的測試 —— TODO [2.3] 階段一。

用真實的參考資料與行情資料：這個類別的職責就是把那些檔案的連結走完，換成假檔
等於在測一個不存在的東西。

但**不釘任何會隨資料更新而變的數值** —— 那是 2026-09-18 的教訓：一次換月讓整條復權
係數重新縮放，四條寫死數字的測試同時紅。所以這裡驗的是**關係**與**不變式**，需要具體
數值的地方就自己造資料。
"""

import csv
from datetime import date, datetime, time, timedelta

import pytest
from core.instrument import Instrument
from core.market.history import MarketHistory
from core.market.ticks import TickArchive
from model.market import Period

from tests.backtest.helpers import needs_market_data


@pytest.fixture(scope="module")
def tx() -> Instrument:
    return Instrument("TAIFEX", "TX", contract="HOT")


@pytest.fixture(scope="module")
def hist(tx) -> MarketHistory:
    return MarketHistory(tx, period="m1")


# ---------------------------------------------------------------- Period


@pytest.mark.parametrize(
    "text,kind,minutes",
    [
        ("tick", "tick", None),
        ("m1", "minute", 1),
        ("m5", "minute", 5),
        ("m15", "minute", 15),
        ("d", "day", None),
    ],
    ids=["tick", "m1", "m5", "m15", "daily"],
)
def test_period_parses_all_three_kinds(text, kind, minutes):
    """
    `kind` 是獨立欄位而不是從 `minutes` 推導 —— **tick 與 day 的 minutes 都是 None**，
    一個可空整數編不出三種類別。而「有沒有固定長度」看 `minutes is None` 就夠。
    """
    p = Period.parse(text)
    assert (p.label, p.kind, p.minutes) == (text, kind, minutes)


@pytest.mark.parametrize(
    "bad", ["1m", "m0", "m-5", "w", "min1", "", "D", "ticks", "t"],
    ids=["reversed", "zero", "negative", "weekly", "verbose", "empty",
         "uppercase", "plural_tick", "abbrev_tick"],
)
def test_period_rejects_nonsense(bad):
    with pytest.raises(ValueError, match="看不懂的週期"):
        Period.parse(bad)


@pytest.mark.parametrize(
    "base,target,ok",
    [
        ("tick", "m1", True),  # tick 最細，往上都到得了
        ("tick", "d", True),
        ("tick", "tick", True),  # 不彙總
        ("m1", "tick", False),  # **沒有東西彙總得出 tick**，成交明細不能從 bar 還原
        ("d", "tick", False),
        ("m1", "m5", True),    # 5 是 1 的整數倍
        ("m5", "m15", True),   # 15 是 5 的整數倍
        ("m5", "m5", True),    # 不彙總
        ("m5", "m7", False),   # 切不出完整的塊
        ("m5", "m1", False),   # 往細走，細的資料已經沒了
        ("m1", "d", True),     # 任何分鐘級都能按交易日合併
        ("d", "d", True),
        ("d", "m1", False),    # 日線回不去分鐘級
    ],
    ids=["tick_m1", "tick_day", "tick_tick", "minutes_to_tick", "day_to_tick",
         "m1_m5", "m5_m15", "same", "not_multiple", "finer",
         "minutes_to_day", "day_to_day", "day_to_minutes"],
)
def test_aggregation_only_goes_coarser(base, target, ok):
    """
    **彙總只能往粗走**，而且分鐘級之間要是整數倍。日線是日曆層級，任何分鐘級都到得了，
    但它回不去 —— 細的資料在合併時就沒了。
    """
    assert Period.parse(base).can_aggregate_to(Period.parse(target)) is ok


# ---------------------------------------------------------------- 建構


def test_missing_series_fails_at_construction(tx):
    """週期打錯就是找不到檔 —— 錯誤要指出**預期的路徑**，讓人看得出是哪裡拼錯。"""
    with pytest.raises(FileNotFoundError, match=r"TAIFEX\.TX\.HOT_m5\.csv"):
        MarketHistory(tx, period="m5")


def test_wrong_columns_fail_at_construction(tx, tmp_path, monkeypatch):
    """
    表頭在建構時就驗（只讀一行），逐列解析維持 lazy —— 格式錯不該等到跑到一半才發現。
    """
    import core.market.bars as mod

    bad = tmp_path / "TAIFEX.TX.HOT_m1.csv"
    bad.write_text("date,time,open,high,low,close\n", encoding="utf-8")
    monkeypatch.setattr(mod, "CSV_DIR", tmp_path)
    with pytest.raises(NotImplementedError, match="只認得"):
        MarketHistory(tx, period="m1")


# ---------------------------------------------------------------- bar


@needs_market_data
def test_bars_are_chronological_and_carry_the_trading_date(hist):
    """時間遞增、交易日不倒退 —— 後者是 `ticks_in` 與日線彙總的前提。"""
    bars = hist._bars.bars
    assert bars == sorted(bars, key=lambda b: b.dt)
    tds = [b.trading_date for b in bars]
    assert tds == sorted(tds)


@needs_market_data
def test_night_session_bar_belongs_to_the_next_trading_date(hist):
    """
    夜盤 15:00 的 bar 掛鐘還在前一天，交易日卻是隔天 —— 這是整個專案最容易錯的一條
    （決策 #10），所以在資料上再驗一次而不只在 `trading_date()` 的單元測試裡。
    """
    night = next(b for b in hist._bars.bars if b.dt.hour == 15 and b.dt.minute == 0)
    assert night.trading_date > night.dt.date()


@needs_market_data
def test_minute_bars_end_one_length_later(hist):
    """
    `end_dt` 由讀檔的地方填（決策 #36）。該節最後一根也一樣：13:44 那根含 13:45:00 的成交，
    收在 13:45。
    """
    bars = hist._bars.bars
    assert all(b.end_dt == b.dt + timedelta(minutes=1) for b in bars)
    assert any(b.end_dt.time() == time(13, 45) for b in bars)


@needs_market_data
def test_daily_bars_end_at_the_last_close_of_their_trading_date():
    """日線從開盤（09:00）到當天最後一節的收盤（13:30）。"""
    stk = MarketHistory(Instrument("TWSE", "STK", contract="2330"), period="d")
    bars = stk._bars.bars
    assert all(b.end_dt == datetime.combine(b.trading_date, time(13, 30)) for b in bars)
    assert all(b.dt < b.end_dt for b in bars)



def test_futures_daily_ends_at_the_day_close_not_the_night_close(tx, tmp_path, monkeypatch):
    """
    台指期有兩個收盤時刻（05:00、13:45），日線收在交易日**最後**那一節，檔案標的就是它。起點是前一個
    交易日 15:00 的夜盤（決策 #20）—— 07-06 是星期一，所以從 07-03 開始。
    """
    import core.market.bars as mod

    csv = tmp_path / "TAIFEX.TX.HOT_d.csv"
    csv.write_text(
        mod.BAR_COLUMNS + "\n"
        "20260706,13:45:00,100,101,99,100,10,0,0,20260706\n"
        "20260707,13:45:00,100,101,99,100,10,0,0,20260707\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(mod, "CSV_DIR", tmp_path)
    bars = MarketHistory(tx, period="d")._bars.bars
    assert [(b.trading_date, b.dt, b.end_dt) for b in bars] == [
        (date(2026, 7, 6), datetime(2026, 7, 3, 15, 0), datetime(2026, 7, 6, 13, 45)),
        (date(2026, 7, 7), datetime(2026, 7, 6, 15, 0), datetime(2026, 7, 7, 13, 45)),
    ]


@needs_market_data
def test_period_mismatch_is_rejected(hist):
    """
    檔名說 m1，資料本身也要說得通。有了這道檢查，彙總方向就能純比標籤的算術，
    不必每次從資料重推。
    """
    archive_m5 = MarketHistory(hist.instrument, period="m1")._bars
    archive_m5.period = Period.parse("m5")
    with pytest.raises(ValueError, match="眾數"):
        archive_m5._check_period_matches(hist._bars.bars)


@needs_market_data
def test_calendar_that_ends_too_early_is_rejected(tx):
    """
    假日曆沒涵蓋到 bar 的範圍時，`trading_date` 會把休市日當成交易日往後推 ——
    不報錯只算錯。把日曆截短，驗**檢查真的會觸發**（而不是驗「現在的資料剛好涵蓋」）。
    """
    inst = Instrument("TAIFEX", "TX", contract="HOT")
    inst.calendar.scheduled_through = date(2021, 1, 1)
    with pytest.raises(ValueError, match="is outside the calendar"):
        MarketHistory(inst, period="m1")._bars.bars


@needs_market_data
def test_calendar_agrees_with_the_exchanges_trading_dates(tx):
    """
    每個合約 1 分 K 的 `trading_date` 欄來自 tick 檔名，也就是交易所分的交易日；日曆算的要一模一樣。
    對不上多半是 calendar.json 少了臨時休市（颱風）或多標了休市日 —— 更新日曆或資料後跑這條。
    """
    import core.market.bars as mod

    files = sorted(mod.CSV_DIR.glob("TAIFEX.TX.[0-9]*_m1.csv"))
    assert files, "沒有每個合約的 1 分 K"
    mismatched = set()
    for path in files:
        with path.open(encoding="utf-8") as f:
            for row in csv.DictReader(f):
                dt = datetime.strptime(f"{row['date']} {row['time']}", "%Y%m%d %H:%M:%S")
                exchange = datetime.strptime(row["trading_date"], "%Y%m%d").date()
                if tx.trading_date(dt) != exchange:
                    mismatched.add(exchange)
    assert not mismatched, f"日曆與交易所分的交易日不同：{sorted(mismatched)[:5]}"


@pytest.mark.parametrize(
    "closed_days,match",
    [
        (lambda h: h - {date(2026, 7, 10)}, "算成 2026-07-10"),  # 少了颱風停市：07-09 夜盤被算進 07-10
        (lambda h: h | {date(2026, 7, 13)}, "算成 2026-07-14"),  # 多標休市日：整天被推到 07-14
    ],
    ids=["missing_closure", "extra_closure"],
)
@needs_market_data
def test_tick_file_contradicting_the_calendar_is_rejected(closed_days, match):
    """讀 tick 時頭尾各驗一筆：verify 不讀 tick，靠的是上面那條；這條擋 tick base 回測。"""
    inst = Instrument("TAIFEX", "TX", contract="HOT")
    inst.calendar.closed_days = frozenset(closed_days(inst.calendar.closed_days))
    with pytest.raises(ValueError, match=match):
        TickArchive(inst).day(date(2026, 7, 13))


@needs_market_data
def test_bars_are_lazy_and_cached(tx):
    """bar 有數萬列，建構時不該付那個成本 —— 第一次存取才載入，之後重用同一份。"""
    h = MarketHistory(tx, period="m1")
    assert "bars" not in h._bars.__dict__  # 快取在 BarArchive 上
    first = h._bars.bars
    assert h._bars.bars is first


@needs_market_data
def test_stream_since_starts_at_that_trading_day(hist, tx):
    """`since` 是暖身起點：從那個交易日的第一根開始，跟從頭讀時那天的第一根一樣；tick 更早的日子不讀。"""
    bars = list(hist.stream())
    day = bars[len(bars) // 2].trading_date
    first = next(b for b in bars if b.trading_date == day)
    assert next(hist.stream(since=day)) == first

    ticks = MarketHistory(tx, period="tick")
    days = ticks._ticks.trading_dates()
    assert next(ticks.stream(since=days[1])).trading_date == days[1]


# ---------------------------------------------------------------- tick


def _bar_at(hist, text: str):
    return next(b for b in hist._bars.bars if b.dt.strftime("%Y-%m-%d %H:%M") == text)


@needs_market_data
def test_ticks_in_matches_the_bar_it_came_from(hist, tx):
    """
    bar 是從 tick 建出來的，所以切出來的區間 high/low 必須等於 bar 自己的。
    **tick 是 RAW、bar 是 HOT**，所以要先把 bar 除回 RAW 才比得起來。

    這條同時在驗區間的口徑是 `[start, end)` —— 閉區間會多收下一根的第一筆。
    """
    b = _bar_at(hist, "2026-07-09 10:00")
    seg = hist.ticks_in(b)
    f = tx.factor_for(b.trading_date)
    assert max(t.price for t in seg) == pytest.approx(b.high / f, abs=0.6)
    assert min(t.price for t in seg) == pytest.approx(b.low / f, abs=0.6)


@needs_market_data
def test_ticks_in_is_half_open(hist):
    """下一根 bar 正好從 end 開始，閉區間會讓同一筆 tick 同時屬於兩根。"""
    b = _bar_at(hist, "2026-07-09 10:00")
    seg = hist.ticks_in(b)
    end = b.dt + timedelta(minutes=1)
    assert all(b.dt <= t.dt < end for t in seg)
    assert max(t.dt for t in seg) < end


@needs_market_data
def test_ticks_in_includes_the_closing_instant_in_the_last_bar(hist):
    """
    區間是 `[dt, end_dt)`，但該節最後一根右端是閉的 —— 13:45:00 的成交在那根的 OHLC 裡，
    `ticks_in` 也要取得到。找一天收盤那一刻剛好有成交的來驗。
    """
    for b in hist._bars.bars:
        if b.dt.time() != time(13, 44):
            continue
        day = hist._ticks.day(b.trading_date) or []
        if any(t.dt == b.end_dt for t in day):
            assert hist.ticks_in(b)[-1].dt == b.end_dt
            return
    pytest.skip("封存裡沒有收盤那一刻剛好有成交的日子")


@needs_market_data
def test_ticks_in_returns_none_when_the_day_has_no_archive(hist):
    """
    `None` 與空 list 是兩件事：前者是「這個交易日沒有封存」，後者代表 bar 與封存
    不同源（bar 本來就是從 tick 建的）。缺口是常態 —— 實測有交易日沒有 tick 檔。
    """
    gaps = [b for b in hist._bars.bars if hist._ticks.path(b.trading_date) is None]
    if not gaps:
        pytest.skip("目前的封存沒有缺口")
    assert hist.ticks_in(gaps[0]) is None


@needs_market_data
def test_instrument_without_archive_gets_none(tx):
    """個股沒有 tick 封存 —— 引擎靠這個 `None` 決定退回保守假設。"""
    stk = MarketHistory(Instrument("TWSE", "STK", contract="2330"), period="d")
    assert stk.ticks_in(stk._bars.bars[-1]) is None


@needs_market_data
def test_tick_cache_survives_and_rebuilds(hist):
    """
    只快取最近用過的那一天：引擎按時間順序跑，命中率接近 100%；全部留著要約 0.9GB。
    換日要重建，換回去也要重建 —— 不能回傳上一天的資料。
    """
    a, b = _bar_at(hist, "2026-07-09 10:00"), _bar_at(hist, "2026-08-20 10:00")
    first = hist.ticks_in(a)
    assert hist.ticks_in(a) is not None
    other = hist.ticks_in(b)
    assert all(t.dt.date() != a.trading_date for t in other)
    again = hist.ticks_in(a)
    assert [t.dt for t in again] == [t.dt for t in first]


@needs_market_data
def test_daily_series_covers_the_whole_trading_date(tx):
    """日線沒有固定長度，`ticks_in` 涵蓋整個交易日而不是某段分鐘。"""
    stk = MarketHistory(Instrument("TWSE", "STK", contract="2330"), period="d")
    assert stk.period.minutes is None
    tds = [b.trading_date for b in stk._bars.bars]
    assert len(set(tds)) == len(tds)  # 一個交易日剛好一根


# ---------------------------------------------------------------- 串流（決策 #34）


@needs_market_data
def test_bar_stream_is_the_bar_archive_in_order(hist):
    bars = list(hist.stream())
    assert bars == hist._bars.bars


@needs_market_data
def test_tick_stream_is_converted_to_hot_and_ordered(tx):
    """
    tick 在 history 換成 HOT，算法跟 CSV 一樣（`round(RAW × 當天係數, 2)`）；
    照交易日的順序接起來，時間就是遞增的。只看前兩天，免得讀完整份封存。
    """
    h = MarketHistory(tx, period="tick")
    days = h._ticks.trading_dates()[:2]
    raw = [t for d in days for t in h._ticks.day(d)]
    hot = [t for t, _ in zip(h.stream(), raw)]

    assert all(a.dt <= b.dt for a, b in zip(hot, hot[1:]))
    for r, t in zip(raw[:: len(raw) // 20], hot[:: len(raw) // 20]):
        assert t.price == round(r.price * tx.factor_for(r.trading_date), 2)


def test_tick_period_requires_an_archive():
    with pytest.raises(FileNotFoundError, match="tick"):
        MarketHistory(Instrument("TWSE", "STK", "2330"), period="tick")


# ---------------------------------------------------------------- tick 檔依合約查找（決策 #33）


@needs_market_data
def test_tick_files_follow_the_contract_traded_that_day(tx):
    """
    HOT 查換月排程拿到當天的主力月份；特定月份只拿那個月份 —— 07-06 封存的是 202607，
    所以 202608 那天是 None，不會拿錯月份。
    """
    d = date(2026, 7, 6)
    assert MarketHistory(tx, period="m1")._ticks.path(d).name.startswith("TAIFEX.TX.202607_")
    assert TickArchive(Instrument("TAIFEX", "TX", "202608")).path(d) is None
