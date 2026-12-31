"""
讀跑過的回測，給網頁用。只讀不改。一次執行一個資料夾，裡面有什麼見 `trading/runners/backtest.py`。
"""

import csv
import json
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

from analysis.metrics import METRICS_FILE

_SETTINGS_FILE = "settings.json"
_EPOCH = datetime(1970, 1, 1)


class Run(NamedTuple):
    name: str  # 資料夾的名字
    started_at: datetime
    settings: dict[str, Any]
    metrics: dict[str, Any] | None  # None 是還沒跑完，或中途停掉


class Alert(NamedTuple):
    contract: str  # 哪一段，例如 202611
    dt: str
    level: str
    kind: str  # 發生什麼
    rule: str  # 哪條風控規則，不是規則造成的是空的
    detail: str


class EquityCurve(NamedTuple):
    """每分鐘一點，三個一樣長。"""

    times: list[int]  # 台灣時間當成 UTC 的秒數：圖表只認 UTC，這樣畫出來才是台灣時間
    equity: list[int]  # 元
    drawdown: list[int]  # 比當時的最高點少多少，元，不是正的


def list_runs(outputs: Path) -> list[Run]:
    """每一次執行，從新到舊。"""
    if not outputs.is_dir():  # 還沒跑過
        return []
    runs = [_read_run(path.parent) for path in outputs.glob(f"*/{_SETTINGS_FILE}")]
    return sorted(runs, key=lambda run: run.started_at, reverse=True)


def find_run(outputs: Path, name: str) -> Run | None:
    """`name` 是網址來的，只認清單裡有的，不能拿來讀別的資料夾。"""
    return next((run for run in list_runs(outputs) if run.name == name), None)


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
        dt = datetime.fromisoformat(row["dt"])
        times.append(int((dt - _EPOCH).total_seconds()))
        equity.append(round(now))
        drawdown.append(round(now - peak))
    return EquityCurve(times, equity, drawdown)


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
    )


def _rows(path: Path):
    with path.open(newline="", encoding="utf-8") as file:
        yield from csv.DictReader(file)
