"""
標的的代號 `<交易所>.<商品類別>.<商品名稱>`，整個專案共用（檔名、訊息、設定）：

    TAIFEX.TX.202608   台指期 8 月        TWSE.STK.2330   台積電
    TAIFEX.TX.HOT      台指連續合約        TWSE.ETF.0050   元大台灣50

前兩段決定規則（交易時段、跳動、稅、乘數，見 products.json），第三段是哪一檔。平常就用字串傳，要用到其中一段才 parse。
"""

from datetime import date
from typing import NamedTuple


class Symbol(NamedTuple):
    exchange: str
    product: str
    code: str  # 期貨是月份（202608）或 HOT，股票是代號（2330）

    @classmethod
    def parse(cls, text: str) -> "Symbol":
        parts = text.split(".")
        if len(parts) != 3 or not all(parts):
            raise ValueError(
                f"a symbol is EXCHANGE.PRODUCT.CODE like TAIFEX.TX.202608, got {text!r}"
            )
        return cls(*parts)

    def __str__(self) -> str:
        return ".".join(self)

    @property
    def product_key(self) -> str:
        """例如 TAIFEX.TX：products.json、rollovers.json、fee_plans.json 都用它查。"""
        return f"{self.exchange}.{self.product}"

    @property
    def future_month(self) -> date:
        """期貨的契約月份，用該月 1 號表示。不是月份的（HOT、股票）報錯。"""
        if len(self.code) != 6 or not self.code.isdigit():
            raise ValueError(f"{self} is not a future of a specific month")
        return date(int(self.code[:4]), int(self.code[4:]), 1)

    @property
    def future_code(self) -> str:
        """期交所自己的寫法，例如 TX202608：rollovers.json、instruments.json、WT 的檔案用。"""
        return f"{self.product}{self.future_month:%Y%m}"
