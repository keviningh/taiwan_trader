"""
規則的樣子。規則只判斷、不動手：說這一刻部位只能怎麼動，或不收哪一張單；撤單、平倉由 OMS 做。

這裡只有共用的，每一條規則照內容放在旁邊的檔。使用時分兩組，差在誰決定，不是看類別：

    策略的交易規則   這支策略的習慣，寫在 `Strategy.rules`，可以沒有
    風控             保護資金，策略不能關掉

兩組同時有限制時照最嚴的，所以風控只會更嚴，策略放寬不了。
"""

import copy
from collections.abc import Sequence
from datetime import datetime

from engine.client.shared.order_intent import OrderIntent
from engine.client.shared.restriction import Restriction
from engine.client.shared.situation import Situation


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


class RuleSet:
    """一組規則，合起來回答。"""

    def __init__(self, rules: Sequence[Rule]) -> None:
        self._rules = copy.deepcopy(rules)  # 規則有狀態，兩次執行不能共用同一個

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
