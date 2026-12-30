"""
收盤前平倉：離收盤夠近就只准減倉，再近一點就平倉。

不寫在策略的 `decide` 裡：K 收完才會問策略，而規則的時間點不一定有 K 收完。
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from common.sessions import DatedSection
from engine.client.rules.rule import Rule
from engine.client.shared.restriction import Limit, Restriction
from engine.client.shared.situation import Situation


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


@dataclass(kw_only=True)
class FlatBeforeClose(BeforeClose):
    """不留倉：`sections` 裡的每一節（products.json 的節名字，例如 day、night）收盤前都平倉。"""

    sections: frozenset[str]

    _tag = "flat_before_close"

    def __post_init__(self) -> None:
        super().__post_init__()
        if not self.sections:
            raise ValueError("needs at least one section")

    def _applies(self, section: DatedSection) -> bool:
        return section.name in self.sections


@dataclass(kw_only=True)
class FlatAtExpiry(BeforeClose):
    """合約到期的那一節，收盤前一定平倉。組裝時自動加上。"""

    expires_at: datetime

    _tag = "flat_at_expiry"

    def _applies(self, section: DatedSection) -> bool:
        return section.closes_at == self.expires_at
