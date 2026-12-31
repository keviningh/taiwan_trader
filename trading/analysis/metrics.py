"""
績效指標：讀一次執行的資料夾，算這次跑得好不好，存成 `metrics.json`。只讀檔案，以前跑過的也能補算。

- 每一趟的損益都扣掉手續費和稅。勝率、盈虧比不扣的話會太樂觀，台指期的稅很重。
- 報酬率一天一個，用每個交易日最後的權益；回撤看每分鐘的權益，盤中掉下去的也算。
- 沒有東西可以算的是 None，例如沒有交易就沒有勝率。
- 交易分類：同一批來回照多空、日夜盤、出場原因、月份各分一次，每一組算一樣的統計。
"""

import csv
import json
import math
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

from common.products import ProductSpec, Section

METRICS_FILE = "metrics.json"

_DAYS_PER_YEAR = 242  # 台灣一年的交易日，2021 到 2026 的平均
_MINUTE = timedelta(minutes=1)


class TripStats(NamedTuple):
    """一組來回的統計。"""

    count: int
    total_pnl: float
    win_rate: float | None
    payoff_ratio: float | None  # 平均賺多少 ÷ 平均賠多少
    average_pnl: float | None
    profit_factor: float | None  # 總共賺多少 ÷ 總共賠多少
    max_losing_streak: int  # 最多連賠幾趟
    average_holding: timedelta | None


class Breakdown(NamedTuple):
    """同一批來回的四種分法，每種是組名 -> 那一組的統計；沒有來回的組不列。"""

    side: dict[str, TripStats]  # long、short
    section: dict[str, TripStats]  # 進場在哪一節，例如 day、night
    exit_tag: dict[str, TripStats]  # 平倉單的標記，沒填的是空字串
    month: dict[str, TripStats]  # 出場的交易日在哪個月，例如 2026-07


class Metrics(NamedTuple):
    """一次執行的指標。金額是元；成交價差、手續費、稅是付出去的，正的是成本。"""

    net_pnl: float  # 包括還沒平倉的部位
    return_rate: float  # 除以初始資金
    before_costs: float  # 不算成交價差、手續費、稅的話會是多少
    fill_difference: float | None  # 已經在成交價裡，拆出來看的，見 `_fill_difference`
    commission: float  # 平掉的來回，稅也是
    tax: float
    max_drawdown: float  # 從最高點最多掉多少，負的
    max_drawdown_rate: float  # 除以那個最高點
    sharpe: float | None  # 年化，無風險利率當成 0，Sortino 也是
    sortino: float | None
    start_date: str  # 實際跑到的第一個、最後一個交易日，例如 2026-07-03
    end_date: str
    days: int
    days_in_market: int  # 有部位或有成交的交易日
    trips: TripStats
    breakdown: Breakdown


class _EquityRow(NamedTuple):
    dt: datetime
    trading_date: str
    position: int
    cash: float
    equity: float


def measure(folder: Path, spec: ProductSpec) -> Metrics:
    """`folder` 是一次執行的資料夾，`spec` 是跑的那個商品。"""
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
    fill_difference = _fill_difference(
        folder, spec.multiplier, curve, is_bar=settings["data"] != "tick"
    )
    net_pnl = curve[-1].equity - initial
    max_drawdown, max_drawdown_rate = _max_drawdown(initial, curve)
    returns = _daily_returns(initial, curve)
    return Metrics(
        net_pnl=net_pnl,
        return_rate=net_pnl / initial,
        before_costs=net_pnl + (fill_difference or 0.0) + commission + tax,
        fill_difference=fill_difference,
        commission=commission,
        tax=tax,
        max_drawdown=max_drawdown,
        max_drawdown_rate=max_drawdown_rate,
        sharpe=_sharpe(returns),
        sortino=_sortino(returns),
        start_date=curve[0].trading_date,
        end_date=curve[-1].trading_date,
        days=len(returns),
        days_in_market=_days_in_market(initial, curve),
        trips=summarize_trips(trips),
        breakdown=_break_down(trips, curve, spec.session.sections),
    )


def save(metrics: Metrics, folder: Path) -> None:
    """時間長度存成秒，跟 `settings.json` 一樣。"""
    text = json.dumps(_plain(metrics), indent=2)
    (folder / METRICS_FILE).write_text(text + "\n", encoding="utf-8")


def report(m: Metrics) -> None:
    t = m.trips
    difference = m.fill_difference
    difference_text = "n/a" if difference is None else f"{-difference:z,.0f}"
    print(
        f"net        {m.net_pnl:,.0f} ({m.return_rate:.1%})\n"
        f"             before costs {m.before_costs:,.0f}, "
        f"fill difference {difference_text}, commission {-m.commission:z,.0f}, tax {-m.tax:z,.0f}\n"
        f"drawdown   {m.max_drawdown:,.0f} ({m.max_drawdown_rate:.1%})\n"
        f"ratios     Sharpe {_text(m.sharpe, '.2f')}, Sortino {_text(m.sortino, '.2f')}\n"
        f"trips      {t.count:,}, win rate {_text(t.win_rate, '.1%')}, "
        f"payoff {_text(t.payoff_ratio, '.2f')}, average {_text(t.average_pnl, ',.0f')}, "
        f"profit factor {_text(t.profit_factor, '.2f')}\n"
        f"             longest losing streak {t.max_losing_streak}, "
        f"average holding {_holding(t.average_holding)}\n"
        f"in market  {m.days_in_market} of {m.days} days"
    )
    if t.count:
        _report_breakdown(m.breakdown)


def _report_breakdown(b: Breakdown) -> None:
    """月份不印，跑好幾年的太長，看 `metrics.json`。"""
    print(
        f"\n{'':<20}{'trips':>7}{'pnl':>13}{'win rate':>10}{'payoff':>8}{'average':>10}"
    )
    tables = [
        "\n".join(
            f"{name or '(no tag)':<20}{t.count:>7,}{t.total_pnl:>13,.0f}"
            f"{_text(t.win_rate, '.1%'):>10}{_text(t.payoff_ratio, '.2f'):>8}"
            f"{_text(t.average_pnl, ',.0f'):>10}"
            for name, t in groups.items()
        )
        for groups in (b.side, b.section, b.exit_tag)
    ]
    print("\n\n".join(tables))


# ---- 每一趟 ----


def trip_pnl(trip: dict[str, str]) -> float:
    """這一趟賺賠多少，扣掉手續費和稅。"""
    return float(trip["gross_pnl"]) - float(trip["commission"]) - float(trip["tax"])


def summarize_trips(trips: list[dict[str, str]]) -> TripStats:
    """`trips` 是 `round_trips.csv` 的列，照平倉先後；只給一部分，就是那一部分的統計。"""
    pnls = [trip_pnl(t) for t in trips]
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
        total_pnl=sum(pnls),
        win_rate=len(wins) / len(trips) if trips else None,
        payoff_ratio=_mean(wins) / _mean(losses) if has_both else None,
        average_pnl=_mean(pnls) if trips else None,
        profit_factor=sum(wins) / sum(losses) if sum(losses) > 0 else None,
        max_losing_streak=longest,
        average_holding=sum(holdings, timedelta()) / len(trips) if trips else None,
    )


def _break_down(
    trips: list[dict[str, str]], curve: list[_EquityRow], sections: tuple[Section, ...]
) -> Breakdown:
    times = [row.dt for row in curve]

    def month(trip: dict[str, str]) -> str:
        """出場之後的第一列權益，就是那個交易日的；不能看日期，夜盤算下一個交易日。"""
        at = bisect_left(times, datetime.fromisoformat(trip["exit_dt"]))
        return curve[min(at, len(curve) - 1)].trading_date[:7]

    return Breakdown(
        side=_group(trips, lambda t: "long" if int(t["qty"]) > 0 else "short"),
        section=_group(
            trips,
            lambda t: _section_at(datetime.fromisoformat(t["entry_dt"]), sections),
        ),
        exit_tag=_group(trips, lambda t: t["exit_tag"]),
        month=_group(trips, month),
    )


def _group(
    trips: list[dict[str, str]], name_of: Callable[[dict[str, str]], str]
) -> dict[str, TripStats]:
    """照 `name_of` 分組，每一組各算一次，照組名排。"""
    groups = defaultdict(list)
    for trip in trips:
        groups[name_of(trip)].append(trip)
    return {name: summarize_trips(groups[name]) for name in sorted(groups)}


def _section_at(dt: datetime, sections: tuple[Section, ...]) -> str:
    """這個時刻在哪一節：最近一次開盤的那一節。"""

    def since_open(section: Section) -> timedelta:
        return (dt - datetime.combine(dt.date(), section.open)) % timedelta(days=1)

    return min(sections, key=since_open).name


# ---- 成交價差 ----


def _fill_difference(
    folder: Path, multiplier: float, curve: list[_EquityRow], is_bar: bool
) -> float | None:
    """
    市價單的成交價，比送出時的最新成交價差多少：設定的滑價，加上等到成交這段時間價格的變動。
    都不能算是 None。不算的：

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


def _plain(value: Any) -> Any:
    """轉成 JSON 寫得出來的：有欄位的結構變成 dict，時間長度變成秒。"""
    if isinstance(value, timedelta):
        return value.total_seconds()
    if hasattr(value, "_asdict"):
        value = value._asdict()
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    return value


def _text(value: float | None, spec: str) -> str:
    return "n/a" if value is None else format(value, spec)


def _holding(value: timedelta | None) -> str:
    if value is None:
        return "n/a"
    minutes = value / _MINUTE
    if minutes < 60 * 24:
        return f"{minutes:,.0f} minutes"
    return f"{minutes / 60 / 24:,.1f} days"
