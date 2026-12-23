"""
交易費用：手續費照券商的方案（storage/reference/brokers.json），稅照商品（products.json 的 `taxes`）。
券商的實際帳戶與之後策略端的影子帳共用。

只負責算：一筆成交的手續費、稅。是不是當沖由帳戶判斷（要看平掉的是不是當天開的倉）。
不四捨五入、沒有最低手續費。
"""

import json
from pathlib import Path
from typing import NamedTuple

from common.products import Product, ProductCatalog, Tax

BROKERS_FILE = "brokers.json"


class Commission(NamedTuple):
    amount: float
    by_volume: bool  # True：`amount` 是元/口（期貨）；False：成交金額的比率（股票）


class Fees(NamedTuple):
    """一個商品在一個方案下的費用。成交金額 = 價格 × 乘數 × 口數。"""

    commission_terms: Commission
    tax_rates: Tax
    multiplier: float

    def commission(self, price: float, qty: int) -> float:
        terms = self.commission_terms
        if terms.by_volume:
            return terms.amount * abs(qty)
        return abs(qty) * price * self.multiplier * terms.amount

    def tax(self, price: float, signed_qty: int, daytrade: bool) -> float:
        """`signed_qty` 正是買、負是賣；`daytrade` 只影響賣出的稅率。"""
        if signed_qty > 0:
            rate = self.tax_rates.buy
        elif daytrade:
            rate = self.tax_rates.sell_daytrade
        else:
            rate = self.tax_rates.sell
        return abs(signed_qty) * price * self.multiplier * rate


class FeePlans:
    """brokers.json：方案（例如 TW_RETAIL）-> 商品（例如 TAIFEX.TX）-> 手續費。"""

    def __init__(self, data: dict) -> None:
        self._plans = {
            plan: {
                key: Commission(e["commission"], e["commission_by_volume"])
                for key, e in products.items()
            }
            for plan, products in data.items()
        }

    @classmethod
    def load(cls, reference_path: Path) -> "FeePlans":
        path = reference_path / BROKERS_FILE
        return cls(json.loads(path.read_text(encoding="utf-8")))

    def fees(self, plan: str, catalog: ProductCatalog, product: Product) -> Fees:
        if plan not in self._plans:
            raise KeyError(f"{BROKERS_FILE} 沒有方案 {plan}")
        commissions = self._plans[plan]
        if product.key not in commissions:
            raise KeyError(f"{BROKERS_FILE} 的 {plan} 沒有 {product.key}")
        return Fees(
            commissions[product.key], catalog.tax_of(product), product.multiplier
        )
