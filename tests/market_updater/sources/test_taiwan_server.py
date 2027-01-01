"""各網站的回應整理成同一種格式：日期、單位、要哪幾列。"""

from datetime import date, time
from types import SimpleNamespace

import pytest
from sources.taiwan_server import TaiwanServer

JUL_6, JUL_7 = date(2026, 7, 6), date(2026, 7, 7)
JUL, NOV = date(2026, 7, 1), date(2026, 11, 1)


def server(twse=None, tpex=None, taifex=None) -> TaiwanServer:
    return TaiwanServer(twse, tpex, taifex)


# ---- 日曆 ----


def test_holiday_schedule_leaves_out_days_that_trade():
    """「最後交易」「開始交易」那天有開市；說明寫自己那天無交易的才是休市。"""
    rows = [
        ["2022-01-01", "中華民國開國紀念日 ", ""],
        ["2022-01-26", "農曆春節前最後交易日", "1月27日及1月28日市場無交易"],
        ["2022-01-27", "市場最後交易日", "1月27日市場無交易，僅辦理結算交割作業"],
        ["2022-02-07", "農曆春節後開始交易日", "2月7日開始交易"],
    ]
    twse = SimpleNamespace(fetch_holiday_schedule=lambda year: {"data": rows})
    assert server(twse=twse).fetch_holiday_schedule(2022) == {
        date(2022, 1, 1): "中華民國開國紀念日",
        date(2022, 1, 27): "市場無交易，僅辦理結算交割作業",
    }


@pytest.mark.parametrize(
    "response, days",
    [
        (
            {"stat": "OK", "data": [["115/07/07", "1"], ["115/07/06", "2"]]},
            [JUL_6, JUL_7],
        ),
        ({"stat": "很抱歉，沒有符合條件的資料!"}, []),
    ],
)
def test_trading_days(response, days):
    twse = SimpleNamespace(fetch_market_monthly=lambda month: response)
    assert server(twse=twse).fetch_trading_days(JUL) == days


# ---- 股票 ----


def test_stock_list():
    """上市的欄位名稱有中文、英文兩種。"""
    twse = [
        {"Code": "2330", "Name": "台積電"},
        {"證券代號": "0050", "證券名稱": "元大台灣50"},
        {"Code": "", "Name": "-"},
    ]
    tpex = [{"SecuritiesCompanyCode": "6488", "CompanyName": "環球晶"}]
    both = server(
        twse=SimpleNamespace(fetch_stock_day_all=lambda: twse),
        tpex=SimpleNamespace(fetch_stock_day_all=lambda: tpex),
    )
    assert both.fetch_stock_list() == {
        "TWSE": {"2330": "台積電", "0050": "元大台灣50"},
        "TPEX": {"6488": "環球晶"},
    }


def stock_sites() -> TaiwanServer:
    """兩邊都是 07-06、07-07 各一列；上櫃的單位是張和仟元。"""
    prices = ["1,000.00", "1,010.00", "990.00", "1,005.00", "+5", "9"]
    twse = [[f"115/07/0{d}", "2,000", "3,000", *prices] for d in (6, 7)]
    tpex = [[f"115/07/0{d}", "2", "3", *prices] for d in (6, 7)]
    return server(
        twse=SimpleNamespace(
            fetch_stock_day=lambda code, month: {"stat": "OK", "data": twse}
        ),
        tpex=SimpleNamespace(
            fetch_stock_day=lambda code, month: {"tables": [{"data": tpex}]}
        ),
    )


@pytest.mark.parametrize("inst_id", ["TWSE.2330", "TPEX.6488"])
def test_stock_bars_have_the_same_units(inst_id):
    bars = stock_sites().fetch_stock_bars(inst_id, JUL_6, JUL_7)
    assert [b["date"] for b in bars] == [JUL_6, JUL_7]
    assert bars[0] == {
        "date": JUL_6,
        "time": time(13, 30),
        "open": 1000.0,
        "high": 1010.0,
        "low": 990.0,
        "close": 1005.0,
        "volume": 2000.0,
        "turnover": 3000.0,
        "open_interest": 0.0,
        "trading_date": JUL_6,
    }


def test_stock_bars_outside_the_range_are_cut():
    bars = stock_sites().fetch_stock_bars("TWSE.2330", JUL_7, date(2026, 7, 31))
    assert [b["date"] for b in bars] == [JUL_7]


def test_stock_bars_are_asked_month_by_month():
    asked = []
    twse = SimpleNamespace(
        fetch_stock_day=lambda code, month: asked.append(month) or {"stat": "OK"}
    )
    server(twse=twse).fetch_stock_bars("TWSE.2330", date(2025, 12, 15), JUL)
    assert asked == [date(2025, 12, 1)] + [date(2026, m, 1) for m in range(1, 8)]


def test_one_failed_month_gives_nothing():
    """少了中間一個月的話，下次會以為已經有了。"""

    def fetch(code, month):
        if month == JUL:
            raise ConnectionError("no answer")
        return {"stat": "OK", "data": [["115/06/30", *["1"] * 8]]}

    site = server(twse=SimpleNamespace(fetch_stock_day=fetch))
    assert site.fetch_stock_bars("TWSE.2330", date(2026, 6, 1), JUL_7) == []


def test_unknown_exchange_raises():
    with pytest.raises(Exception, match="Unsupported exchange in NYSE.T"):
        server().fetch_stock_bars("NYSE.T", JUL_6, JUL_7)


# ---- 期貨 ----


def futures_row(month: str, clock: str, product: str) -> dict[str, str]:
    return {
        "成交日期": "20260706",
        "商品代號": product,
        "到期月份(週別)": month,
        "成交時間": clock,
        "成交價格": "20000",
        "成交數量(B+S)": "6",
    }


def test_futures_ticks_by_month():
    """只留這個商品的月契約；數量是買賣兩邊加總，要除 2。"""
    rows = [
        futures_row("202607", "134559", "TX"),
        futures_row("202611", "90005", "TX"),  # 前面的 0 會不見
        futures_row("202607W2", "150000", "TX"),
        futures_row("202607/202611", "150000", "TX"),
        futures_row("202607", "150000", "MTX"),
    ]
    taifex = SimpleNamespace(fetch_daily_ticks=lambda day: rows)
    tick = {"date": JUL_6, "price": 20_000.0, "volume": 3.0}
    assert server(taifex=taifex).fetch_futures_ticks(JUL_7, "TX") == {
        JUL: [{**tick, "time": time(13, 45, 59)}],
        NOV: [{**tick, "time": time(9, 0, 5)}],
    }


def test_futures_ticks_that_cannot_be_fetched_are_empty():
    def down(day):
        raise ConnectionError("no answer")

    for fetch in (down, lambda day: None):
        taifex = SimpleNamespace(fetch_daily_ticks=fetch)
        assert server(taifex=taifex).fetch_futures_ticks(JUL_7, "TX") == {}


def test_settlements_of_the_regular_session():
    def row(month: str, session: str, price: str) -> dict[str, str]:
        return {"到期月份(週別)": month, "交易時段": session, "結算價": price}

    rows = [
        row("202607  ", "一般", "-"),  # 到期日當天沒有
        row("202611  ", "一般", "20,010"),
        row("202611  ", "盤後", "1"),
        row("202607W2", "一般", "1"),
    ]
    taifex = SimpleNamespace(fetch_futures_daily_range=lambda product, start, end: rows)
    settlements = server(taifex=taifex).fetch_futures_settlements("TX", JUL_7)
    assert settlements == {JUL: 0.0, NOV: 20_010.0}


def test_final_settlements_of_monthly_contracts():
    def row(month: str, price: str) -> dict[str, str]:
        return {"最後結算日": "2026/07/15", "契約月份": month, "最後結算價": price}

    rows = [row("202607", "45,830"), row("202607W3", "1")]
    taifex = SimpleNamespace(fetch_final_settlements=lambda product, year: rows)
    assert server(taifex=taifex).fetch_final_settlements("TX", 2026) == {
        JUL: (date(2026, 7, 15), 45_830.0)
    }
