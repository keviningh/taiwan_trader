"""
收盤前平倉：離收盤夠近就只准減倉，再近一點就平倉。

不寫在策略的 `decide` 裡：K 收完才會問策略，而規則的時間點不一定有 K 收完。
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from engine.client.rules.rule import Rule
from engine.client.shared.restriction import Limit, Restriction
from engine.client.shared.situation import Situation

_TAG = "flat_before_close"


@dataclass(kw_only=True)
class FlatBeforeClose(Rule):
    """不留倉：`sections` 裡的每一節（products.json 的節名字，例如 day、night）收盤前都平倉，結算日照那天實際的收盤。"""

    no_new_within: timedelta  # 離收盤這麼近只准減倉
    flatten_within: timedelta  # 離收盤這麼近就平倉
    sections: frozenset[str]

    def __post_init__(self) -> None:
        if not timedelta(0) < self.flatten_within <= self.no_new_within:
            raise ValueError(f"must be 0 < flatten_within <= no_new_within: {self}")
        if not self.sections:
            raise ValueError("needs at least one section")

    def limit(self, s: Situation) -> Restriction | None:
        if s.section is None or s.section.name not in self.sections:
            return None
        left = s.section.closes_at - s.now
        if left <= self.flatten_within:
            return Restriction(Limit.FLATTEN, _TAG, "flatten before close")
        if left <= self.no_new_within:
            return Restriction(Limit.REDUCE_ONLY, _TAG, "no new position before close")
        return None

    def next_check(self, s: Situation) -> datetime | None:
        if s.section is None or s.section.name not in self.sections:
            return None
        close = s.section.closes_at
        times = (close - self.no_new_within, close - self.flatten_within)
        return min((t for t in times if t > s.now), default=None)
