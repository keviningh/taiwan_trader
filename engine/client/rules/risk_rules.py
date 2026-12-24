"""
風控：保護資金，不管是哪支策略，策略不能關掉。
"""

from dataclasses import dataclass, field
from datetime import date, datetime

from common.sessions import DatedSection
from engine.client.order import Order, only_reduces
from engine.client.rules.rule import BeforeClose, Limit, Restriction, Rule
from engine.client.situation import Situation


@dataclass(kw_only=True)
class FlatAtExpiry(BeforeClose):
    """合約到期的那一節，收盤前一定平倉。組裝時自動加上。"""

    expires_at: datetime

    _tag = "flat_at_expiry"

    def _applies(self, section: DatedSection) -> bool:
        return section.closes_at == self.expires_at


@dataclass(kw_only=True)
class MaxPosition(Rule):
    """部位上限，看最壞情況：現有部位加上在外的單全部成交。減倉的單照收。"""

    max_position: int

    def __post_init__(self) -> None:
        if self.max_position <= 0:
            raise ValueError(f"部位上限要為正：{self.max_position}")

    def refuse(self, order: Order, others: list[Order], s: Situation) -> str:
        worst = _worst_position(order, others, s.position)
        if worst is not None and worst > self.max_position:
            return f"最壞部位 {worst} 超過上限 {self.max_position}"
        return ""


@dataclass(kw_only=True)
class MarginRule(Rule):
    """
    保證金的自我紀律，門檻要比券商的代沖銷線嚴。風險指標 = 權益 ÷（口數 × 每口原始保證金）。

    空手時權益連一口都開不了就停：空手的權益不會變，之後也不可能再交易。
    """

    per_contract: float  # 每口原始保證金
    no_new_below: float  # 風險指標低於這個：只准減倉，新單也不收（1.0 = 100%）
    flatten_below: float  # 風險指標低於這個：平倉

    def __post_init__(self) -> None:
        if self.per_contract <= 0:
            raise ValueError(f"每口保證金要為正：{self.per_contract}")
        if not 0 < self.flatten_below < self.no_new_below:
            raise ValueError(f"要 0 < flatten_below < no_new_below：{self}")

    def limit(self, s: Situation) -> Restriction | None:
        level = self._level(s.equity, abs(s.position) or 1)
        if s.position == 0:
            if level < self.no_new_below:
                reason = f"空手、開一口的風險指標 {level:.1%} 低於 {self.no_new_below:.1%}，停"
                return Restriction(Limit.HALT, "margin", reason)
            return None
        if level < self.flatten_below:
            reason = f"風險指標 {level:.1%} 低於 {self.flatten_below:.1%}，平倉"
            return Restriction(Limit.FLATTEN, "margin", reason)
        if level < self.no_new_below:
            reason = f"風險指標 {level:.1%} 低於 {self.no_new_below:.1%}，不開新倉"
            return Restriction(Limit.REDUCE_ONLY, "margin", reason)
        return None

    def refuse(self, order: Order, others: list[Order], s: Situation) -> str:
        if only_reduces(order, s.position):  # 保證金越不夠，越不能擋停損
            return ""
        worst = _worst_position(order, others, s.position)
        if worst is None:
            return ""
        level = self._level(s.equity, worst)
        if level < self.no_new_below:
            return f"最壞部位 {worst} 口時風險指標 {level:.1%} 低於 {self.no_new_below:.1%}"
        return ""

    def _level(self, equity: float, qty: int) -> float:
        return equity / (qty * self.per_contract)


@dataclass(kw_only=True)
class DailyLossLimit(Rule):
    """
    一個交易日最多賠多少元，虧損從那天第一次看到的權益算起。超過一次，那天就結束：有部位就平倉，空手就停，
    換交易日才解除。平倉後虧損可能回到線內，不記住的話會平完又進場。
    """

    max_loss: float
    _date: date | None = field(default=None, init=False)
    _start_equity: float = field(default=0.0, init=False)
    _worst_loss: float = field(default=0.0, init=False)  # 那天到目前最大的虧損

    def __post_init__(self) -> None:
        if self.max_loss <= 0:
            raise ValueError(f"單日虧損上限要為正：{self.max_loss}")

    def limit(self, s: Situation) -> Restriction | None:
        if s.trading_date != self._date:
            self._date = s.trading_date
            self._start_equity = s.equity
            self._worst_loss = 0.0
        self._worst_loss = max(self._worst_loss, self._start_equity - s.equity)
        if self._worst_loss < self.max_loss:
            return None
        reason = f"今天虧損最多 {self._worst_loss:,.0f}，超過 {self.max_loss:,.0f}"
        limit = Limit.FLATTEN if s.position else Limit.HALT
        return Restriction(limit, "daily_loss", reason)


def _worst_position(order: Order, others: list[Order], position: int) -> int | None:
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
