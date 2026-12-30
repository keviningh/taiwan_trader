"""
跟 WonderTrader 對帳：同一支策略、同一份 1 分 K，兩邊各跑一次，逐筆、逐日比。要跑什麼在最下面填，直接執行這個檔。
有一筆說不出原因，就以失敗結束。怎麼比見 `compare.py`。

沒有測到的：多口、反手、二擇一、一根 K 裡限價和停損都碰到、逐筆資料、股票。

結果放在固定的資料夾，每次先清空再寫：

    outputs/<商品>_<overnight 或 intraday>/
      trips.csv、days.csv     比對的結果，每個合約接在一起
      202611/engine/          engine 的紀錄
      202611/wt/              WonderTrader 的資料、設定、結果
      202611/log.txt          這個合約跑的時候印的字
"""

import csv
import math
import os
import shutil
import sys
from collections import Counter
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
from multiprocessing import get_context
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "trading"))

from compare import (
    LIMIT_GAP,
    MISMATCH,
    REASONS,
    SAME,
    SETTLEMENT,
    Comparison,
    DayPair,
    Trip,
    compare,
)
from engine_strategy import FLAT, LIMIT, STOP, AlternatingExit
from runners.months import split_months
from wt.runner import run_wt

from engine import (
    AccountConfig,
    BacktestConfig,
    BarReader,
    FeePlans,
    HistoryLoader,
    Instrument,
    ProductCatalog,
    RolloverSchedule,
    TradingCalendar,
    build_backtest,
)

STORAGE = ROOT / "storage"
REFERENCE = STORAGE / "reference"
OUTPUTS = Path(__file__).resolve().parent / "outputs"

INITIAL_CAPITAL = 10_000_000
_SHOWN = 5  # 對不上的，逐筆、逐日各印前幾筆


def run_reconcile(product: str, contracts: list[str], intraday: bool) -> bool:
    """
    `product` 例如 TAIFEX.TX；`contracts` 是哪幾個月份，例如 ["202611"]，空的是有資料的全部。
    回傳有沒有全部對上。
    """
    exchange, name = product.split(".")
    spec = ProductCatalog.load(REFERENCE).get(exchange, name)
    calendar = TradingCalendar.load(REFERENCE, spec.calendar_name)
    # `through` 只影響復權係數，這裡用不到
    schedule = RolloverSchedule.load(REFERENCE, exchange, name, through=date.max)
    spans = split_months(schedule, calendar, _reader(), None, None)
    if contracts:
        spans = {f"{product}.{c}": spans[f"{product}.{c}"] for c in contracts}

    hold = "intraday" if intraday else "overnight"
    output = OUTPUTS / f"{product}_{hold}"
    if output.exists():
        shutil.rmtree(output)
    # WonderTrader 一個程序只能跑一次，所以一個合約一個新的程序
    with ProcessPoolExecutor(
        mp_context=get_context("spawn"), max_tasks_per_child=1
    ) as pool:
        running = [
            pool.submit(
                _run_contract, symbol, first, last, intraday, output / symbol[-6:]
            )
            for symbol, (first, last) in spans.items()
        ]
        results = [r.result() for r in running]

    _write(output, results)
    print(f"\n{product} {hold}")
    return _report(results, exits=[LIMIT, STOP, *([FLAT] if intraday else [])])


def _run_contract(
    symbol: str, first_day: date, last_day: date, intraday: bool, folder: Path
) -> Comparison:
    """在自己的程序裡跑：兩邊各一次，再比對。"""
    folder.mkdir(parents=True)
    _print_to(folder / "log.txt")
    exchange, product, _ = symbol.split(".")
    spec = ProductCatalog.load(REFERENCE).get(exchange, product)
    calendar = TradingCalendar.load(REFERENCE, spec.calendar_name)
    instrument = Instrument(symbol, spec, calendar)
    # WonderTrader 的期貨費用只放得下稅，手續費兩邊都是 0，權益才能直接比
    no_commission = {spec.key: {"commission": 0, "commission_by_volume": True}}
    fees = FeePlans({"NONE": no_commission}).fees("NONE", spec)
    account = AccountConfig(initial_capital=INITIAL_CAPITAL, fees=fees)

    build_backtest(
        instrument=instrument,
        account=account,
        strategy=AlternatingExit(intraday),
        risk_rules=[],
        backtest=BacktestConfig(
            reader=_reader(),
            history=HistoryLoader(STORAGE),
            first_day=first_day,
            last_day=last_day,
            slippage_ticks=0,
            latency=timedelta(0),
        ),
        output=folder / "engine",
    ).run()
    run_wt(instrument, _reader(), first_day, last_day, intraday, folder)
    return compare(instrument, account, first_day, last_day, folder)


def _reader() -> BarReader:
    return BarReader(STORAGE / "csv", "m1")


def _print_to(path: Path) -> None:
    """這個程序之後印的都寫進檔案；WonderTrader 是 C++ 印的，要換掉底層的輸出才收得到。"""
    with path.open("w") as file:
        for stream in (sys.stdout, sys.stderr):
            stream.flush()
            os.dup2(file.fileno(), stream.fileno())


# ---- 結果 ----


def _write(output: Path, results: list[Comparison]) -> None:
    empty = [None] * len(Trip._fields)
    trips = [f"{side}_{field}" for side in ("engine", "wt") for field in Trip._fields]
    with (output / "trips.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(("symbol", "result", *trips))
        for r in results:
            for result, engine, wt in r.trips:
                writer.writerow((r.symbol, result, *(engine or empty), *(wt or empty)))
    with (output / "days.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(("symbol", *DayPair._fields))
        writer.writerows((r.symbol, *day) for r in results for day in r.days)


def _report(results: list[Comparison], exits: list[str]) -> bool:
    """印出每個合約的結果。`exits` 是一定要測到的出場原因，少一種就不算通過。"""
    _print_trips(results)
    _print_equity(results)

    trips = [x for r in results for x in r.trips]
    reasons = Counter(x.engine.reason for x in trips if x.engine)
    print("\nexits: " + ", ".join(f"{k} {n}" for k, n in reasons.most_common()))
    wrong_trips = [x for x in trips if x.result == MISMATCH]
    wrong_days = [x for r in results for x in r.days if x.result == MISMATCH]
    for x in wrong_trips[:_SHOWN]:
        print(f"trip  engine  {_describe(x.engine)}\n      wt      {_describe(x.wt)}")
    for x in wrong_days[:_SHOWN]:
        realized, unrealized = _unexplained(x)
        if math.isnan(realized):
            print(f"day   {x.trading_date}  missing on one side")
            continue
        print(
            f"day   {x.trading_date}  unexplained: "
            f"realized {realized:,.2f}, unrealized {unrealized:,.2f}"
        )
    untested = [reason for reason in exits if not reasons[reason]]
    if untested:
        print(f"never happened: {', '.join(untested)}")
    if wrong_trips or wrong_days:
        print(f"no known reason: {len(wrong_trips)} trips, {len(wrong_days)} days")
    is_ok = not (wrong_trips or wrong_days or untested)
    print("PASSED" if is_ok else "FAILED")
    return is_ok


def _print_trips(results: list[Comparison]) -> None:
    kinds = (SAME, LIMIT_GAP, SETTLEMENT, MISMATCH)
    line = "{:<10}{:>8}{:>8}{:>11}{:>12}{:>10}"
    print("\nTRIPS: every round trip")
    print(line.format("contract", "total", *kinds))
    total = Counter()
    for r in results:
        counts = Counter(x.result for x in r.trips)
        total += counts
        print(line.format(r.symbol[-6:], counts.total(), *(counts[k] for k in kinds)))
    print(line.format("total", total.total(), *(total[k] for k in kinds)))
    print()
    for kind, reason in REASONS.items():
        print(f"  {kind:<12}{reason}")


def _print_equity(results: list[Comparison]) -> None:
    """每個合約最後一天的損益，已實現加未實現；比對時兩個分開比，對不上才分開印。"""
    names = ("engine", "wt", "difference", "explained")
    line = "{:<10}{:>6}" + "{:>z13,.0f}" * len(names) + "{:>17.2f}"
    print("\nEQUITY: profit after tax at the end of each contract")
    header = "{:<10}{:>6}" + "{:>13}" * len(names) + "{:>17}"
    print(header.format("contract", "days", *names, "max_unexplained"))
    rows = []
    for r in results:
        last = r.days[-1]
        engine = last.engine_realized + last.engine_unrealized
        wt = last.wt_realized + last.wt_unrealized
        known = last.known_realized + last.known_unrealized
        worst = _largest(abs(part) for day in r.days for part in _unexplained(day))
        rows.append((len(r.days), engine, wt, engine - wt, known, worst))
        print(line.format(r.symbol[-6:], *rows[-1]))
    *sums, worst = zip(*rows)
    print(line.format("total", *(sum(column) for column in sums), _largest(worst)))
    print(
        "\n  explained        caused by the limit_gap and settlement trips above"
        "\n  max_unexplained  largest on any single day; "
        "under 1 is tax rounding in WonderTrader"
    )


def _unexplained(day: DayPair) -> tuple[float, float]:
    """兩邊的差扣掉逐筆已經說明的，還剩多少：(已實現, 未實現)。"""
    return (
        day.engine_realized - day.wt_realized - day.known_realized,
        day.engine_unrealized - day.wt_unrealized - day.known_unrealized,
    )


def _largest(values: Iterable[float]) -> float:
    """有一天少了紀錄（nan）就是 nan，不能當作沒事。"""
    return max(values, key=lambda x: (math.isnan(x), x))


def _describe(trip: Trip | None) -> str:
    if trip is None:
        return "none"
    side = "long" if trip.side > 0 else "short"
    return (
        f"{side}  {trip.entry_dt:%Y-%m-%d %H:%M} {trip.entry_price:g}"
        f" -> {trip.exit_dt:%Y-%m-%d %H:%M} {trip.exit_price:g}"
        f"  {trip.reason}  gross {trip.gross_pnl:,.0f}"
    )


if __name__ == "__main__":
    PRODUCT = "TAIFEX.TX"
    CONTRACTS = []  # 例如 ["202611"]；空的是有資料的全部
    passed = [
        run_reconcile(PRODUCT, CONTRACTS, intraday=intraday)
        for intraday in (False, True)
    ]
    sys.exit(0 if all(passed) else 1)
