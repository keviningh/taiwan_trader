"""
比對一個合約兩邊的結果。只讀檔案，不用重跑也能再比一次。

逐筆：用進場的時間和方向配對，每一趟是下面其中一種。

    same         時間、價格、出場原因、毛損益都一樣
    limit_gap    限價單遇到跳空：WonderTrader 成交在開盤價，我們成交在限價，它的比較好
    settlement   到期結算：只有我們有，WonderTrader 的部位留著
    mismatch     其他全部，就是對不上

逐日：比已實現損益（扣稅）和未實現損益，先扣掉 limit_gap 和 settlement 造成的差額。
"""

import csv
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

from engine_strategy import LIMIT
from wt.runner import BARS, RESULTS

from engine import AccountConfig, Instrument

SAME = "same"
LIMIT_GAP = "limit_gap"
SETTLEMENT = "settlement"
MISMATCH = "mismatch"

# 印在結果下面的說明；為什麼這樣選見 `docs/engine/gateway.md` 的「成交在什麼價」和「收盤和到期」
REASONS = {
    LIMIT_GAP: "price jumped past a limit order: WonderTrader fills at the open, "
    "engine at the limit",
    SETTLEMENT: "still open at expiry: engine closes it at the last price, "
    "WonderTrader leaves it open",
    MISMATCH: "no known reason",
}

_MINUTE = timedelta(minutes=1)
_TOLERANCE = 1.0  # 元。WonderTrader 每次成交都把稅捨入到分，累計起來會差一點


class Trip(NamedTuple):
    """一趟來回，兩邊共同的格式。時間到分鐘。"""

    entry_dt: datetime
    side: int  # 1 是多，-1 是空
    exit_dt: datetime
    entry_price: float
    exit_price: float
    reason: str  # 出場原因
    gross_pnl: float


class TripPair(NamedTuple):
    result: str
    engine: Trip | None  # 只有一邊有的，另一邊是 None
    wt: Trip | None


class DayPair(NamedTuple):
    """一個交易日收盤時，從開始累計的損益；`known` 是逐筆已經說明的差額（engine 減 WonderTrader）。"""

    result: str  # same 或 mismatch
    trading_date: date
    engine_realized: float  # 扣掉稅
    wt_realized: float
    known_realized: float
    engine_unrealized: float
    wt_unrealized: float
    known_unrealized: float


class Comparison(NamedTuple):
    symbol: str
    trips: list[TripPair]
    days: list[DayPair]


def compare(
    instrument: Instrument,
    account: AccountConfig,
    first_day: date,
    last_day: date,
    folder: Path,
) -> Comparison:
    """`folder` 是這個合約的資料夾，兩邊都已經跑完。"""
    trips = _pair_trips(instrument, folder)
    days = instrument.calendar.trading_days(first_day, last_day)
    known = _known_differences(instrument, account, trips, days)
    return Comparison(
        instrument.symbol, trips, _pair_days(instrument, account, known, folder)
    )


# ---- 逐筆 ----


def _pair_trips(instrument: Instrument, folder: Path) -> list[TripPair]:
    ours = _by_entry(_engine_trips(folder))
    theirs = _by_entry(_wt_trips(folder))
    opens = _opens(instrument.symbol, folder)
    pairs = []
    for key in sorted(ours.keys() | theirs.keys()):
        engine, wt = ours.get(key), theirs.get(key)
        result = _judge(engine, wt, opens, instrument.expires_at)
        pairs.append(TripPair(result, engine, wt))
    return pairs


def _judge(
    engine: Trip | None,
    wt: Trip | None,
    opens: dict[datetime, float],
    expires_at: datetime | None,
) -> str:
    if engine == wt:
        return SAME
    if wt is None:
        is_settled = engine.reason == SETTLEMENT and engine.exit_dt == expires_at
        return SETTLEMENT if is_settled else MISMATCH
    if engine is None:
        return MISMATCH
    others_same = engine == wt._replace(
        exit_price=engine.exit_price, gross_pnl=engine.gross_pnl
    )
    at_open = wt.exit_price == opens[wt.exit_dt]
    is_better = (wt.exit_price - engine.exit_price) * wt.side > 0
    if others_same and wt.reason == LIMIT and at_open and is_better:
        return LIMIT_GAP
    return MISMATCH


def _by_entry(trips: list[Trip]) -> dict[tuple[datetime, int], Trip]:
    by_entry = {(t.entry_dt, t.side): t for t in trips}
    if len(by_entry) != len(trips):
        raise ValueError("two trips have the same entry minute and side")
    return by_entry


def _engine_trips(folder: Path) -> list[Trip]:
    trips = []
    for row in _rows(folder / "engine" / "round_trips.csv"):
        entry, end = (datetime.fromisoformat(row[k]) for k in ("entry_dt", "exit_dt"))
        trips.append(
            Trip(
                entry_dt=entry.replace(second=0, microsecond=0),
                side=int(row["qty"]),
                exit_dt=end.replace(second=0, microsecond=0),
                entry_price=float(row["entry_price"]),
                exit_price=float(row["exit_price"]),
                reason=row["exit_tag"],
                gross_pnl=float(row["gross_pnl"]),
            )
        )
    return trips


def _wt_trips(folder: Path) -> list[Trip]:
    """它標的是那根 K 收完的時刻，減一分鐘才是成交的那一分鐘。"""
    return [
        Trip(
            entry_dt=datetime.strptime(row["opentime"], "%Y%m%d%H%M") - _MINUTE,
            side=1 if row["direct"] == "LONG" else -1,
            exit_dt=datetime.strptime(row["closetime"], "%Y%m%d%H%M") - _MINUTE,
            entry_price=float(row["openprice"]),
            exit_price=float(row["closeprice"]),
            reason=row["exittag"],
            gross_pnl=float(row["profit"]),
        )
        for row in _rows(folder / RESULTS / "closes.csv")
    ]


def _opens(symbol: str, folder: Path) -> dict[datetime, float]:
    """每一分鐘的開盤價，用那一分鐘開始的時刻查。"""
    return {
        datetime.strptime(row["date"] + row["time"], "%Y%m%d%H:%M:%S") - _MINUTE: float(
            row["open"]
        )
        for row in _rows(folder / BARS / f"{symbol}_m1.csv")
    }


# ---- 逐日 ----


def _known_differences(
    instrument: Instrument,
    account: AccountConfig,
    trips: list[TripPair],
    days: list[date],
) -> dict[date, tuple[float, float]]:
    """每個交易日收盤時，逐筆已經說明的差額累計多少：(已實現, 未實現)。"""
    sections = [(s, day) for day in days for s in instrument.sections_on(day)]
    realized: dict[date, float] = defaultdict(float)
    unrealized: dict[date, float] = defaultdict(float)
    for result, engine, wt in trips:
        if result not in (LIMIT_GAP, SETTLEMENT):
            continue
        at = engine.exit_dt
        day = next(d for s, d in sections if s.opens_at <= at <= s.closes_at)
        exit_tax = account.fees.tax(engine.exit_price, -engine.side, daytrade=False)
        if result == LIMIT_GAP:
            wt_tax = account.fees.tax(wt.exit_price, -wt.side, daytrade=False)
            realized[day] += (engine.gross_pnl - exit_tax) - (wt.gross_pnl - wt_tax)
        else:  # 我們結掉了，它還留著，算在未實現
            realized[day] += engine.gross_pnl - exit_tax
            unrealized[day] -= engine.gross_pnl

    known, total = {}, 0.0
    for day in days:
        total += realized[day]
        known[day] = (total, unrealized[day])
    return known


def _pair_days(
    instrument: Instrument,
    account: AccountConfig,
    known: dict[date, tuple[float, float]],
    folder: Path,
) -> list[DayPair]:
    ours = {}  # 同一天留最後一列，就是收盤後的
    for row in _rows(folder / "engine" / "equity.csv"):
        cash, equity = float(row["cash"]), float(row["equity"])
        day = date.fromisoformat(row["trading_date"])
        ours[day] = (cash - account.initial_capital, equity - cash)
    theirs = {}
    for row in _rows(folder / RESULTS / "funds.csv"):
        day = datetime.strptime(row["date"], "%Y%m%d").date()
        # 休市日前一晚的夜盤，它會多寫一列休市日，同一天也可能有兩列，最後一列才是收盤
        if instrument.calendar.is_trading_day(day):
            realized = float(row["closeprofit"]) - float(row["fee"])
            theirs[day] = (realized, float(row["positionprofit"]))

    pairs = []
    missing = (float("nan"), float("nan"))  # 少了哪一天，跟什麼比都不會一樣
    for day in sorted(known.keys() | ours.keys() | theirs.keys()):
        engine, wt = ours.get(day, missing), theirs.get(day, missing)
        expected = known.get(day, missing)
        is_same = all(
            abs(e - w - k) <= _TOLERANCE for e, w, k in zip(engine, wt, expected)
        )
        values = [x for three in zip(engine, wt, expected) for x in three]
        pairs.append(DayPair(SAME if is_same else MISMATCH, day, *values))
    return pairs


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8") as file:
        return list(csv.DictReader(file))
