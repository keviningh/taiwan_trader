"""
逐月跑：一個期貨商品的每個合約各跑一次，一個接一個，從前一個到期跑到自己到期。

- 哪一天的主要合約是哪個，照換月排程。前一個合約結算完，下一個才開始，沒有部位跨過換月。
- 前一個剩下的現金是下一個的初始資金；策略每個合約用一份新的複本，不帶之前的狀態。
- 每個合約的紀錄各一個資料夾；全部跑完，來回和權益再各合併一份，前面多一欄合約（單號每個合約都從 1 開始）。
"""

import csv
from copy import deepcopy
from datetime import date
from pathlib import Path

from engine import (
    AccountConfig,
    BacktestConfig,
    Instrument,
    ProductCatalog,
    RolloverSchedule,
    Strategy,
    TradingCalendar,
    build_backtest,
)

_MERGED = ("round_trips.csv", "equity.csv")


def run_months(
    product_key: str,
    reference: Path,
    account: AccountConfig,
    strategy: Strategy,
    risk_rules: list,
    backtest: BacktestConfig,
    output: Path | None,
) -> dict:
    """
    `product_key` 例如 TAIFEX.TX，要有換月排程；`reference` 是放排程、日曆、商品規格的資料夾。日期照 `backtest` 的，
    None 是有資料的全部。回傳合約 -> 跑完的結果（`RunResult`），照時間排。
    """
    exchange, _, product = product_key.partition(".")
    catalog = ProductCatalog.load(reference)
    calendar = TradingCalendar.load(
        reference, catalog.get(exchange, product).calendar_name
    )
    # `through` 只影響復權係數，這裡用不到
    schedule = RolloverSchedule.load(reference, exchange, product, through=date.max)
    if not schedule.rollovers:
        raise ValueError(f"{product_key} has no rollover schedule")

    results = {}
    for symbol, days in _split(schedule, calendar, backtest).items():
        engine = build_backtest(
            instrument=Instrument.load(symbol, catalog, calendar),
            account=account,
            strategy=deepcopy(strategy),
            risk_rules=risk_rules,
            backtest=backtest._replace(first_day=days[0], last_day=days[-1]),
            output=None if output is None else _folder(output, symbol),
        )
        result = engine.run()
        results[symbol] = result
        account = account._replace(initial_capital=result.account.cash)
        print(
            f"{symbol} {days[0]} ~ {days[-1]}: {len(result.round_trips)} round trips, "
            f"cash {result.account.cash:,.0f}"
        )
    if output is not None:
        for name in _MERGED:
            _merge(output, name, list(results))
    return results


def _split(
    schedule: RolloverSchedule, calendar: TradingCalendar, backtest: BacktestConfig
) -> dict[str, list[date]]:
    """合約 -> 要跑的交易日：它是主要合約的那幾天。資料要完整，缺一天就報錯。"""
    symbols = [schedule.rollovers[0].from_symbol]
    symbols += [r.to_symbol for r in schedule.rollovers]
    available = {
        day
        for symbol in symbols
        for day in backtest.reader.days(str(symbol))
        if schedule.contract_on(day) == symbol
    }
    if not available:
        raise ValueError(f"no data for {symbols[0]} or any later contract")

    first_day = backtest.first_day or min(available)
    last_day = backtest.last_day or max(available)
    days = calendar.trading_days(first_day, last_day)
    if not days:
        raise ValueError(f"no trading day between {first_day} and {last_day}")
    if missing := [str(day) for day in days if day not in available]:
        raise ValueError(
            f"no data for {len(missing)} trading days, from {missing[0]} to {missing[-1]}; "
            f"data covers {min(available)} to {max(available)}"
        )

    split: dict[str, list[date]] = {}
    for day in days:
        split.setdefault(str(schedule.contract_on(day)), []).append(day)
    return split


def _folder(output: Path, symbol: str) -> Path:
    """一個合約的紀錄放在哪，例如 `202607`。"""
    return output / symbol.rpartition(".")[2]


def _merge(output: Path, name: str, symbols: list[str]) -> None:
    """把每個合約的 `name` 照順序接成一份，放在外層。"""
    with (output / name).open("w", newline="", encoding="utf-8") as merged:
        writer = csv.writer(merged, lineterminator="\n")
        for i, symbol in enumerate(symbols):
            path = _folder(output, symbol) / name
            with path.open(newline="", encoding="utf-8") as file:
                rows = csv.reader(file)
                header = next(rows)
                if i == 0:
                    writer.writerow(["symbol", *header])
                writer.writerows([symbol, *row] for row in rows)
