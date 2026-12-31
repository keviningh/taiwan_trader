"""
績效指標：讀一次執行的資料夾，算這次跑得好不好，存成 `metrics.json`。只讀檔案，以前跑過的也能補算。

- 每一趟的損益都扣掉手續費和稅。勝率、盈虧比不扣的話會太樂觀，台指期的稅很重。
- 報酬率一天一個，用每個交易日最後的權益；回撤看每分鐘的權益，盤中掉下去的也算。
- 沒有東西可以算的是 None，例如沒有交易就沒有勝率。
"""

import csv
import json
import math
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

METRICS_FILE = "metrics.json"

_DAYS_PER_YEAR = 242  # 台灣一年的交易日，2021 到 2026 的平均
_MINUTE = timedelta(minutes=1)


class TripStats(NamedTuple):
    """一組來回的統計。"""

    count: int
    win_rate: float | None
    payoff_ratio: float | None  # 平均賺多少 ÷ 平均賠多少
    average_pnl: float | None
    profit_factor: float | None  # 總共賺多少 ÷ 總共賠多少
    max_losing_streak: int  # 最多連賠幾趟
    average_holding: timedelta | None


class Metrics(NamedTuple):
    """一次執行的指標。金額是元；滑價、手續費、稅是付出去的，正的是成本。"""

    net_pnl: float  # 包括還沒平倉的部位
    return_rate: float  # 除以初始資金
    before_costs: float  # 不算滑價、手續費、稅的話會是多少
    slippage: float | None  # 已經在成交價裡，拆出來看的，見 `_slippage`
    commission: float  # 平掉的來回，稅也是
    tax: float
    max_drawdown: float  # 從最高點最多掉多少，負的
    max_drawdown_rate: float  # 除以那個最高點
    sharpe: float | None  # 年化，無風險利率當成 0，Sortino 也是
    sortino: float | None
    days: int
    days_in_market: int  # 有部位或有成交的交易日
    trips: TripStats


class _EquityRow(NamedTuple):
    dt: datetime
    trading_date: str
    position: int
    cash: float
    equity: float


def measure(folder: Path, multiplier: float) -> Metrics:
    """`folder` 是一次執行的資料夾；`multiplier` 是一點、一股多少元，算滑價用。"""
    settings = json.loads((folder / "settings.json").read_text(encoding="utf-8"))
    initial = settings["initial_capital"]
    curve = [
        _EquityRow(
            datetime.fromisoformat(row["dt"]),
            row["trading_date"],
            int(row["position"]),
            float(row["cash"]),
            float(row["equity"]),
        )
        for row in _rows(folder / "equity.csv")
    ]
    trips = list(_rows(folder / "round_trips.csv"))
    commission = sum(float(t["commission"]) for t in trips)
    tax = sum(float(t["tax"]) for t in trips)
    slippage = _slippage(folder, multiplier, curve, is_bar=settings["data"] != "tick")
    net_pnl = curve[-1].equity - initial
    max_drawdown, max_drawdown_rate = _max_drawdown(initial, curve)
    returns = _daily_returns(initial, curve)
    return Metrics(
        net_pnl=net_pnl,
        return_rate=net_pnl / initial,
        before_costs=net_pnl + (slippage or 0.0) + commission + tax,
        slippage=slippage,
        commission=commission,
        tax=tax,
        max_drawdown=max_drawdown,
        max_drawdown_rate=max_drawdown_rate,
        sharpe=_sharpe(returns),
        sortino=_sortino(returns),
        days=len(returns),
        days_in_market=_days_in_market(initial, curve),
        trips=summarize_trips(trips),
    )


def save(metrics: Metrics, folder: Path) -> None:
    """時間長度存成秒，跟 `settings.json` 一樣。"""
    data = metrics._asdict() | {"trips": metrics.trips._asdict()}
    text = json.dumps(data, indent=2, default=timedelta.total_seconds)
    (folder / METRICS_FILE).write_text(text + "\n", encoding="utf-8")


def report(m: Metrics) -> None:
    t = m.trips
    slippage = "n/a" if m.slippage is None else f"{-m.slippage:z,.0f}"
    print(
        f"net        {m.net_pnl:,.0f} ({m.return_rate:.1%})\n"
        f"             before costs {m.before_costs:,.0f}, slippage {slippage}, "
        f"commission {-m.commission:z,.0f}, tax {-m.tax:z,.0f}\n"
        f"drawdown   {m.max_drawdown:,.0f} ({m.max_drawdown_rate:.1%})\n"
        f"ratios     Sharpe {_text(m.sharpe, '.2f')}, Sortino {_text(m.sortino, '.2f')}\n"
        f"trips      {t.count:,}, win rate {_text(t.win_rate, '.1%')}, "
        f"payoff {_text(t.payoff_ratio, '.2f')}, average {_text(t.average_pnl, ',.0f')}, "
        f"profit factor {_text(t.profit_factor, '.2f')}\n"
        f"             longest losing streak {t.max_losing_streak}, "
        f"average holding {_holding(t.average_holding)}\n"
        f"in market  {m.days_in_market} of {m.days} days"
    )


# ---- 每一趟 ----


def summarize_trips(trips: list[dict[str, str]]) -> TripStats:
    """`trips` 是 `round_trips.csv` 的列，照平倉先後；只給一部分，就是那一部分的統計。"""
    pnls = [
        float(t["gross_pnl"]) - float(t["commission"]) - float(t["tax"]) for t in trips
    ]
    wins = [x for x in pnls if x > 0]
    losses = [-x for x in pnls if x <= 0]
    has_both = bool(wins) and sum(losses) > 0
    holdings = [
        datetime.fromisoformat(t["exit_dt"]) - datetime.fromisoformat(t["entry_dt"])
        for t in trips
    ]
    streak = longest = 0
    for pnl in pnls:
        streak = 0 if pnl > 0 else streak + 1
        longest = max(longest, streak)
    return TripStats(
        count=len(trips),
        win_rate=len(wins) / len(trips) if trips else None,
        payoff_ratio=_mean(wins) / _mean(losses) if has_both else None,
        average_pnl=_mean(pnls) if trips else None,
        profit_factor=sum(wins) / sum(losses) if sum(losses) > 0 else None,
        max_losing_streak=longest,
        average_holding=sum(holdings, timedelta()) / len(trips) if trips else None,
    )


# ---- 滑價 ----


def _slippage(
    folder: Path, multiplier: float, curve: list[_EquityRow], is_bar: bool
) -> float | None:
    """
    市價單的成交價，比送出時的最新成交價差多少。都不能算是 None。不算的：

    - 開盤那一刻送的（預約單）：最新價是上一節的，差的是跳空。
    - 讀 K 棒時，條件單觸發的：最新價是那根的最高或最低點。
    """
    opens = _opening_times(curve)
    total, is_counted = 0.0, False
    for path in sorted(folder.glob("*/orders.csv")):  # 單號每個合約從 1 開始，分開對
        sent: dict[str, tuple[int, float]] = {}  # 單號 -> 方向、送出時的最新價
        for row in _rows(path):
            if row["event"] == "new" and row["type"] == "market" and row["last_price"]:
                is_gap = datetime.fromisoformat(row["dt"]) in opens
                if not is_gap and not (is_bar and row["trigger_price"]):
                    side = 1 if row["side"] == "buy" else -1
                    sent[row["order_id"]] = side, float(row["last_price"])
            elif row["event"] == "filled" and row["order_id"] in sent:
                side, last_price = sent[row["order_id"]]
                worse = (float(row["price"]) - last_price) * side
                total += worse * int(row["qty"]) * multiplier
                is_counted = True
    return total if is_counted else None


def _opening_times(curve: list[_EquityRow]) -> set[datetime]:
    """每一節的開盤：開盤期間每分鐘記一次權益，隔超過一分鐘的那一列就是新的一節，開盤是它的前一分鐘。"""
    opens = {curve[0].dt - _MINUTE}
    for before, row in zip(curve, curve[1:]):
        if row.dt - before.dt > _MINUTE:
            opens.add(row.dt - _MINUTE)
    return opens


# ---- 權益 ----


def _max_drawdown(initial: float, curve: list[_EquityRow]) -> tuple[float, float]:
    """最大回撤：(金額, 佔最高點的比例)。金額最大的那一次。"""
    peak = initial
    worst, worst_peak = 0.0, initial
    for row in curve:
        peak = max(peak, row.equity)
        if row.equity - peak < worst:
            worst, worst_peak = row.equity - peak, peak
    return worst, worst / worst_peak


def _daily_returns(initial: float, curve: list[_EquityRow]) -> list[float]:
    """每個交易日的報酬率，跟前一個交易日最後的權益比；第一天跟初始資金比。"""
    closes = {row.trading_date: row.equity for row in curve}  # 同一天留最後一列
    returns, before = [], initial
    for equity in closes.values():
        returns.append(equity / before - 1 if before > 0 else 0.0)
        before = equity
    return returns


def _sharpe(returns: list[float]) -> float | None:
    """平均每天賺多少 ÷ 每天上下跳多少。"""
    if len(returns) < 2:
        return None
    mean = _mean(returns)
    spread = math.sqrt(sum((r - mean) ** 2 for r in returns) / (len(returns) - 1))
    return mean / spread * math.sqrt(_DAYS_PER_YEAR) if spread > 0 else None


def _sortino(returns: list[float]) -> float | None:
    """跟 Sharpe 一樣，但只有賠錢的日子算波動；分母還是全部的天數。"""
    downside = math.sqrt(_mean([min(r, 0.0) ** 2 for r in returns]))
    return (
        _mean(returns) / downside * math.sqrt(_DAYS_PER_YEAR) if downside > 0 else None
    )


def _days_in_market(initial: float, curve: list[_EquityRow]) -> int:
    """有部位，或現金動過（一分鐘內就平掉的，看不到部位）。"""
    days, cash = set(), initial
    for row in curve:
        if row.position or row.cash != cash:
            days.add(row.trading_date)
        cash = row.cash
    return len(days)


# ---- 共用 ----


def _mean(values: list[float]) -> float:
    return sum(values) / len(values)


def _rows(path: Path) -> Iterator[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as file:
        yield from csv.DictReader(file)


def _text(value: float | None, spec: str) -> str:
    return "n/a" if value is None else format(value, spec)


def _holding(value: timedelta | None) -> str:
    if value is None:
        return "n/a"
    minutes = value / _MINUTE
    if minutes < 60 * 24:
        return f"{minutes:,.0f} minutes"
    return f"{minutes / 60 / 24:,.1f} days"
