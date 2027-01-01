"""
換月表 `storage/reference/rollovers.json`：{"TAIFEX.TX": {換月日: {from, to}}}。

- 換月日是新合約使用的第一天
- 合約寫期交所的代號（TX202608），日期寫 "YYYYMMDD"；讀進來是 Symbol 與 date

這裡只有格式、讀取與規則，寫檔在 market_updater。
"""

import json
from datetime import date
from pathlib import Path
from typing import NamedTuple

from common.symbol import Symbol

ROLLOVERS_FILE = "rollovers.json"


class Rollover(NamedTuple):
    date: date  # 換月日：新合約使用的第一天
    from_symbol: Symbol
    to_symbol: Symbol


def parse_rollovers(product_key: str, raw: dict) -> list[Rollover]:
    """rollovers.json 的一個商品（例如 TAIFEX.TX）-> 照換月日排的 Rollover。"""
    exchange, product = product_key.split(".")

    def symbol(future_code: str) -> Symbol:
        return Symbol(exchange, product, future_code.removeprefix(product))

    return sorted(
        Rollover(
            date=date.fromisoformat(d),
            from_symbol=symbol(e["from"]),
            to_symbol=symbol(e["to"]),
        )
        for d, e in raw.items()
    )


def dump_rollovers(rollovers: list[Rollover]) -> dict:
    """parse_rollovers 的反向，照換月日排。"""
    return {
        r.date.strftime("%Y%m%d"): {
            "from": r.from_symbol.future_code,
            "to": r.to_symbol.future_code,
        }
        for r in sorted(rollovers)
    }


def read_rollovers(reference_path: Path) -> dict:
    """整份 rollovers.json；還沒有檔案回 {}。"""
    path = reference_path / ROLLOVERS_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


class RolloverSchedule:
    """一個期貨商品哪一天用哪個合約。還沒有換月就是空的。"""

    def __init__(self, rollovers: list[Rollover]) -> None:
        """`rollovers` 是 parse_rollovers 的結果；從檔案讀用 load。"""
        self.rollovers = sorted(rollovers)

    @classmethod
    def load(
        cls, reference_path: Path, exchange: str, product: str
    ) -> "RolloverSchedule":
        key = f"{exchange}.{product}"
        raw = read_rollovers(reference_path).get(key, {})
        return cls(parse_rollovers(key, raw))

    def contract_on(self, day: date) -> Symbol | None:
        """`day` 那個交易日用的合約，例如 TAIFEX.TX.202608。第一次換月之前是它換出去的合約；還沒有任何換月回 None。"""
        if not self.rollovers:
            return None
        symbol = self.rollovers[0].from_symbol
        for r in self.rollovers:
            if r.date > day:
                break
            symbol = r.to_symbol
        return symbol
