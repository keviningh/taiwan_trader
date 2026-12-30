"""
部位能開多大：數量的上限、槓桿、保證金夠不夠。收新單時都看最壞情況：現有部位加上在外的單全部成交。
"""

from dataclasses import dataclass

from engine.client.rules.rule import Rule
from engine.client.shared.order_intent import OrderIntent, only_reduces
from engine.client.shared.restriction import Limit, Restriction
from engine.client.shared.situation import Situation


@dataclass(kw_only=True)
class MaxPosition(Rule):
    """部位上限，看最壞情況：現有部位加上在外的單全部成交。減倉的單照收。"""

    max_position: int

    def __post_init__(self) -> None:
        if self.max_position <= 0:
            raise ValueError(f"max_position must be positive: {self.max_position}")

    def refuse(
        self, order: OrderIntent, others: list[OrderIntent], s: Situation
    ) -> str:
        worst = _worst_position(order, others, s.position)
        if worst is not None and worst > self.max_position:
            return f"worst-case position {worst} exceeds the limit {self.max_position}"
        return ""


@dataclass(kw_only=True)
class MaxLeverage(Rule):
    """
    槓桿上限：部位市值不能超過權益的幾倍，照最新成交價算。股票設 1，就是買的金額不能超過手上的錢。
    只擋新單，減倉的單照收；價格變動讓槓桿變高時不處理。
    """

    max_leverage: float

    def __post_init__(self) -> None:
        if self.max_leverage <= 0:
            raise ValueError(f"max_leverage must be positive: {self.max_leverage}")

    def refuse(
        self, order: OrderIntent, others: list[OrderIntent], s: Situation
    ) -> str:
        worst = _worst_position(order, others, s.position)
        if worst is None:
            return ""
        if s.price is None:
            return "no trade yet, the position cannot be valued"
        value = worst * s.price * s.spec.multiplier
        if value > self.max_leverage * s.equity:
            return f"worst-case position {worst} is worth {value:,.0f}, over {self.max_leverage:g}x the equity {s.equity:,.0f}"
        return ""


@dataclass(kw_only=True)
class MarginRule(Rule):
    """
    保證金的自我紀律，門檻要比券商的代沖銷線嚴。風險指標 = 權益 ÷（口數 × 每口原始保證金）。

    空手時權益連一口都開不了就停：空手的權益不會變，之後也不可能再交易。
    只有期貨能用：每口原始保證金從商品規格拿，股票沒有。
    """

    no_new_below: float  # 風險指標低於這個：只准減倉，新單也不收（1.0 = 100%）
    flatten_below: float  # 風險指標低於這個：平倉

    def __post_init__(self) -> None:
        if not 0 < self.flatten_below < self.no_new_below:
            raise ValueError(f"must be 0 < flatten_below < no_new_below: {self}")

    def limit(self, s: Situation) -> Restriction | None:
        level = self._level(abs(s.position) or 1, s)
        if s.position == 0:
            if level < self.no_new_below:
                reason = f"flat, margin level with one contract {level:.1%} is below {self.no_new_below:.1%}, halt"
                return Restriction(Limit.HALT, "margin", reason)
            return None
        if level < self.flatten_below:
            reason = (
                f"margin level {level:.1%} is below {self.flatten_below:.1%}, flatten"
            )
            return Restriction(Limit.FLATTEN, "margin", reason)
        if level < self.no_new_below:
            reason = f"margin level {level:.1%} is below {self.no_new_below:.1%}, no new position"
            return Restriction(Limit.REDUCE_ONLY, "margin", reason)
        return None

    def refuse(
        self, order: OrderIntent, others: list[OrderIntent], s: Situation
    ) -> str:
        if only_reduces(order, s.position):  # 保證金越不夠，越不能擋停損
            return ""
        worst = _worst_position(order, others, s.position)
        if worst is None:
            return ""
        level = self._level(worst, s)
        if level < self.no_new_below:
            return f"margin level at worst-case position {worst} is {level:.1%}, below {self.no_new_below:.1%}"
        return ""

    @staticmethod
    def _level(qty: int, s: Situation) -> float:
        return s.equity / (qty * s.spec.initial_margin)


def _worst_position(
    order: OrderIntent, others: list[OrderIntent], position: int
) -> int | None:
    """
    加上這張單之後最壞的部位（口數，不帶方向）；沒有比不加更糟就是 None。

    最壞是其他在外的單裡同方向的全部成交；二擇一只會成交一腳，每張取同方向最大的那一腳。
    """
    worst = None
    for o in order.may_send:
        base = position + o.side * sum(
            max((x.qty for x in w.may_send if x.side is o.side), default=0)
            for w in others
        )
        after = abs(base + o.signed_qty)
        if after > abs(base):
            worst = max(worst or 0, after)
    return worst
