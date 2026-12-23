"""
策略帳戶（影子帳）：一支策略自己的部位、損益、費用，從它自己的成交回報算出來。決策與風控只讀它。

- 部位照合約分開，每個合約先進先出配對；反向成交先平最早的那一批，平完還有剩就是反手開新倉。
- 每一批記開倉的費用，平倉時照口數比例攤給那一趟，來回交易才有各自的費用。
- 費用用 `engine.fees`，跟券商的實際帳戶同一份算法；當沖看交易日。
- 現金 = 初始資金 + 已實現損益 − 手續費 − 稅；權益 = 現金 + 未實現損益。
"""

from datetime import date, datetime
from typing import NamedTuple

from engine.fees import Fees


class RoundTrip(NamedTuple):
    """一趟完整的來回。"""

    symbol: str
    qty: int  # 正多負空
    entry_dt: datetime
    entry_price: float
    exit_dt: datetime
    exit_price: float
    commission: float  # 開 + 平
    tax: float  # 開 + 平
    gross_pnl: float  # 沒扣費用
    entry_tag: str
    exit_tag: str
    entry_order_id: str
    exit_order_id: str

    @property
    def fee(self) -> float:
        return self.commission + self.tax


class _Lot(NamedTuple):
    qty: int  # 正多負空
    dt: datetime
    price: float
    trading_date: date
    commission: float  # 這一批還沒攤掉的開倉費用
    tax: float
    tag: str
    order_id: str


class StrategyAccount:
    def __init__(self, initial_capital: float, fees_of) -> None:
        """`fees_of(合約)` 給那個合約的 `Fees`。"""
        self.initial_capital = initial_capital
        self._fees_of = fees_of
        self._lots: dict[str, list[_Lot]] = {}
        self.realized = 0.0  # 毛損益
        self.commission = 0.0
        self.tax = 0.0
        self.trades: list[RoundTrip] = []

    @property
    def position(self) -> int:
        """所有合約加起來的部位。"""
        return sum(lot.qty for lots in self._lots.values() for lot in lots)

    @property
    def fee(self) -> float:
        return self.commission + self.tax

    @property
    def cash(self) -> float:
        return self.initial_capital + self.realized - self.fee

    def unrealized(self, marks: dict[str, float]) -> float:
        total = 0.0
        for symbol, lots in self._lots.items():
            mult = self._fees_of(symbol).multiplier
            total += sum((marks[symbol] - lot.price) * lot.qty * mult for lot in lots)
        return total

    def equity(self, marks: dict[str, float]) -> float:
        return self.cash + self.unrealized(marks)

    def apply_fill(
        self,
        dt: datetime,
        symbol: str,
        signed_qty: int,
        price: float,
        trading_date: date,
        tag: str,
        order_id: str,
    ) -> None:
        fees: Fees = self._fees_of(symbol)
        lots = self._lots.setdefault(symbol, [])
        remaining = signed_qty
        while lots and remaining and (lots[0].qty > 0) != (remaining > 0):
            lot = lots[0]
            matched = min(abs(lot.qty), abs(remaining))
            closed = matched if lot.qty > 0 else -matched  # 照這一批的方向
            ratio = matched / abs(lot.qty)
            entry_commission, entry_tax = lot.commission * ratio, lot.tax * ratio
            exit_commission = fees.commission(price, matched)
            daytrade = lot.trading_date == trading_date
            exit_tax = fees.tax(price, -closed, daytrade=daytrade)
            pnl = (price - lot.price) * closed * fees.multiplier
            self.trades.append(
                RoundTrip(
                    symbol, closed, lot.dt, lot.price, dt, price,
                    entry_commission + exit_commission, entry_tax + exit_tax, pnl,
                    lot.tag, tag, lot.order_id, order_id,
                )
            )  # fmt: skip
            self.realized += pnl
            self.commission += exit_commission
            self.tax += exit_tax
            if matched == abs(lot.qty):
                lots.pop(0)
            else:
                lots[0] = lot._replace(
                    qty=lot.qty - closed,
                    commission=lot.commission - entry_commission,
                    tax=lot.tax - entry_tax,
                )
            remaining += closed
        if remaining:
            commission = fees.commission(price, remaining)
            tax = fees.tax(price, remaining, daytrade=False)
            lots.append(
                _Lot(remaining, dt, price, trading_date, commission, tax, tag, order_id)
            )
            self.commission += commission
            self.tax += tax
        if not lots:
            del self._lots[symbol]
