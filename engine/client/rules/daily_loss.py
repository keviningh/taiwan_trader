"""單日虧損上限。"""

from dataclasses import dataclass, field
from datetime import date

from engine.client.rules.rule import Rule
from engine.client.shared.restriction import Limit, Restriction
from engine.client.shared.situation import Situation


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
            raise ValueError(f"max_loss must be positive: {self.max_loss}")

    def limit(self, s: Situation) -> Restriction | None:
        if s.trading_date != self._date:
            self._date = s.trading_date
            self._start_equity = s.equity
            self._worst_loss = 0.0
        self._worst_loss = max(self._worst_loss, self._start_equity - s.equity)
        if self._worst_loss < self.max_loss:
            return None
        reason = (
            f"worst loss today {self._worst_loss:,.0f} exceeds {self.max_loss:,.0f}"
        )
        limit = Limit.FLATTEN if s.position else Limit.HALT
        return Restriction(limit, "daily_loss", reason)
