"""
規則的樣子。規則只判斷、不動手：說這一刻部位只能怎麼動，或不收哪一張單；撤單、平倉由 OMS 做。

規則分兩組，寫法一樣，差在誰決定：

    strategy_rules.py   策略的交易規則：這支策略的習慣，可以沒有
    risk_rules.py       風控：保護資金，策略不能關掉

兩組同時有限制時照最嚴的，所以風控只會更嚴，策略放寬不了。
"""

import copy
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import IntEnum
from typing import NamedTuple

from common.sessions import DatedSection
from engine.client.order_intent import OrderIntent
from engine.client.situation import Situation


class Limit(IntEnum):
    """部位這一刻只能怎麼動，數字大的比較嚴。"""

    REDUCE_ONLY = 1  # 只准減倉：開倉的單拿掉，減倉的口數不超過部位
    HALT = 2  # 停：撤掉在外的單、不送新單、不問策略；部位留著
    FLATTEN = 3  # 平倉：撤掉其他單，送市價平倉單


class Restriction(NamedTuple):
    """一條規則這一刻的限制。"""

    limit: Limit
    tag: str  # 平倉單帶的標記，交易明細看得出為什麼出場
    reason: str


class Rule:
    """一條規則。只覆寫用得到的方法。"""

    def limit(self, s: Situation) -> Restriction | None:
        """這一刻的限制，沒有是 None。同一刻可能問好幾次，答案要一樣。"""
        return None

    def refuse(
        self, order: OrderIntent, others: list[OrderIntent], s: Situation
    ) -> str:
        """不收這張新單或改單的理由，空字串是收。`others` 是其他在外的單，照最壞的內容。"""
        return ""

    def next_check(self, s: Situation) -> datetime | None:
        """不靠行情，下一次什麼時候要再看；一定晚於現在。"""
        return None


@dataclass(kw_only=True)
class BeforeClose(Rule):
    """離收盤多近就開始限制，結算日照那天實際的收盤。套用在哪幾節由子類別決定。"""

    no_new_within: timedelta  # 離收盤這麼近只准減倉
    flatten_within: timedelta  # 離收盤這麼近就平倉

    def __post_init__(self) -> None:
        if not timedelta(0) < self.flatten_within <= self.no_new_within:
            raise ValueError(f"must be 0 < flatten_within <= no_new_within: {self}")

    def limit(self, s: Situation) -> Restriction | None:
        if s.section is None or not self._applies(s.section):
            return None
        left = s.section.closes_at - s.now
        if left <= self.flatten_within:
            return Restriction(Limit.FLATTEN, self._tag, "flatten before close")
        if left <= self.no_new_within:
            return Restriction(
                Limit.REDUCE_ONLY, self._tag, "no new position before close"
            )
        return None

    def next_check(self, s: Situation) -> datetime | None:
        if s.section is None or not self._applies(s.section):
            return None
        close = s.section.closes_at
        times = (close - self.no_new_within, close - self.flatten_within)
        return min((t for t in times if t > s.now), default=None)

    _tag = ""

    def _applies(self, section: DatedSection) -> bool:
        raise NotImplementedError


class RuleSet:
    """一組規則，合起來回答。"""

    def __init__(self, rules: list[Rule]) -> None:
        self._rules = copy.deepcopy(rules)  # 規則有狀態，兩支策略不能共用同一個

    def strictest(self, s: Situation) -> Restriction | None:
        """最嚴的限制；一樣嚴取前面的。每一條都要問到，有的規則要靠每次看到的狀況累積。"""
        found = [r for rule in self._rules if (r := rule.limit(s)) is not None]
        return max(found, key=lambda r: r.limit, default=None)

    def refuse(
        self, order: OrderIntent, others: list[OrderIntent], s: Situation
    ) -> str:
        """第一個不收的理由，空字串是都收。"""
        reasons = (rule.refuse(order, others, s) for rule in self._rules)
        return next((r for r in reasons if r), "")

    def next_check(self, s: Situation) -> datetime | None:
        times = (rule.next_check(s) for rule in self._rules)
        return min((t for t in times if t is not None), default=None)
