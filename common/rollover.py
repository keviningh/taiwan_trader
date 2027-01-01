"""
換月排程 storage/reference/rollovers.json：{"TAIFEX.TX": {換月日: {from, to, price_date, old_settle, new_settle}}}。
- 換月日是新合約使用的第一天（market_updater 的 reference/rollover.py 從到期規則往前推）
- price_date 是換月日的前一個交易日（舊合約最後一天），兩個價格都是這天的結算價（到期合約用最後結算價）。抓不到就是 null，
  只影響係數，哪天用哪個合約不受影響
- 換月日之前的 bar 乘 new_settle / old_settle 接上新合約（往回累乘）

檔案裡的合約寫期交所的代號（TX202608），日期寫 "YYYYMMDD"；讀進來是 Symbol 與 date。
這裡只有格式、讀取與規則；寫檔、怎麼抓結算價在 market_updater（一份檔案一個寫入者）。
WT 不需要 hots.json：csv 模式直接讀已經復權好的 HOT csv（storage/csv/）。
"""

import json
from datetime import date
from functools import cached_property
from pathlib import Path
from typing import NamedTuple

from common.symbol import Symbol

ROLLOVERS_FILE = "rollovers.json"


class Rollover(NamedTuple):
    date: date  # 換月日：新合約使用的第一天
    from_symbol: Symbol
    to_symbol: Symbol
    price_date: date
    old_settle: float | None  # 還沒有結算價是 None
    new_settle: float | None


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
            price_date=date.fromisoformat(e["price_date"]),
            old_settle=e["old_settle"],
            new_settle=e["new_settle"],
        )
        for d, e in raw.items()
    )


def dump_rollovers(rollovers: list[Rollover]) -> dict:
    """parse_rollovers 的反向，照換月日排。"""
    return {
        r.date.strftime("%Y%m%d"): {
            "from": r.from_symbol.future_code,
            "to": r.to_symbol.future_code,
            "price_date": r.price_date.strftime("%Y%m%d"),
            "old_settle": r.old_settle,
            "new_settle": r.new_settle,
        }
        for r in sorted(rollovers)
    }


def read_rollovers(reference_path: Path) -> dict:
    """整份 rollovers.json；還沒有檔案回 {}。"""
    path = reference_path / ROLLOVERS_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


class RolloverSchedule:
    """
    一個期貨商品的換月排程與復權係數表。係數照 `through` 算：只算換月日 <= `through` 的
    （新合約還沒有資料的換月不算，否則整條會多乘一次）。`through` 由使用的人給：HOT csv 用 1 分 K 的最後一天，
    回測用日曆核對過的那天（1 分 K 也只建到那天）。還沒有換月就是空的，係數都是 1。
    """

    def __init__(self, rollovers: list[Rollover], through: date) -> None:
        """`rollovers` 是 parse_rollovers 的結果；從檔案讀用 load。"""
        self.rollovers = sorted(rollovers)
        self._through = through

    @classmethod
    def load(
        cls, reference_path: Path, exchange: str, product: str, through: date
    ) -> "RolloverSchedule":
        key = f"{exchange}.{product}"
        raw = read_rollovers(reference_path).get(key, {})
        return cls(parse_rollovers(key, raw), through)

    @cached_property
    def factors(self) -> list[tuple[date, float]]:
        """
        [(換月日, 係數), ...] 由小到大：換月日之前的交易日乘這個係數，最後一段是 1.0（真實價格）。
        要用到的換月缺結算價就報錯；只問哪天用哪個合約的人不會碰到。
        """
        factors, cum = [], 1.0
        for r in reversed(self.rollovers):
            if r.date > self._through:
                continue
            if r.old_settle is None or r.new_settle is None:
                raise ValueError(
                    f"no settlement prices for the rollover on {r.date} ({r.from_symbol} to {r.to_symbol})"
                )
            cum *= r.new_settle / r.old_settle
            factors.append((r.date, cum))
        return factors[::-1]

    def factor(self, day: date) -> float:
        """`day` 那個交易日的係數：第一個換月日 > day 的那一段；最後一次換月之後是 1.0。"""
        return next((f for switch, f in self.factors if day < switch), 1.0)

    def contract_on(self, day: date) -> Symbol | None:
        """
        `day` 那個交易日連續合約用的合約，例如 TAIFEX.TX.202608：最後一次換月日 <= day 的那個新合約，第一次換月之前是
        它換出去的合約（更早的日子沒有資料）。還沒有任何換月回 None。
        """
        if not self.rollovers:
            return None
        symbol = self.rollovers[0].from_symbol
        for r in self.rollovers:
            if r.date > day:
                break
            symbol = r.to_symbol
        return symbol
