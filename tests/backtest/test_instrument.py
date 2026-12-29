"""
`core.instrument.Instrument` 的測試。

原本這裡有一組**綁定測試**，把商品規格 / `Bar` / `trading_date` / 四個 `load_*`
跟 `core/engine.py`、`core/account.py` 的副本綁在一起防分岔。整合之後那些副本已經刪掉
（engine 與 account 改成從這裡 import），所以綁定測試也跟著移除 —— 沒有第二份了。

不釘任何會隨資料更新而變的數值：一次換月會讓整條復權係數重新縮放（2026-09-18 踩過），
所以驗的是**關係**與**不變式**。
"""

from datetime import date, datetime, time, timedelta

import pytest
from core.instrument import Instrument, Section, Session


@pytest.fixture(scope="module")
def tx() -> Instrument:
    return Instrument("TAIFEX", "TX", contract="HOT")


# ---------------------------------------------------------------- 身分


def test_identity_comes_from_the_product_entry(tx):
    """
    products.json 的商品條目是所有資料的入口 —— session、tax、calendar 都是它指出來的。
    `code` 用 WT 的格式（`bt_futures.py` 的 `code="TAIFEX.TX.HOT"`），第三段是合約：
    期貨是 HOT（主力連續），股票是個股代碼。
    """
    assert tx.key == "TAIFEX.TX"
    assert tx.code == "TAIFEX.TX.HOT"
    assert tx.is_continuous
    assert tx.spec.name

    stk = Instrument("TWSE", "STK", contract="2330")
    assert stk.code == "TWSE.STK.2330"
    assert not stk.is_continuous


@pytest.mark.parametrize(
    "kwargs,exc",
    [
        (dict(exchg="TAIFEX", product="NOPE", contract="HOT"), KeyError),
        (dict(exchg="NOPE", product="TX", contract="HOT"), KeyError),
    ],
    ids=["bad_product", "bad_exchange"],
)
def test_construction_rejects_bad_identity(kwargs, exc):
    """
    原本四個 `load_*` 用位置參數塞進引擎，**沒有任何東西在檢查** —— 傳錯商品的係數
    程式照跑，安靜地給你錯的答案。這一組就是那道檢查。
    """
    with pytest.raises(exc):
        Instrument(**kwargs)


def test_missing_key_says_which_file_and_which_key():
    """
    錯誤訊息要說是哪個檔案缺哪個鍵：只丟 `node[k]` 的 KeyError 型別一樣，
    但訊息會從「products.json has no TAIFEX.NOPE」退化成「KeyError: 'NOPE'」。
    """
    with pytest.raises(KeyError, match=r"products\.json has no TAIFEX\.NOPE"):
        Instrument("TAIFEX", "NOPE", contract="HOT")


# ---------------------------------------------------------------- 時段與日曆


def test_session_gives_real_times_not_a_key(tx):
    """
    對外給的是**實際的開收盤時間**，不是 products.json 的時段表名 —— 呼叫端不該再查一次表。
    跨夜的那段 end < start（15:00 -> 隔天 05:00）。
    """
    assert tx.session.day_boundary == time(15, 0)
    assert tx.session.sections == (
        ("night", time(15, 0), time(5, 0)),
        ("day", time(8, 45), time(13, 45)),
    )


def test_day_boundary_is_per_product():
    """
    交易日在幾點換到下一天**因商品而異**：期貨日夜盤是夜盤開盤 15:00、股票是 00:00（交易日就是日曆日）。
    以前 `engine.trading_date` 把期貨的值寫死 —— 對股票是錯的。這條就是搬進來的理由。
    """
    assert Instrument("TAIFEX", "TX", contract="HOT").session.day_boundary == time(15, 0)
    stk = Instrument("TWSE", "STK", contract="2330")
    assert stk.session.day_boundary == time(0)
    # 分界 00:00 時交易日就是掛鐘日期（股票只在開盤日有 bar）
    assert stk.trading_date(datetime(2026, 8, 19, 13, 0)) == date(2026, 8, 19)


D = date(2026, 7, 6)  # 星期一


DAY = Section("day", datetime(2026, 7, 6, 8, 45), datetime(2026, 7, 6, 13, 45))
NIGHT = Section("night", datetime(2026, 7, 6, 15, 0), datetime(2026, 7, 7, 5, 0))


@pytest.mark.parametrize(
    "dt, expected",
    [
        (datetime(2026, 7, 6, 8, 45), DAY),  # 開盤含
        (datetime(2026, 7, 6, 13, 44, 59), DAY),
        (datetime(2026, 7, 6, 13, 45), DAY),  # 收盤那一刻也算（還有成交）；收不收單另外問 accepts
        (datetime(2026, 7, 6, 14, 0), None),
        (datetime(2026, 7, 6, 15, 0), NIGHT),  # 跨夜前半
        (datetime(2026, 7, 7, 1, 0), NIGHT),  # 跨夜後半：開盤是前一天的 15:00
        (datetime(2026, 7, 7, 5, 0), NIGHT),
        (datetime(2026, 7, 7, 5, 1), None),
    ],
)
def test_section_at(tx, dt, expected):
    assert tx.session.section_at(dt) == expected


def test_section_at_single_section():
    stk = Instrument("TWSE", "STK", contract="2330").session
    assert stk.section_at(datetime(2026, 7, 6, 9, 0)) == Section(
        "day", datetime(2026, 7, 6, 9, 0), datetime(2026, 7, 6, 13, 30)
    )
    assert stk.section_at(datetime(2026, 7, 6, 0, 0)) is None


def test_closing_instant_still_trades_but_takes_no_requests():
    """
    收盤那一刻兩條規則不一樣：收盤價就是那一刻撮出來的，所以掛著的單還能成交
    （決策 #20）；但交易所已經停止收單 —— 新單、撤單、改單都一樣。
    """
    close = DAY.close
    assert DAY.is_live(close) and not DAY.is_live(close + timedelta(seconds=1))
    assert not DAY.accepts(close) and DAY.accepts(close - timedelta(seconds=1))
    assert DAY.accepts(DAY.open) and not DAY.accepts(DAY.open - timedelta(seconds=1))


# ---------------------------------------------------------------- 復權係數


def test_factor_table_is_piecewise_and_ends_at_one(tx):
    """
    只驗結構不驗數值 —— 每次換月整條係數都會被重新縮放（2026-09-18 踩過）。
    最後一次換月之後恆為 1.0：最新合約不動，歷史被縮放去接它（決策 #11）。
    """
    factors = tx.rollovers.factors
    assert len(factors) >= 2
    dates = [d for d, _ in factors]
    assert dates == sorted(dates)

    last = dates[-1]
    assert tx.factor_for(last) == 1.0
    assert tx.factor_for(last + timedelta(days=365)) == 1.0
    assert tx.factor_for(last - timedelta(days=1)) != 1.0


def test_factor_lookup_boundary_is_exclusive(tx):
    """
    `switch_date` 是那一段的**結束**：`td < switch_date` 才回那一段。差一天就會用錯
    座標系 —— 實測用錯段會讓對齊後的偏差從 0.005 點暴增到 0.5 點。
    """
    factors = tx.rollovers.factors
    for i, (switch, factor) in enumerate(factors):
        # 換月日前一天屬於【這一段】
        assert tx.factor_for(switch - timedelta(days=1)) == factor
        # 換月日當天已經屬於【下一段】（最後一段之後恆為 1.0）
        nxt = factors[i + 1][1] if i + 1 < len(factors) else 1.0
        assert tx.factor_for(switch) == nxt


def test_non_continuous_contract_has_no_factor():
    """個股的價格本來就是真實價，套復權係數是錯的 —— 所以乾脆不提供。"""
    stk = Instrument("TWSE", "STK", contract="2330")
    assert stk.rollovers.factors == []
    with pytest.raises(ValueError, match="沒有復權"):
        stk.factor_for(date(2026, 8, 1))


# ---------------------------------------------------------------- 規格與載入


def test_spec_comes_from_products(tx):
    """乘數、跳動、稅都來自 products.json；手續費是帳戶的（`Commission`），不在這裡。"""
    assert tx.spec.multiplier > 0
    assert tx.ticks.levels[0].tick > 0
    assert tx.tax.buy >= 0


def test_small_files_are_read_at_construction(tx):
    """
    參考資料都是小檔，建構時就全部讀好、組好 —— 錯誤要出現在建立物件的地方。
    價格資料不在這裡（見 `MarketHistory`），所以建構仍然是毫秒級。
    """
    fresh = Instrument("TAIFEX", "TX", contract="HOT")
    for field in ("spec", "tax", "ticks", "session", "calendar", "rollovers"):
        assert field in fresh.__dict__


def test_contract_on_follows_the_hot_schedule(tx):
    """連續合約查換月排程（換月日當天已經是新月份）；第一次換月之前是它換出去的合約。"""
    assert tx.contract_on(date(2026, 8, 19)) == "202608"
    assert tx.contract_on(date(2026, 8, 20)) == "202609"
    assert tx.contract_on(date(2026, 7, 1)) == "202607"
    assert Instrument("TWSE", "STK", "2330").contract_on(date(2026, 8, 19)) == "2330"


def test_day_ends_at_the_last_section_close(tx):
    """交易日收在最後一節的收盤（夜盤 05:00 也是收盤，但不是最後一個）；結算日日盤 13:30 收。"""
    assert tx.day_end(date(2026, 8, 18)) == datetime(2026, 8, 18, 13, 45)
    assert tx.day_end(date(2026, 8, 19)) == datetime(2026, 8, 19, 13, 30)


# ---------------------------------------------------------------- 到期合約的最後交易日（結算日）

SETTLE = date(2026, 8, 19)  # TX202608 的到期日，HOT 這天還在用 202608


@pytest.mark.parametrize(
    "dt, close",
    [
        (datetime(2026, 8, 19, 13, 29), datetime(2026, 8, 19, 13, 30)),  # 日盤提早收
        (datetime(2026, 8, 19, 13, 30), datetime(2026, 8, 19, 13, 30)),  # 收盤那一刻還是日盤
        (datetime(2026, 8, 19, 3, 0), datetime(2026, 8, 19, 5, 0)),  # 前一晚的夜盤照常
        (datetime(2026, 8, 18, 13, 40), datetime(2026, 8, 18, 13, 45)),  # 前一天照常
    ],
)
def test_last_trading_day_closes_the_day_section_early(tx, dt, close):
    assert tx.section_at(dt).close == close


def test_after_the_early_close_there_is_no_section(tx):
    assert tx.section_at(datetime(2026, 8, 19, 13, 35)) is None
    assert not tx.section_at(datetime(2026, 8, 19, 13, 30)).accepts(datetime(2026, 8, 19, 13, 30))


def test_only_the_expiring_contract_closes_early():
    """同一天的下一個月照常交易到 13:45：早收盤是合約的事，不是商品的。"""
    sep = Instrument("TAIFEX", "TX", contract="202609")
    assert sep.section_at(datetime(2026, 8, 19, 13, 35)).close == datetime(2026, 8, 19, 13, 45)
    assert sep.day_end(date(2026, 9, 16)) == datetime(2026, 9, 16, 13, 30)  # 它自己的到期日


def test_day_starts_with_the_night_session_on_the_previous_trading_day(tx):
    """夜盤屬於隔天的交易日：開在前一個**交易日** 15:00，換回交易日要回到同一天。"""
    assert tx.day_start(date(2026, 8, 19)) == datetime(2026, 8, 18, 15, 0)
    assert tx.day_start(date(2026, 7, 13)) == datetime(2026, 7, 9, 15, 0)  # 週一，07-10 颱風停市
    for d in tx.calendar.trading_days(date(2026, 7, 1), date(2026, 9, 30)):
        assert tx.trading_date(tx.day_start(d)) == d


def test_stock_day_starts_on_the_same_day():
    stk = Instrument("TWSE", "STK", contract="2330")
    assert stk.day_start(date(2026, 8, 19)) == datetime(2026, 8, 19, 9, 0)


def test_day_start_rejects_a_closed_day(tx):
    with pytest.raises(ValueError, match="不是交易日"):
        tx.day_start(date(2026, 7, 10))


def test_day_end_rejects_a_closed_day(tx):
    """停市的日子沒有日線 —— 問了就是呼叫端寫錯。"""
    with pytest.raises(ValueError, match="不是交易日"):
        tx.day_end(date(2026, 7, 10))  # 颱風停市


# ---------------------------------------------------------------- 一整天的一節（7×24）

FX = Session("FX", time(17, 0), (("all_day", time(17, 0), time(17, 0)),))
CRYPTO = Session("CRYPTO", time(0), (("all_day", time(0), time(0)),))


def test_full_day_boundary_belongs_to_the_next_day():
    """分界那一刻是下一個交易日的開盤，不是收盤 —— 只屬於一節。"""
    before = FX.section_at(datetime(2026, 8, 24, 16, 59))
    at = FX.section_at(datetime(2026, 8, 24, 17, 0))
    assert (before.open, before.close) == (datetime(2026, 8, 23, 17, 0), datetime(2026, 8, 24, 17, 0))
    assert (at.open, at.close) == (datetime(2026, 8, 24, 17, 0), datetime(2026, 8, 25, 17, 0))


def test_full_day_starts_at_the_boundary():
    """分界不是 00:00 的一整天開在前一個交易日的分界；從 00:00 開始的就開在當天。"""
    assert FX.day_start(date(2026, 8, 24), date(2026, 8, 21)) == datetime(2026, 8, 21, 17, 0)
    assert CRYPTO.day_start(date(2026, 8, 24), date(2026, 8, 23)) == datetime(2026, 8, 24, 0, 0)


def test_full_day_ends_at_the_boundary():
    assert FX.day_end(date(2026, 8, 24)) == datetime(2026, 8, 24, 17, 0)
    assert CRYPTO.day_end(date(2026, 8, 24)) == datetime(2026, 8, 25, 0, 0)  # 從 00:00 開始，收在隔天 00:00
