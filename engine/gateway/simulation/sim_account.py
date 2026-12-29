"""
模擬 Gateway 的實際帳戶：一個帳戶、一個合約，扮演券商那邊的帳。實盤沒有它，數字由券商給。
策略端另外有自己的帳（`ClientAccount`），兩份各寫各的，才能互相核對。

- 部位：先進先出配對，平完還有剩就是反手。
- 現金 = 初始資金 + 已實現損益 − 手續費 − 稅；權益 = 現金 + 未實現損益（照最新成交價）。
- 已用保證金 = |口數| × 每口原始保證金。
"""

from datetime import date, datetime
from typing import NamedTuple

from engine.messages.account import AccountSnapshot, Position
from engine.messages.order.report import OrderFilled
from engine.reference.fees import Fees
from engine.reference.instrument import Instrument


class _Lot(NamedTuple):
    """同一筆成交開的倉。"""

    qty: int  # 正多負空
    price: float
    trading_date: date


class SimAccount:
    def __init__(
        self, name: str, initial_capital: float, instrument: Instrument, fees: Fees
    ) -> None:
        self.name = name
        self._initial_capital = initial_capital
        self._symbol = instrument.symbol
        self._spec = instrument.spec
        self._fees = fees
        self._lots: list[_Lot] = []  # 還沒平的，照開倉先後
        self._realized = 0.0  # 毛損益，還沒扣費用
        self._commission = 0.0
        self._tax = 0.0

    @property
    def cash(self) -> float:
        return self._initial_capital + self._realized - self._commission - self._tax

    def apply_fill(self, fill: OrderFilled, trading_date: date) -> None:
        lots = self._lots
        remaining = fill.side * fill.qty  # 還沒配對的口數，帶方向
        while lots and remaining and (lots[0].qty > 0) != (remaining > 0):
            lot = lots[0]
            matched = min(abs(lot.qty), abs(remaining))
            closed = matched if lot.qty > 0 else -matched  # 方向照這一批
            self._realized += (fill.price - lot.price) * closed * self._spec.multiplier
            daytrade = lot.trading_date == trading_date
            self._tax += self._fees.tax(fill.price, -closed, daytrade)
            if matched == abs(lot.qty):
                lots.pop(0)
            else:
                lots[0] = lot._replace(qty=lot.qty - closed)
            remaining += closed
        if remaining:
            lots.append(_Lot(remaining, fill.price, trading_date))
            self._tax += self._fees.tax(fill.price, remaining, daytrade=False)
        self._commission += self._fees.commission(fill.price, fill.qty)

    def snapshot(self, dt: datetime, last_price: float | None) -> AccountSnapshot:
        """`last_price` 是最新成交價，還沒有成交過是 None；有部位就一定成交過。"""
        qty = sum(lot.qty for lot in self._lots)
        unrealized = sum(
            (last_price - lot.price) * lot.qty * self._spec.multiplier
            for lot in self._lots
        )
        equity = self.cash + unrealized
        # 股票沒有保證金
        margin_used = float(abs(qty) * (self._spec.initial_margin or 0))
        return AccountSnapshot(
            dt=dt,
            account=self.name,
            positions=(Position(self._symbol, qty),) if qty else (),
            cash=self.cash,
            equity=equity,
            margin_used=margin_used,
            margin_available=equity - margin_used,
        )
