"""
模擬 Gateway 的實際帳戶：一個帳戶、多個合約，扮演券商那邊的帳。實盤沒有它，數字由券商給。
策略端另外有自己的帳（策略帳戶），兩份各寫各的，才能互相核對。

- 部位：每個合約先進先出配對，平完還有剩就是反手。
- 現金 = 初始資金 + 已實現損益 − 手續費 − 稅；權益 = 現金 + 未實現損益（照最新成交價）。
- 已用保證金 = 每個合約的 |口數| × 每口原始保證金。
"""

from datetime import date, datetime
from typing import NamedTuple

from engine.messages.report import AccountSnapshot, OrderFilled, Position
from engine.reference.fees import Fees
from engine.reference.instrument import Instrument


class _Lot(NamedTuple):
    """同一筆成交開的倉。"""

    qty: int  # 正多負空
    price: float
    trading_date: date


class SimAccount:
    def __init__(
        self,
        name: str,
        initial_capital: float,
        instruments: list[Instrument],
        fees: dict[str, Fees],
    ) -> None:
        """`fees`：合約代號 -> 這個帳戶的收費方案下，那個合約的費用。"""
        self.name = name
        self._initial_capital = initial_capital
        self._specs = {i.symbol: i.spec for i in instruments}
        self._fees = fees
        self._lots: dict[str, list[_Lot]] = {}  # 合約 -> 還沒平的，照開倉先後
        self._realized = 0.0  # 毛損益，還沒扣費用
        self._commission = 0.0
        self._tax = 0.0

    @property
    def cash(self) -> float:
        return self._initial_capital + self._realized - self._commission - self._tax

    def apply_fill(self, fill: OrderFilled, trading_date: date) -> None:
        fees = self._fees[fill.symbol]
        multiplier = self._specs[fill.symbol].multiplier
        lots = self._lots.setdefault(fill.symbol, [])
        remaining = fill.side * fill.qty  # 還沒配對的口數，帶方向
        while lots and remaining and (lots[0].qty > 0) != (remaining > 0):
            lot = lots[0]
            matched = min(abs(lot.qty), abs(remaining))
            closed = matched if lot.qty > 0 else -matched  # 方向照這一批
            self._realized += (fill.price - lot.price) * closed * multiplier
            daytrade = lot.trading_date == trading_date
            self._tax += fees.tax(fill.price, -closed, daytrade)
            if matched == abs(lot.qty):
                lots.pop(0)
            else:
                lots[0] = lot._replace(qty=lot.qty - closed)
            remaining += closed
        if remaining:
            lots.append(_Lot(remaining, fill.price, trading_date))
            self._tax += fees.tax(fill.price, remaining, daytrade=False)
        if not lots:
            del self._lots[fill.symbol]
        self._commission += fees.commission(fill.price, fill.qty)

    def snapshot(self, dt: datetime, last_prices: dict[str, float]) -> AccountSnapshot:
        """`last_prices`：合約 -> 最新成交價。有部位的合約一定成交過，所以一定有。"""
        positions = []
        unrealized = margin_used = 0.0
        for symbol, lots in sorted(self._lots.items()):
            spec = self._specs[symbol]
            qty = sum(lot.qty for lot in lots)
            positions.append(Position(symbol, qty))
            margin_used += abs(qty) * (spec.initial_margin or 0.0)  # 股票沒有保證金
            unrealized += sum(
                (last_prices[symbol] - lot.price) * lot.qty * spec.multiplier
                for lot in lots
            )
        equity = self.cash + unrealized
        return AccountSnapshot(
            dt=dt,
            account=self.name,
            positions=tuple(positions),
            cash=self.cash,
            equity=equity,
            margin_used=margin_used,
            margin_available=equity - margin_used,
        )
