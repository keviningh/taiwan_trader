"""
實際帳戶：券商收到交易所的成交就更新，以它為準。一個帳戶可以有多個合約。

- 部位：每個合約照先進先出配對。反向成交先平最早的那一批，平完還有剩就是反手開新倉。
- 現金 = 初始資金 + 已實現損益 − 手續費 − 稅（股票買進不扣買進的金額）。
- 權益 = 現金 + 未實現損益（照每個合約的評價價；還沒有評價價的合約算 0）。
- 已用保證金 = 每個期貨合約的 |口數| × 每口原始保證金；股票是 0。可用保證金 = 權益 − 已用保證金。
- 當沖：平掉的那一批跟這筆成交在同一個交易日。
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import NamedTuple

from engine.fees import Fees
from engine.messages.order import Side
from engine.messages.report import AccountSnapshot, Position


@dataclass(frozen=True)
class AccountSpec:
    name: str
    initial_capital: float
    fee_plan: str  # brokers.json 的方案，例如 TW_RETAIL


class Terms(NamedTuple):
    """一個合約在這個帳戶的條件。"""

    fees: Fees
    initial_margin: float  # 每口原始保證金；股票是 0


class FillRecord(NamedTuple):
    """成交紀錄：券商的算數。"""

    dt: datetime
    symbol: str
    order_id: str  # 客戶的單號
    side: Side
    price: float
    qty: int
    commission: float
    tax: float


class _Lot(NamedTuple):
    qty: int  # 正多負空
    price: float
    trading_date: date


class Account:
    def __init__(self, spec: AccountSpec, terms_of: Callable[[str], Terms]) -> None:
        self.spec = spec
        self._terms_of = terms_of
        self._lots: dict[str, list[_Lot]] = {}  # 合約 -> 還沒平的，照開倉先後
        self._realized = 0.0
        self._commission = 0.0
        self._tax = 0.0
        self.fills: list[FillRecord] = []

    def apply_fill(
        self,
        dt: datetime,
        symbol: str,
        order_id: str,
        side: Side,
        price: float,
        qty: int,
        trading_date: date,
    ) -> None:
        terms = self._terms_of(symbol)
        fees, mult = terms.fees, terms.fees.multiplier
        lots = self._lots.setdefault(symbol, [])
        remaining = side * qty  # 還沒配對的口數，帶號
        tax = 0.0
        while lots and remaining and (lots[0].qty > 0) != (remaining > 0):
            lot = lots[0]
            matched = min(abs(lot.qty), abs(remaining))
            closed = matched if lot.qty > 0 else -matched  # 照這一批的方向
            self._realized += (price - lot.price) * closed * mult
            tax += fees.tax(price, -closed, daytrade=lot.trading_date == trading_date)
            if matched == abs(lot.qty):
                lots.pop(0)
            else:
                lots[0] = lot._replace(qty=lot.qty - closed)
            remaining += closed
        if remaining:
            lots.append(_Lot(remaining, price, trading_date))
            tax += fees.tax(price, remaining, daytrade=False)
        if not lots:
            del self._lots[symbol]

        commission = fees.commission(price, qty)
        self._commission += commission
        self._tax += tax
        self.fills.append(
            FillRecord(dt, symbol, order_id, side, price, qty, commission, tax)
        )

    def position(self, symbol: str) -> int:
        return sum(lot.qty for lot in self._lots.get(symbol, ()))

    @property
    def cash(self) -> float:
        return self.spec.initial_capital + self._realized - self._commission - self._tax

    def snapshot(self, dt: datetime, marks: dict[str, float]) -> AccountSnapshot:
        """`marks` 是各合約的評價價（券商看到的最後一筆成交）。"""
        unrealized = margin = 0.0
        positions = []
        for symbol in sorted(self._lots):
            terms = self._terms_of(symbol)
            lots = self._lots[symbol]
            qty = sum(lot.qty for lot in lots)
            positions.append(Position(symbol, qty))
            margin += abs(qty) * terms.initial_margin
            if (mark := marks.get(symbol)) is not None:
                mult = terms.fees.multiplier
                unrealized += sum((mark - lot.price) * lot.qty * mult for lot in lots)
        equity = self.cash + unrealized
        return AccountSnapshot(
            dt=dt,
            account=self.spec.name,
            positions=tuple(positions),
            cash=self.cash,
            equity=equity,
            margin_used=margin,
            margin_available=equity - margin,
        )
