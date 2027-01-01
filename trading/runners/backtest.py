"""
跑回測的入口，`run_backtest.py` 和 UI 都從這裡跑。
找齊規格、日曆、費用、行情檔，照代號切成幾段，一段一個合約、一個引擎。

- 一段跑完才跑下一段：剩下的現金是下一段的初始資金，策略每一段建一份新的。
- 每次執行一個資料夾，每一段的紀錄各一個資料夾；全部跑完再合併成一份，算績效指標。
"""

import csv
import json
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, TextIO

from analysis import metrics
from risk_plans import RISK_PLANS
from runners.months import split_months
from strategies.registry import STRATEGIES

from engine import (
    AccountConfig,
    BacktestConfig,
    BarReader,
    FeePlans,
    HistoryLoader,
    Instrument,
    ProductCatalog,
    RolloverSchedule,
    TickReader,
    TradingCalendar,
    build_backtest,
)

try:
    import fcntl
except ImportError:  # Windows 沒有，就不鎖
    fcntl = None

STORAGE = Path(__file__).resolve().parents[2] / "storage"
REFERENCE = STORAGE / "reference"
OUTPUTS = Path(__file__).resolve().parents[1] / "outputs"

_MERGED = ("round_trips.csv", "equity.csv")
_SETTINGS_FILE = "settings.json"  # 跑的時候鎖著，見 `_save`


def find_spec(symbol: str):
    """這個代號的商品規格：乘數、保證金、交易時段。"""
    exchange, product, *_ = symbol.split(".")
    return ProductCatalog.load(REFERENCE).get(exchange, product)


def run_backtest(
    symbol: str,
    first_day: date | None,
    last_day: date | None,
    strategy: str,
    params: dict[str, Any],
    risk_plan: str,
    risk_params: dict[str, dict[str, Any]],
    initial_capital: float,
    fee_plan: str,
    data: str,
    slippage_ticks: int,
    latency: timedelta,
) -> Path:
    """
    回傳這次的輸出資料夾。

    - `first_day`、`last_day` 是交易日，None 是有資料的全部。
    - `strategy`、`risk_plan` 是對照表裡的代稱；`params`、`risk_params`（規則名字 -> 數字）只寫要改的。
    - `data` 是成交從哪讀：`m1`、`d` 是 K 棒，`tick` 是逐筆。
    """
    settings = dict(locals())  # 要在第一行，這時候只有參數
    if strategy not in STRATEGIES:
        raise ValueError(f"unknown strategy {strategy}, choose from {list(STRATEGIES)}")
    if data not in ("m1", "d", "tick"):
        raise ValueError(f"data must be m1, d or tick: {data!r}")

    entry = STRATEGIES[strategy]
    params = {**entry.params, **params}
    risk_params = _filled(risk_plan, risk_params)
    # 存補滿之後的，改了對照表也能照樣重跑
    settings |= {"params": params, "risk_params": risk_params}
    risk_rules = [rule(**risk_params[rule.__name__]) for rule in RISK_PLANS[risk_plan]]

    spec = find_spec(symbol)
    calendar = TradingCalendar.load(REFERENCE, spec.calendar_name)
    fees = FeePlans.load(REFERENCE).fees(fee_plan, spec)
    if data == "tick":
        reader = TickReader(STORAGE / "bin" / "ticks")
    else:
        reader = BarReader(STORAGE / "csv", data)
    spans = _split(symbol, spec, calendar, reader, first_day, last_day)

    output = OUTPUTS / f"{strategy}_{symbol}_{datetime.now():%Y%m%d_%H%M%S}"
    cash = initial_capital
    finished = []  # 跑完的合約
    for contract, (first, last) in spans.items():
        engine = build_backtest(
            instrument=Instrument(contract, spec, calendar),
            account=AccountConfig(initial_capital=cash, fees=fees),
            strategy=entry.strategy(**params),
            risk_rules=risk_rules,
            backtest=BacktestConfig(
                reader=reader,
                history=HistoryLoader(STORAGE),
                first_day=first,
                last_day=last,
                slippage_ticks=slippage_ticks,
                latency=latency,
            ),
            output=_folder(output, contract),
        )
        if not finished:  # 第一段建得起來，設定就沒問題，才留下紀錄
            lock = _save(settings, output)
        result = engine.run()
        finished.append(contract)
        cash = result.account.cash
        levels = _count_alerts(_folder(output, contract))
        print(
            f"{contract}: {len(result.round_trips)} round trips, cash {cash:,.0f}, "
            f"{levels['warning']} warnings, {levels['error']} errors"
        )

    for name in _MERGED:
        _merge(output, name, finished)
    measured = metrics.measure(output, spec)
    metrics.save(measured, output)
    print()
    metrics.report(measured)
    lock.close()
    return output


def is_running(output: Path) -> bool:
    """`output` 那一次還在跑。中斷、當掉的不算。"""
    if fcntl is None:
        return False
    with (output / _SETTINGS_FILE).open(encoding="utf-8") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def _filled(
    risk_plan: str, changes: dict[str, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """這一組風控每條規則的數字：表裡的，加上這次要改的。"""
    if risk_plan not in RISK_PLANS:
        raise ValueError(
            f"unknown risk plan {risk_plan}, choose from {list(RISK_PLANS)}"
        )
    defaults = {rule.__name__: kw for rule, kw in RISK_PLANS[risk_plan].items()}
    if unknown := sorted(changes.keys() - defaults.keys()):
        raise ValueError(
            f"risk plan {risk_plan} has no {unknown}, only {list(defaults)}"
        )
    return {name: {**kw, **changes.get(name, {})} for name, kw in defaults.items()}


def _split(
    symbol: str,
    spec,
    calendar: TradingCalendar,
    reader,
    first_day: date | None,
    last_day: date | None,
) -> dict[str, tuple[date | None, date | None]]:
    """要跑哪幾段：合約 -> 從哪天到哪天。"""
    if symbol != spec.key:
        return {symbol: (first_day, last_day)}
    schedule = RolloverSchedule.load(REFERENCE, spec.exchange, spec.product)
    if not schedule.rollovers:
        raise ValueError(f"{symbol} has no rollover schedule, give one symbol instead")
    return split_months(schedule, calendar, reader, first_day, last_day)


# ---- 輸出 ----


def _folder(output: Path, contract: str) -> Path:
    """一段的紀錄放在哪，例如 `202607`。"""
    return output / contract.rpartition(".")[2]


def _save(settings: dict[str, Any], output: Path) -> TextIO:
    """存這次填的參數。回傳的檔案關掉之前都鎖著，代表還在跑；程式中斷時系統會放開。"""
    file = (output / _SETTINGS_FILE).open("w", encoding="utf-8")
    if fcntl:
        fcntl.flock(file, fcntl.LOCK_EX)
    file.write(json.dumps(settings, indent=2, default=_plain) + "\n")
    file.flush()
    return file


def _plain(value: Any) -> Any:
    """JSON 沒有的型別：時間長度存成秒，日期存成文字。"""
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    return str(value)


def _merge(output: Path, name: str, contracts: list[str]) -> None:
    """把每一段的 `name` 照順序接成一份，放在外層。前面多一欄合約，單號每一段都從 1 開始。"""
    with (output / name).open("w", newline="", encoding="utf-8") as merged:
        writer = csv.writer(merged, lineterminator="\n")
        for i, contract in enumerate(contracts):
            path = _folder(output, contract) / name
            with path.open(newline="", encoding="utf-8") as file:
                rows = csv.reader(file)
                header = next(rows)
                if i == 0:
                    writer.writerow(["symbol", *header])
                writer.writerows([contract, *row] for row in rows)


def _count_alerts(folder: Path) -> Counter[str]:
    """這一段要注意的事，每個層級各有幾件。"""
    with (folder / "alerts.csv").open(newline="", encoding="utf-8") as file:
        return Counter(row["level"] for row in csv.DictReader(file))
