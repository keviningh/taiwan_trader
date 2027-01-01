"""
products.json 的讀法：商品沿用交易所的欄位、用名字引用的表、必填檢查、交易時段的分界與節的順序；
跳動級距（TickSizes）的對齊與走幾跳。
"""

import copy
import json
from datetime import time

import pytest
from common.products import (
    ExpiryRule,
    ProductSpec,
    ProductCatalog,
    Section,
    TaxRates,
    TickLevel,
    TickSizes,
)

DATA = {
    "tick_sizes": {
        "TW_STOCK": [{"price_from": 0, "tick": 0.01}, {"price_from": 10, "tick": 0.05}],
        "TW_FUTURES": [{"price_from": 0, "tick": 1}],
    },
    "sessions": {
        "TW_STOCK": {
            "sections": [
                {
                    "name": "day",
                    "open": "09:00",
                    "close": "13:30",
                    "opening_auction": ["08:30", "09:00"],
                    "closing_auction": ["13:25", "13:30"],
                }
            ],
        },
        "TW_FUTURES": {
            "sections": [
                {
                    "name": "night",
                    "open": "15:00",
                    "close": "05:00",
                    "opening_auction": ["14:50", "15:00"],
                },
                {"name": "day", "open": "08:45", "close": "13:45"},
            ],
        },
    },
    "expiry_rules": {
        "TW_INDEX_MONTHLY": {
            "weekday": "wednesday",
            "nth_in_month": 3,
            "last_trading_day_sections": {"day": {"close": "13:30"}},
        },
    },
    "tax_rates": {
        "TW_STOCK": {"buy": 0.0, "sell": 0.003, "sell_daytrade": 0.0015},
        "TW_FUTURES": {"buy": 0.00002, "sell": 0.00002},
    },
    "exchanges": {
        "TWSE": {
            "name": "臺灣證券交易所",
            "timezone": "Asia/Taipei",
            "currency": "TWD",
            "calendar": "TAIWAN",
            "products": {
                "STK": {
                    "name": "台股上市股票",
                    "security_type": "stock",
                    "multiplier": 1,
                    "tick_sizes": "TW_STOCK",
                    "session": "TW_STOCK",
                    "tax_rates": "TW_STOCK",
                }
            },
        },
        "TAIFEX": {
            "name": "臺灣期貨交易所",
            "timezone": "Asia/Taipei",
            "currency": "TWD",
            "calendar": "TAIWAN",
            "products": {
                "TX": {
                    "name": "臺股期貨",
                    "security_type": "future",
                    "multiplier": 200,
                    "tick_sizes": "TW_FUTURES",
                    "session": "TW_FUTURES",
                    "tax_rates": "TW_FUTURES",
                    "expiry_rule": "TW_INDEX_MONTHLY",
                    "initial_margin": 701000,
                }
            },
        },
    },
}


def with_product(exchg: str, product: str, **changes) -> ProductCatalog:
    """DATA 的副本，某個商品改幾個欄位（值是 None 就刪掉）。"""
    data = copy.deepcopy(DATA)
    spec = data["exchanges"][exchg]["products"][product]
    for k, v in changes.items():
        if v is None:
            del spec[k]
        else:
            spec[k] = v
    return ProductCatalog(data)


# ---------------------------------------------------------------- 商品


def test_product_inherits_the_exchange_fields():
    """商品沒寫的欄位沿用交易所（calendar、timezone、currency）；name 用商品自己的，不是交易所的。"""
    tx = ProductCatalog(DATA).get("TAIFEX", "TX")
    assert tx._replace(
        tick_sizes=None, session=None, tax_rates=None, expiry_rule=None
    ) == ProductSpec(
        exchange="TAIFEX",
        product="TX",
        name="臺股期貨",
        security_type="future",
        timezone="Asia/Taipei",
        currency="TWD",
        calendar_name="TAIWAN",
        multiplier=200,
        tick_sizes=None,  # 接上來的表在各自的測試裡
        session=None,
        tax_rates=None,
        expiry_rule=None,
        initial_margin=701000,
    )
    assert tx.key == "TAIFEX.TX"


def test_product_field_overrides_the_exchange():
    assert (
        with_product("TAIFEX", "TX", currency="USD").get("TAIFEX", "TX").currency
        == "USD"
    )


def test_tick_sizes_of_a_product():
    """每個商品的 tick_sizes 都引用一張表：分級跳動（股票）好幾級，固定跳動（期貨）只有一級。"""
    catalog = ProductCatalog(DATA)
    stk, tx = catalog.get("TWSE", "STK"), catalog.get("TAIFEX", "TX")
    assert stk.tick_sizes.levels == (TickLevel(0, 0.01), TickLevel(10, 0.05))
    assert tx.tick_sizes.levels == (TickLevel(0, 1),)


def test_numeric_tick_is_rejected():
    """tick_sizes 要寫表名：直接寫數字（以前期貨的寫法）讀檔就擋。"""
    with pytest.raises(ValueError, match="must be a table name"):
        with_product("TAIFEX", "TX", tick_sizes=1)


def test_unknown_product_says_which_file_and_key():
    with pytest.raises(KeyError, match=r"products\.json has no TAIFEX\.NOPE"):
        ProductCatalog(DATA).get("TAIFEX", "NOPE")
    with pytest.raises(KeyError, match=r"products\.json has no NOPE\.TX"):
        ProductCatalog(DATA).get("NOPE", "TX")


@pytest.mark.parametrize(
    "exchg, product, field",
    [
        ("TAIFEX", "TX", "multiplier"),  # 所有商品都要有的
        ("TAIFEX", "TX", "expiry_rule"),  # 期貨另外要有的
        ("TWSE", "STK", "tax_rates"),
    ],
)
def test_missing_required_field_is_rejected(exchg, product, field):
    with pytest.raises(ValueError, match=f"is missing {field}"):
        with_product(exchg, product, **{field: None}).get(exchg, product)


def test_unknown_security_type_is_rejected():
    with pytest.raises(ValueError, match="unknown security_type 'bond'"):
        with_product("TWSE", "STK", security_type="bond").get("TWSE", "STK")


@pytest.mark.parametrize(
    "field, table",
    [
        ("session", "sessions"),
        ("tax_rates", "tax_rates"),
        ("tick_sizes", "tick_sizes"),
        ("expiry_rule", "expiry_rules"),
    ],
)
def test_dangling_table_name_is_rejected(field, table):
    """商品引用的表不存在時，讀檔就擋，不等到查表那一刻。"""
    with pytest.raises(KeyError, match=f"{table} has no NOPE"):
        with_product("TAIFEX", "TX", **{field: "NOPE"}).get("TAIFEX", "TX")


def test_all_lists_products_in_file_order():
    assert [p.key for p in ProductCatalog(DATA).all()] == ["TWSE.STK", "TAIFEX.TX"]


def test_load_reads_products_json(tmp_path):
    (tmp_path / "products.json").write_text(json.dumps(DATA), encoding="utf-8")
    assert ProductCatalog.load(tmp_path).get("TAIFEX", "TX").multiplier == 200


# ---------------------------------------------------------------- 稅


def test_tax_without_daytrade_rate_uses_the_sell_rate():
    catalog = ProductCatalog(DATA)
    assert catalog.get("TWSE", "STK").tax_rates == TaxRates(
        buy=0.0, sell=0.003, sell_daytrade=0.0015
    )
    assert catalog.get("TAIFEX", "TX").tax_rates == TaxRates(
        buy=0.00002, sell=0.00002, sell_daytrade=0.00002
    )


# ---------------------------------------------------------------- 交易時段


def test_night_session_boundary_is_the_first_open():
    """第一段開在前一個交易日（期交所夜盤）：交易日在第一段開盤（15:00）換到下一天。"""
    catalog = ProductCatalog(DATA)
    s = catalog.get("TAIFEX", "TX").session
    assert s.day_boundary == time(15, 0)
    assert s.sections == (
        Section(
            "night",
            time(15, 0),
            time(5, 0),
            opening_auction=(time(14, 50), time(15, 0)),
        ),
        Section("day", time(8, 45), time(13, 45)),
    )


def test_same_day_session_changes_day_at_midnight():
    catalog = ProductCatalog(DATA)
    s = catalog.get("TWSE", "STK").session
    assert s.day_boundary == time(0)
    assert s.sections[0].closing_auction == (time(13, 25), time(13, 30))


def test_last_section_crossing_midnight_is_rejected():
    """sections 要照交易日裡的順序排：夜盤排在最後，就看不出交易日在哪裡收。"""
    data = copy.deepcopy(DATA)
    data["sessions"]["TW_FUTURES"]["sections"].reverse()
    with pytest.raises(ValueError, match="last section crosses midnight"):
        ProductCatalog(data)


def stock_session(sections):
    """把 DATA 的股票時段換成 `sections`，回傳解析好的時段（讀檔時的檢查也在這裡跑）。"""
    data = copy.deepcopy(DATA)
    data["sessions"]["TW_STOCK"]["sections"] = sections
    catalog = ProductCatalog(data)
    return catalog.get("TWSE", "STK").session


def sec(name, open_, close):
    return {"name": name, "open": open_, "close": close}


@pytest.mark.parametrize(
    "sections, boundary",
    [
        ([sec("day", "09:00", "13:30")], time(0)),  # 沒跨午夜：日曆日
        (
            [sec("night", "15:00", "05:00"), sec("day", "08:45", "13:45")],
            time(15, 0),
        ),  # 一節跨午夜
        # 中國期貨：夜盤 21:00-23:00 沒跨午夜，但隔天早上才開日盤 —— 跨在兩節中間
        (
            [
                sec("night", "21:00", "23:00"),
                sec("am", "09:00", "11:30"),
                sec("pm", "13:30", "15:00"),
            ],
            time(21, 0),
        ),
        (
            [sec("all_day", "17:00", "17:00")],
            time(17, 0),
        ),  # 外匯：一整天，前一天 17:00 開始
        (
            [sec("all_day", "00:00", "00:00")],
            time(0),
        ),  # 加密貨幣：一整天，當天 00:00 開始
    ],
    ids=[
        "same_day",
        "night_section",
        "between_sections",
        "full_day_17",
        "full_day_midnight",
    ],
)
def test_day_boundary_is_derived_from_the_section_order(sections, boundary):
    assert stock_session(sections).day_boundary == boundary


@pytest.mark.parametrize(
    "sections, match",
    [
        (
            [sec("a", "09:00", "12:00"), sec("b", "12:00", "15:00")],
            "touches the previous section",
        ),  # 收盤那一刻會屬於兩節
        (
            [sec("a", "09:00", "13:00"), sec("b", "12:00", "15:00")],
            "overlap or exceed one day",
        ),
        (
            [
                sec("a", "21:00", "02:00"),
                sec("b", "03:00", "04:00"),
                sec("c", "01:00", "02:30"),
            ],
            "overlap or exceed one day",
        ),
        (
            [sec("day", "09:00", "12:00"), sec("day", "13:00", "15:00")],
            "duplicate section names",
        ),
    ],
    ids=["adjacent", "overlap", "wraps_twice", "duplicate_name"],
)
def test_sections_must_follow_the_trading_day(sections, match):
    with pytest.raises(ValueError, match=match):
        stock_session(sections)


# ---------------------------------------------------------------- 到期規則


def test_expiry_is_parsed_from_its_table():
    catalog = ProductCatalog(DATA)
    assert catalog.get("TAIFEX", "TX").expiry_rule == ExpiryRule(
        name="TW_INDEX_MONTHLY",
        weekday=2,  # wednesday -> date.weekday()
        nth_in_month=3,
        last_trading_day_sections={"day": {"close": time(13, 30)}},
    )


def test_stock_has_no_expiry():
    assert ProductCatalog(DATA).get("TWSE", "STK").expiry_rule is None


def test_last_trading_day_section_must_be_in_the_session():
    """打錯節的名字會讓那一天的規則安靜地不生效 —— 讀檔就擋。"""
    data = copy.deepcopy(DATA)
    data["expiry_rules"]["TW_INDEX_MONTHLY"]["last_trading_day_sections"] = {
        "dayy": {"close": "13:30"}
    }
    with pytest.raises(ValueError, match="dayy of .* is not in session"):
        ProductCatalog(data)


def test_last_trading_day_changes_only_open_or_close():
    data = copy.deepcopy(DATA)
    data["expiry_rules"]["TW_INDEX_MONTHLY"]["last_trading_day_sections"] = {
        "day": {"closee": "13:30"}
    }
    with pytest.raises(ValueError, match="can only change open / close"):
        ProductCatalog(data)


def test_unknown_weekday_is_rejected():
    data = copy.deepcopy(DATA)
    data["expiry_rules"]["TW_INDEX_MONTHLY"]["weekday"] = "wed"
    with pytest.raises(ValueError, match="unknown weekday 'wed'"):
        ProductCatalog(data)


# ---------------------------------------------------------------- 跳動級距

# 台股的分級跳動（證交所的級距）
TW_STOCK = TickSizes(
    (
        TickLevel(0, 0.01),
        TickLevel(10, 0.05),
        TickLevel(50, 0.1),
        TickLevel(100, 0.5),
        TickLevel(500, 1),
        TickLevel(1000, 5),
    )
)


@pytest.mark.parametrize(
    "price, tick",
    [(9.99, 0.01), (10, 0.05), (999.99, 1), (1000, 5), (46000, 5)],  # 起點含在那一級
)
def test_tick_at_uses_the_level_of_the_price(price, tick):
    assert TW_STOCK.tick_at(price) == tick


@pytest.mark.parametrize(
    "price, up, expected",
    [
        (1102, False, 1100.0),  # 一跳 5 元：往下
        (1102, True, 1105.0),  # 往上
        (12.33, False, 12.3),  # 一跳 0.05
        (12.33, True, 12.35),
        (999.6, True, 1000.0),  # 往上剛好碰到下一級的起點
        (1003, False, 1000.0),  # 往下剛好回到這一級的起點
        (0.013, True, 0.02),
    ],
)
def test_snap_rounds_to_the_grid_of_its_level(price, up, expected):
    assert TW_STOCK.snap(price, up) == expected


@pytest.mark.parametrize("price", [12.3, 12.35, 49.95, 0.07, 1000.0, 1105.0])
def test_price_already_on_the_grid_is_unchanged(price):
    """12.30 / 0.05 用浮點算是 245.99999…，不能因此被推到下一格。"""
    assert TW_STOCK.snap(price, up=False) == price
    assert TW_STOCK.snap(price, up=True) == price


def test_snapped_price_has_no_float_noise():
    """結果取到跳動的小數位數：0.05 跳動的價格不會是 12.350000000000001。"""
    assert repr(TW_STOCK.snap(12.34, up=True)) == "12.35"


@pytest.mark.parametrize(
    "price, n, expected",
    [
        (999, 2, 1005.0),  # 跨過 1000：999 -> 1000 -> 1005，不是 1001
        (1000, -1, 999.0),  # 從某一級的起點往下：用下面那一級的跳動，不是 995
        (1005, -2, 999.0),  # 1005 -> 1000 -> 999
        (12.3, 3, 12.45),
        (9.99, 1, 10.0),  # 10 元那一級的起點
        (1102, 0, 1100.0),  # 走 0 跳：最近的網格點
        (1103, 1, 1110.0),  # 不在網格上時從最近的網格點（1105）走
    ],
)
def test_step_walks_along_the_grid(price, n, expected):
    assert TW_STOCK.step(price, n) == expected


def test_single_level_table_is_a_fixed_tick():
    t = TickSizes((TickLevel(0, 1),))
    assert (t.snap(46001.7, up=False), t.snap(46001.7, up=True)) == (46001.0, 46002.0)
    assert t.step(46001, -3) == 45998.0


def test_tick_table_must_start_at_zero():
    with pytest.raises(ValueError, match="must start from 0"):
        TickSizes((TickLevel(10, 0.05),))
