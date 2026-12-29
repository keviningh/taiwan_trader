"""
交易費用：手續費照帳戶的收費方案（storage/reference/fee_plans.json），稅照商品（products.json 的 tax_rates）。

只負責算一筆成交的手續費和稅。是不是當沖由帳戶判斷（要看平掉的是不是當天開的倉）。
成交金額 = 價格 × 乘數 × 數量。不四捨五入，也還沒有最低手續費。
"""

import json
from pathlib import Path
from typing import NamedTuple

from common.products import ProductSpec

FEE_PLANS_FILE = "fee_plans.json"


class Commission(NamedTuple):
    """手續費怎麼收。加一種收費方式（最低手續費、掛單吃單不同價）只改這裡。"""

    amount: float
    by_volume: bool  # True：`amount` 是元/口（期貨）；False：成交金額的比率（股票）

    @classmethod
    def parse(cls, raw: dict) -> "Commission":
        return cls(raw["commission"], raw["commission_by_volume"])

    def charge(self, price: float, qty: int, multiplier: float) -> float:
        if self.by_volume:
            return self.amount * abs(qty)
        return abs(qty) * price * multiplier * self.amount


class Fees:
    """一個商品在一個收費方案下的費用。"""

    def __init__(self, commission: Commission, spec: ProductSpec) -> None:
        self._commission = commission
        self._tax_rates = spec.tax_rates
        self._multiplier = spec.multiplier

    def commission(self, price: float, qty: int) -> float:
        return self._commission.charge(price, qty, self._multiplier)

    def tax(self, price: float, signed_qty: int, daytrade: bool) -> float:
        """`signed_qty` 買為正、賣為負；`daytrade` 只影響賣出的稅率。"""
        if signed_qty > 0:
            rate = self._tax_rates.buy
        elif daytrade:
            rate = self._tax_rates.sell_daytrade
        else:
            rate = self._tax_rates.sell
        return abs(signed_qty) * price * self._multiplier * rate


class FeePlans:
    """fee_plans.json 讀一次：收費方案（例如 TW_RETAIL）-> 商品（例如 TAIFEX.TX）-> 手續費。"""

    def __init__(self, data: dict) -> None:
        self._plans = {
            fee_plan: {key: Commission.parse(raw) for key, raw in products.items()}
            for fee_plan, products in data.items()
        }

    @classmethod
    def load(cls, reference_path: Path) -> "FeePlans":
        path = reference_path / FEE_PLANS_FILE
        return cls(json.loads(path.read_text(encoding="utf-8")))

    def fees(self, fee_plan: str, spec: ProductSpec) -> Fees:
        if fee_plan not in self._plans:
            raise KeyError(f"{FEE_PLANS_FILE} has no fee plan {fee_plan}")
        commissions = self._plans[fee_plan]
        if spec.key not in commissions:
            raise KeyError(f"{FEE_PLANS_FILE}: fee plan {fee_plan} has no {spec.key}")
        return Fees(commissions[spec.key], spec)
