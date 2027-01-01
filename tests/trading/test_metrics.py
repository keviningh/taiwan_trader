"""績效指標跟手算的一樣；沒有東西可以算的是 None。"""

import csv
import json
import math
from datetime import timedelta
from pathlib import Path

import pytest
from analysis.metrics import measure, report, save, summarize_trips

from tests.samples import CATALOG

SPEC = CATALOG.get("TAIFEX", "TX")


def trip(
    net: float, exit_dt: str, entry_dt: str = "2026-07-07 09:00:00", qty: int = 1
) -> dict:
    """扣掉手續費 60、稅 40 之後賺 `net`。"""
    return {
        "qty": qty,
        "entry_dt": entry_dt,
        "exit_dt": exit_dt,
        "gross_pnl": net + 100,
        "commission": 60,
        "tax": 40,
        "exit_tag": "stop",
    }


def equity(dt: str, trading_date: str, value: float, position: int = 0) -> dict:
    return {
        "dt": dt,
        "trading_date": trading_date,
        "position": position,
        "cash": value,
        "equity": value,
    }


def order(event: str, order_id: str, **fields) -> dict:
    empty = dict.fromkeys(
        ("dt", "type", "side", "qty", "price", "last_price", "trigger_price"), ""
    )
    return {**empty, "event": event, "order_id": order_id, **fields}


def write(path: Path, rows: list[dict], fields: list[str]) -> None:
    path.parent.mkdir(exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fields)
        writer.writeheader()
        writer.writerows(rows)


def run_folder(
    folder: Path,
    curve: list[dict],
    trips: list[dict],
    orders: list[dict],
    data: str,
) -> Path:
    """一次執行的資料夾，初始資金 1,000。"""
    settings = {"initial_capital": 1000, "data": data}
    (folder / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    write(folder / "equity.csv", curve, list(equity("", "", 0)))
    write(folder / "round_trips.csv", trips, list(trip(0, "")))
    write(folder / "TAIFEX.TX.202608" / "orders.csv", orders, list(order("", "")))
    return folder


DAY_1, DAY_2, DAY_3 = "2026-07-07", "2026-07-08", "2026-07-09"
CURVE = [
    equity(f"{DAY_1} 08:46:00", DAY_1, 1000),
    equity(f"{DAY_1} 08:47:00", DAY_1, 1200, position=1),
    equity(f"{DAY_1} 08:48:00", DAY_1, 1100),
    equity(f"{DAY_2} 08:46:00", DAY_2, 990),
    equity(f"{DAY_3} 08:46:00", DAY_3, 990),
]


# ---- 每一趟 ----


def test_trip_statistics():
    """賺 300、賠 100、賠 50、賺 100；損益都扣了費用。"""
    times = [f"{DAY_1} 09:{m}:00" for m in (10, 20, 30, 40)]
    stats = summarize_trips(
        [trip(net, t) for net, t in zip((300, -100, -50, 100), times, strict=True)]
    )
    assert (stats.count, stats.total_pnl, stats.average_pnl) == (4, 250, 62.5)
    assert stats.win_rate == 0.5
    assert stats.payoff_ratio == pytest.approx(200 / 75)
    assert stats.profit_factor == pytest.approx(400 / 150)
    assert stats.max_losing_streak == 2
    assert stats.average_holding == timedelta(minutes=25)


def test_trip_that_breaks_even_is_not_a_win():
    stats = summarize_trips([trip(0, f"{DAY_1} 09:10:00")])
    assert (stats.win_rate, stats.max_losing_streak) == (0, 1)


def test_statistics_that_cannot_be_computed():
    none = summarize_trips([])
    assert (none.count, none.total_pnl, none.max_losing_streak) == (0, 0, 0)
    assert none.win_rate is none.average_pnl is none.average_holding is None
    only_wins = summarize_trips([trip(100, f"{DAY_1} 09:10:00")])
    assert only_wins.win_rate == 1
    assert only_wins.payoff_ratio is only_wins.profit_factor is None
    only_losses = summarize_trips([trip(-100, f"{DAY_1} 09:10:00")])
    assert only_losses.payoff_ratio is None
    assert only_losses.profit_factor == 0


# ---- 整次執行 ----


def test_equity_statistics(tmp_path):
    """每天收在 1100、990、990：報酬率是 +10%、−10%、0。"""
    trips = [trip(-10, f"{DAY_1} 08:47:30")]
    m = measure(run_folder(tmp_path, CURVE, trips, orders=[], data="m1"), SPEC)
    assert (m.net_pnl, m.return_rate) == (-10, -0.01)
    assert (m.commission, m.tax, m.before_costs) == (60, 40, 90)
    assert m.max_drawdown == 990 - 1200  # 從盤中的最高點算，不是收盤
    assert m.max_drawdown_rate == pytest.approx(-210 / 1200)
    assert m.sharpe == pytest.approx(0)
    assert m.sortino == pytest.approx(0)
    assert (m.start_date, m.end_date, m.days) == (DAY_1, DAY_3, 3)
    assert m.days_in_market == 2  # 第二天沒有部位，但現金動過


def test_sharpe_and_sortino(tmp_path):
    """報酬率 +20%、−10%、+20%：平均 10%。"""
    curve = [
        equity(f"{DAY_1} 08:46:00", DAY_1, 1200),
        equity(f"{DAY_2} 08:46:00", DAY_2, 1080),
        equity(f"{DAY_3} 08:46:00", DAY_3, 1296),
    ]
    m = measure(run_folder(tmp_path, curve, trips=[], orders=[], data="m1"), SPEC)
    spread = math.sqrt((0.1**2 + 0.2**2 + 0.1**2) / 2)  # 3 天，除以 n − 1
    downside = math.sqrt(0.1**2 / 3)  # 只算賠錢那天，還是除以 3 天
    assert m.sharpe == pytest.approx(0.1 / spread * math.sqrt(242))
    assert m.sortino == pytest.approx(0.1 / downside * math.sqrt(242))


def test_one_day_without_any_loss_has_no_ratios(tmp_path):
    folder = run_folder(tmp_path, CURVE[:1], trips=[], orders=[], data="m1")
    m = measure(folder, SPEC)
    assert m.sharpe is m.sortino is m.fill_difference is None
    assert (m.max_drawdown, m.max_drawdown_rate, m.days_in_market) == (0, 0, 0)


def test_groups(tmp_path):
    """進場看在哪一節；月份看交易日，07-31 晚上的夜盤算 8 月。"""
    night = "2026-07-31 15:30:00"
    curve = [
        equity("2026-07-31 13:45:00", "2026-07-31", 1000),
        equity("2026-07-31 15:31:00", "2026-08-03", 1000),
    ]
    trips = [
        trip(50, "2026-07-31 13:30:00", entry_dt="2026-07-31 08:45:00"),
        trip(-20, night, entry_dt="2026-07-31 15:00:00", qty=-1),
        trip(-30, night, entry_dt="2026-07-31 04:59:00"),
    ]
    b = measure(run_folder(tmp_path, curve, trips, [], data="m1"), SPEC).breakdown

    def pnl(groups: dict) -> dict[str, float]:
        return {name: stats.total_pnl for name, stats in groups.items()}

    assert pnl(b.side) == {"long": 20, "short": -20}
    assert pnl(b.section) == {"day": 50, "night": -50}
    assert pnl(b.exit_tag) == {"stop": 0}
    assert pnl(b.month) == {"2026-07": 50, "2026-08": -50}


# ---- 成交價差 ----


def sent(
    order_id: str, dt: str, side: str, trigger: str = "", day: str = DAY_1
) -> dict:
    """市價單，送出時的最新價是 20,000。"""
    return order(
        "new",
        order_id,
        dt=f"{day} {dt}",
        type="market",
        side=side,
        last_price=20_000,
        trigger_price=trigger,
    )


def filled(order_id: str, price: float, qty: int) -> dict:
    return order("filled", order_id, price=price, qty=qty)


def test_fill_difference_is_the_cost_of_market_orders(tmp_path):
    """買貴 2 點 1 口、賣便宜 1 點 3 口、分兩次成交：（2 + 3）× 200。"""
    orders = [
        sent("1", "08:46:30", "buy"),
        filled("1", 20_002, qty=1),
        sent("2", "08:46:40", "sell"),
        filled("2", 19_999, qty=2),
        filled("2", 19_999, qty=1),
    ]
    m = measure(run_folder(tmp_path, CURVE, [], orders, data="tick"), SPEC)
    assert m.fill_difference == 1000
    assert m.before_costs == m.net_pnl + 1000


@pytest.mark.parametrize(
    "new, data, counted",
    [
        (sent("1", "08:46:30", "sell", trigger="19950"), "tick", True),
        (sent("1", "08:46:30", "sell", trigger="19950"), "m1", False),
        (sent("1", "08:45:00", "sell"), "tick", False),  # 開盤那一刻送的
        (sent("1", "08:45:00", "sell", day=DAY_2), "tick", False),
        ({**sent("1", "08:46:30", "sell"), "type": "limit"}, "tick", False),
        ({**sent("1", "08:46:30", "sell"), "last_price": ""}, "tick", False),
    ],
)
def test_orders_whose_last_price_cannot_be_compared(tmp_path, new, data, counted):
    folder = run_folder(
        tmp_path, CURVE, [], [new, filled("1", 19_990, qty=1)], data=data
    )
    assert measure(folder, SPEC).fill_difference == (2000 if counted else None)


# ---- 存檔、印出來 ----


def test_save_writes_plain_json(tmp_path):
    """時間長度是秒，算不出來的是 null。"""
    trips = [trip(-10, f"{DAY_1} 09:10:00")]
    m = measure(run_folder(tmp_path, CURVE, trips, orders=[], data="m1"), SPEC)
    save(m, tmp_path)
    saved = json.loads((tmp_path / "metrics.json").read_text(encoding="utf-8"))
    assert saved["net_pnl"] == -10
    assert saved["fill_difference"] is None
    assert saved["trips"]["average_holding"] == 600
    assert saved["breakdown"]["side"]["long"]["count"] == 1


def test_report(tmp_path, capsys):
    trips = [trip(-10, f"{DAY_1} 09:10:00")]
    report(measure(run_folder(tmp_path, CURVE, trips, orders=[], data="m1"), SPEC))
    printed = capsys.readouterr().out
    assert "net        -10 (-1.0%)" in printed
    assert "fill difference n/a, commission -60, tax -40" in printed
    assert "trips      1, win rate 0.0%, payoff n/a" in printed
    assert "average holding 10 minutes" in printed
    assert "in market  2 of 3 days" in printed
    assert printed.splitlines()[-1].startswith("stop ")


def test_report_without_any_trip(tmp_path, capsys):
    report(measure(run_folder(tmp_path, CURVE, [], orders=[], data="m1"), SPEC))
    printed = capsys.readouterr().out
    assert "trips      0, win rate n/a" in printed
    assert printed.splitlines()[-1].startswith("in market")


def test_long_holding_is_printed_in_days(tmp_path, capsys):
    trips = [trip(-10, f"{DAY_2} 21:00:00")]  # 從前一天 09:00 起，1.5 天
    report(measure(run_folder(tmp_path, CURVE, trips, orders=[], data="m1"), SPEC))
    assert "average holding 1.5 days" in capsys.readouterr().out
