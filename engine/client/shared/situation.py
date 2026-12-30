"""
這一刻的狀況：外面整理好，傳給 OMS 和規則。它們只看這份，不認得時鐘、行情、帳戶。
"""

from datetime import date, datetime
from typing import NamedTuple

from common.products import ProductSpec
from common.sessions import DatedSection


class Situation(NamedTuple):
    now: datetime
    trading_date: date
    section: DatedSection | None  # 現在開著的那一節；收盤之後到下一節開盤前是 None
    position: int  # 這支策略的部位，正多負空
    equity: float  # 這支策略的權益，照最新成交價
    price: float | None  # 最新成交價；還沒有成交過是 None
    spec: ProductSpec  # 商品規格：乘數、保證金

    @property
    def is_open(self) -> bool:
        """現在能不能送單。收盤那一刻就不行了，跟 Gateway 一樣。"""
        return self.section is not None and self.now < self.section.closes_at
