"""
讀跑過的回測，給網頁用；除了刪掉一整次，都不改。一次執行一個資料夾，裡面有什麼見
`trading/runners/backtest.py`。
"""

import csv
import json
import shutil
from datetime import date, datetime
from pathlib import Path
from typing import Any, NamedTuple

from analysis.metrics import METRICS_FILE, trip_pnl
from runners.backtest import is_running

_SETTINGS_FILE = "settings.json"
_EPOCH = datetime(1970, 1, 1)


class Run(NamedTuple):
    name: str  # 資料夾的名字
    started_at: datetime
    settings: dict[str, Any]
    metrics: dict[str, Any] | None  # None 是還沒跑完，或中途停掉
    is_running: bool


class Alert(NamedTuple):
    contract: str  # 哪一段，例如 202611
    dt: str
    level: str
    kind: str  # 發生什麼
    rule: str  # 哪條風控規則，不是規則造成的是空的
    detail: str


class EquityCurve(NamedTuple):
    """每分鐘一點，三個一樣長。"""

    times: list[int]  # 見 `seconds`
    equity: list[int]  # 元
    drawdown: list[int]  # 比當時的最高點少多少，元，不是正的


class ReturnCurve(NamedTuple):
    """累計報酬率，每個交易日一點，兩個一樣長。"""

    dates: list[str]  # 例如 2026-07-03
    return_rates: list[float]  # 那天最後的權益，比初始資金多幾成


class Contract(NamedTuple):
    """一段，一個合約。"""

    name: str  # 資料夾的名字，例如 202607
    symbol: str  # 完整的代號，例如 TAIFEX.TX.202607
    trips: int  # 幾趟來回


class Fill(NamedTuple):
    """一筆成交。"""

    time: int
    side: str  # buy、sell
    qty: int


class Trip(NamedTuple):
    """一趟來回。"""

    qty: int  # 正多負空
    entry_time: int
    entry_price: float
    exit_time: int
    exit_price: float
    pnl: float  # 扣掉手續費和稅
    exit_tag: str


def seconds(dt: datetime) -> int:
    """圖表的時間：把台灣時間當成 UTC 的秒數。圖表只認 UTC，這樣畫出來才是台灣時間。"""
    return int((dt - _EPOCH).total_seconds())


def list_runs(outputs: Path) -> list[Run]:
    """每一次執行，從新到舊。"""
    if not outputs.is_dir():  # 還沒跑過
        return []
    runs = [_read_run(path.parent) for path in outputs.glob(f"*/{_SETTINGS_FILE}")]
    return sorted(runs, key=lambda run: run.started_at, reverse=True)


def find_run(outputs: Path, name: str) -> Run | None:
    """`name` 是網址來的，只認清單裡有的，不能拿來讀別的資料夾。"""
    return next((run for run in list_runs(outputs) if run.name == name), None)


def delete_run(folder: Path) -> None:
    """整個資料夾刪掉，不能復原。還在跑的不能刪，叫之前要先看 `is_running`。"""
    shutil.rmtree(folder)


def read_alerts(folder: Path) -> list[Alert]:
    """每一段要注意的事，照合約、時間排；只是留紀錄的（info）不給。"""
    alerts = []
    for path in sorted(folder.glob("*/alerts.csv")):
        for row in _rows(path):
            if row["level"] != "info":
                # 以前跑的沒有 rule 這一欄，寫在 detail 前面
                alerts.append(Alert(path.parent.name, **{"rule": "", **row}))
    return alerts


def read_equity(folder: Path, initial_capital: float) -> EquityCurve:
    times, equity, drawdown = [], [], []
    peak = initial_capital
    for row in _rows(folder / "equity.csv"):
        now = float(row["equity"])
        peak = max(peak, now)
        times.append(_seconds_of(row["dt"]))
        equity.append(round(now))
        drawdown.append(round(now - peak))
    return EquityCurve(times, equity, drawdown)


def read_returns(folder: Path, initial_capital: float) -> ReturnCurve:
    closes = {  # 同一天留最後一列
        row["trading_date"]: float(row["equity"])
        for row in _rows(folder / "equity.csv")
    }
    return ReturnCurve(
        list(closes), [equity / initial_capital - 1 for equity in closes.values()]
    )


def list_contracts(folder: Path, symbol: str) -> list[Contract]:
    """這次跑了哪幾段，照時間排。`symbol` 是填的代號，可能是整個商品，也可能就是一個合約。"""
    contracts = []
    for path in sorted(folder.glob("*/round_trips.csv")):
        name = path.parent.name
        is_whole = symbol.endswith(f".{name}")  # 填的就是這個合約
        contracts.append(
            Contract(
                name,
                symbol if is_whole else f"{symbol}.{name}",
                trips=sum(1 for _ in _rows(path)),
            )
        )
    return contracts


def read_days(folder: Path) -> tuple[date, date]:
    """`folder` 是其中一段，有跑的第一個和最後一個交易日。"""
    days = [row["trading_date"] for row in _rows(folder / "equity.csv")]
    return date.fromisoformat(days[0]), date.fromisoformat(days[-1])


def read_trips(folder: Path) -> list[Trip]:
    return [
        Trip(
            qty=int(row["qty"]),
            entry_time=_seconds_of(row["entry_dt"]),
            entry_price=float(row["entry_price"]),
            exit_time=_seconds_of(row["exit_dt"]),
            exit_price=float(row["exit_price"]),
            pnl=trip_pnl(row),
            exit_tag=row["exit_tag"],
        )
        for row in _rows(folder / "round_trips.csv")
    ]


def read_fills(folder: Path) -> list[Fill]:
    """每一筆成交，照時間排。到期結算沒有委託，從來回補上。"""
    fills = [
        Fill(_seconds_of(row["dt"]), row["side"], int(row["qty"]))
        for row in _rows(folder / "orders.csv")
        if row["event"] == "filled"
    ]
    for row in _rows(folder / "round_trips.csv"):
        if not row["exit_order_id"]:
            qty = int(row["qty"])
            side = "sell" if qty > 0 else "buy"
            fills.append(Fill(_seconds_of(row["exit_dt"]), side, abs(qty)))
    return sorted(fills)


def _seconds_of(text: str) -> int:
    return seconds(datetime.fromisoformat(text))


def _read_run(folder: Path) -> Run:
    settings = folder / _SETTINGS_FILE
    metrics = folder / METRICS_FILE
    return Run(
        name=folder.name,
        # 這個檔開跑前就寫好，之後不會再動
        started_at=datetime.fromtimestamp(settings.stat().st_mtime),
        settings=json.loads(settings.read_text(encoding="utf-8")),
        metrics=json.loads(metrics.read_text(encoding="utf-8"))
        if metrics.exists()
        else None,
        is_running=is_running(folder),
    )


def _rows(path: Path):
    with path.open(newline="", encoding="utf-8") as file:
        yield from csv.DictReader(file)
