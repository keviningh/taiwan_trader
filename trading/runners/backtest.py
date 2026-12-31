"""
跑回測的入口：填的是商品代號、策略代稱、數字這種簡單的值，規格、日曆、費用、行情檔在這裡找齊。
`run_backtest.py` 和之後的 UI 都從這裡跑。

照代號切成幾段，一段一個合約、一個引擎，一段跑完才跑下一段：

    TAIFEX.TX          每個合約各一段，見 `months.py`
    TAIFEX.TX.202611   只有這個合約一段
    TWSE.STK.2330      只有這檔股票一段

- 前一段剩下的現金是下一段的初始資金；策略每一段建一份新的，不帶之前的狀態。
- 每次執行一個資料夾：這次填的參數（`settings.json`，開跑前就寫好）、每一段的紀錄各一個資料夾；
  全部跑完，來回和權益再各合併一份，前面多一欄合約（單號每一段都從 1 開始）。
"""

import csv
import json
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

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

STORAGE = Path(__file__).resolve().parents[2] / "storage"
REFERENCE = STORAGE / "reference"
OUTPUTS = Path(__file__).resolve().parents[1] / "outputs"

_MERGED = ("round_trips.csv", "equity.csv")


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
    回傳這次的輸出資料夾。日期是交易日，None 是有資料的全部；`strategy`、`risk_plan` 是對照表裡的代稱，`params`、
    `risk_params`（規則名字 -> 數字）只寫要改的，沒給的用表裡的；`data` 是成交從哪讀：`m1`、`d` 是 K 棒，`tick` 是逐筆。
    """
    settings = dict(locals())  # 要在第一行，這時候只有參數
    if strategy not in STRATEGIES:
        raise ValueError(f"unknown strategy {strategy}, choose from {list(STRATEGIES)}")
    if data not in ("m1", "d", "tick"):
        raise ValueError(f"data must be m1, d or tick: {data!r}")

    entry = STRATEGIES[strategy]
    params = {**entry.params, **params}
    risk_params = _filled(risk_plan, risk_params)
    # 存補滿之後的，以後改了對照表，這份還是能照樣重跑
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
    results = {}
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
        if not results:  # 第一段建得起來，設定就沒問題，才留下紀錄
            _save(settings, output)
        result = engine.run()
        results[contract] = result
        cash = result.account.cash
        levels = _count_alerts(_folder(output, contract))
        print(
            f"{contract}: {len(result.round_trips)} round trips, cash {cash:,.0f}, "
            f"{levels['warning']} warnings, {levels['error']} errors"
        )

    for name in _MERGED:
        _merge(output, name, list(results))
    _report(list(results.values()))
    return output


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
    # `through` 只影響復權係數，這裡用不到
    schedule = RolloverSchedule.load(
        REFERENCE, spec.exchange, spec.product, through=date.max
    )
    if not schedule.rollovers:
        raise ValueError(f"{symbol} has no rollover schedule, give one symbol instead")
    return split_months(schedule, calendar, reader, first_day, last_day)


# ---- 輸出 ----


def _folder(output: Path, contract: str) -> Path:
    """一段的紀錄放在哪，例如 `202607`。"""
    return output / contract.rpartition(".")[2]


def _save(settings: dict[str, Any], output: Path) -> None:
    """存這次填的參數。"""
    text = json.dumps(settings, indent=2, default=_plain)
    (output / "settings.json").write_text(text + "\n", encoding="utf-8")


def _plain(value: Any) -> Any:
    """JSON 沒有的型別：時間長度存成秒，日期存成文字。"""
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    return str(value)


def _merge(output: Path, name: str, contracts: list[str]) -> None:
    """把每一段的 `name` 照順序接成一份，放在外層。"""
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
    """這一段要注意的事，每個層級各有幾件；是什麼事看 `alerts.csv`。"""
    with (folder / "alerts.csv").open(newline="", encoding="utf-8") as file:
        return Counter(row["level"] for row in csv.DictReader(file))


def _report(results: list) -> None:
    accounts = [r.account for r in results]
    print(
        f"{sum(len(r.round_trips) for r in results)} round trips, "
        f"gross {sum(a.realized for a in accounts):,.0f}, "
        f"commission {sum(a.commission for a in accounts):,.0f}, "
        f"tax {sum(a.tax for a in accounts):,.0f}, "
        f"cash {accounts[-1].cash:,.0f}, position {accounts[-1].position}"
    )
