"""
策略的交易規則：這支策略的習慣，跟著策略設定、可以沒有。策略本身不知道有它們，所以同一支策略可以換規則跑。

不寫在策略的 `decide` 裡：K 收完才會問策略，而規則的時間點不一定有 K 收完。
"""

from dataclasses import dataclass

from common.sessions import DatedSection
from engine.client.rules.rule import BeforeClose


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
