"""
簿：交易所掛著的單，照合約分開放，同一個合約照接單的先後。只管放、拿、改，收不收由交易所決定。
"""

from typing import NamedTuple

from engine.messages.order import ExchangeOrder

Key = tuple[str, str]  # (帳戶, 單號)


class Resting(NamedTuple):
    account: str
    order_id: str
    symbol: str
    order: ExchangeOrder

    @property
    def key(self) -> Key:
        return self.account, self.order_id


class Book:
    def __init__(self) -> None:
        self._by_symbol: dict[str, dict[Key, Resting]] = {}
        self._symbol_of: dict[Key, str] = {}

    def get(self, key: Key) -> Resting | None:
        symbol = self._symbol_of.get(key)
        return None if symbol is None else self._by_symbol[symbol][key]

    def add(self, r: Resting) -> None:
        self._by_symbol.setdefault(r.symbol, {})[r.key] = r
        self._symbol_of[r.key] = r.symbol

    def remove(self, key: Key) -> Resting:
        symbol = self._symbol_of.pop(key)
        return self._by_symbol[symbol].pop(key)

    def replace(self, key: Key, order: ExchangeOrder) -> None:
        """換掉單的內容，先後不變。"""
        orders = self._by_symbol[self._symbol_of[key]]
        orders[key] = orders[key]._replace(order=order)

    def on(self, symbol: str) -> list[Resting]:
        """這個合約掛著的單，照接單的先後。"""
        return list(self._by_symbol.get(symbol, {}).values())
