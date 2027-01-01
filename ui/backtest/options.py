"""
跑回測可以選什麼：策略、風控照 `trading/` 的對照表，商品看 `storage/` 有哪些資料檔。

用 dataclass：FastAPI 會連裡面的一起轉成 JSON。
"""

import json
from dataclasses import dataclass
from datetime import date
from typing import Any

from risk_plans import RISK_PLANS
from runners.backtest import REFERENCE, STORAGE, find_spec
from strategies.registry import STRATEGIES

from common.symbol import Symbol
from engine import BarReader, TickReader


@dataclass(frozen=True)
class Param:
    """一個可以改的參數。"""

    name: str
    default: Any
    type: str  # int、float、str、bool：網頁分不出 1 和 1.0，另外寫


@dataclass(frozen=True)
class SymbolChoice:
    symbol: str
    is_whole: bool  # 整個商品，每個合約接著跑，例如 TAIFEX.TX
    # 成交從哪讀（m1、d、tick）-> 有資料的第一個和最後一個交易日，沒有資料的不列
    days: dict[str, tuple[date, date]]


@dataclass(frozen=True)
class Options:
    strategies: dict[str, list[Param]]
    risk_plans: dict[str, dict[str, list[Param]]]  # 代稱 -> 規則名字 -> 參數
    fee_plans: list[str]
    symbols: list[SymbolChoice]


def read_options() -> Options:
    fee_plans = json.loads((REFERENCE / "fee_plans.json").read_text(encoding="utf-8"))
    return Options(
        strategies={name: _params(entry.params) for name, entry in STRATEGIES.items()},
        risk_plans={
            name: {rule.__name__: _params(values) for rule, values in rules.items()}
            for name, rules in RISK_PLANS.items()
        },
        fee_plans=list(fee_plans),
        symbols=_list_symbols(),
    )


def _params(defaults: dict[str, Any]) -> list[Param]:
    return [Param(name, x, type(x).__name__) for name, x in defaults.items()]


def _list_symbols() -> list[SymbolChoice]:
    """有資料的每個合約、每檔股票，期貨再加上整個商品。連續合約（HOT）不能跑，不列。"""
    bars, ticks = STORAGE / "csv", STORAGE / "bin" / "ticks"
    readers = {
        "m1": BarReader(bars, "m1"),
        "d": BarReader(bars, "d"),
        "tick": TickReader(ticks),
    }
    names = {path.stem.rpartition("_")[0] for path in bars.glob("*.csv")}
    names |= {path.name for path in ticks.glob("*") if path.is_dir()}

    days: dict[str, dict[str, tuple[date, date]]] = {}
    for name in names:
        if name.count(".") != 2 or name.endswith(".HOT"):
            continue
        found = {source: reader.days(name) for source, reader in readers.items()}
        days[name] = {source: (d[0], d[-1]) for source, d in found.items() if d}
        product = Symbol.parse(name).product_key
        if find_spec(name).expiry_rule:  # 期貨
            whole = days.setdefault(product, {})
            for source, (first, last) in days[name].items():
                start, end = whole.get(source, (first, last))
                whole[source] = min(start, first), max(end, last)
    return [
        SymbolChoice(name, is_whole=name.count(".") == 1, days=found)
        for name, found in sorted(days.items())
        if found
    ]
