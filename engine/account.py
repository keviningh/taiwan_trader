"""
一個帳戶、一個合約的帳：部位、損益、費用，從成交回報和到期結算算出來。

- 先進先出配對；反向的成交先平最早的那一批，平完還有剩就是反手。
- 每一批記著開倉的費用，平倉時照口數比例攤給那一趟，每趟才有完整的費用。
- 現金 = 初始資金 + 已實現損益 − 手續費 − 稅；權益 = 現金 + 未實現損益。

只管現在的狀態；平掉的來回交出去，由外面記。`Client` 有一個，策略、OMS、規則看的都是它；模擬 Gateway 另外有一個，扮演券商的帳。
兩邊各自從成交記起，不能共用同一個物件：券商先成交，策略端晚一點才知道。
"""

from datetime import date, datetime
from typing import NamedTuple

from engine.messages.order.report import OrderFilled
from engine.reference.fees import Fees
from engine.reference.instrument import Instrument


class RoundTrip(NamedTuple):
    """一趟完整的來回。"""

    qty: int  # 正多負空
    entry_dt: datetime
    entry_price: float
    exit_dt: datetime
    exit_price: float
    gross_pnl: float  # 還沒扣費用
    commission: float  # 開倉加平倉
    tax: float  # 開倉加平倉
    entry_tag: str
    exit_tag: str
    entry_order_id: str
    exit_order_id: str


class _Lot(NamedTuple):
    """同一筆成交開的倉。"""

    qty: int  # 正多負空
    dt: datetime
    price: float
    trading_date: date
    commission: float  # 還沒攤掉的開倉費用
    tax: float
    tag: str
    order_id: str


class Account:
    def __init__(
        self, initial_capital: float, instrument: Instrument, fees: Fees
    ) -> None:
        self.initial_capital = initial_capital
        self._multiplier = instrument.spec.multiplier
        self._fees = fees
        self._lots: list[_Lot] = []  # 還沒平的，照開倉先後
        self.realized = 0.0  # 毛損益，還沒扣費用
        self.commission = 0.0
        self.tax = 0.0

    @property
    def position(self) -> int:
        """口數，正多負空。"""
        return sum(lot.qty for lot in self._lots)

    @property
    def cash(self) -> float:
        return self.initial_capital + self.realized - self.commission - self.tax

    def unrealized(self, price: float) -> float:
        points = sum((price - lot.price) * lot.qty for lot in self._lots)
        return points * self._multiplier

    def equity(self, price: float) -> float:
        return self.cash + self.unrealized(price)

    def apply_fill(
        self, fill: OrderFilled, trading_date: date, tag: str
    ) -> list[RoundTrip]:
        """記一筆成交，回傳這一筆平掉的來回。`tag` 是這張單的標記，成交回報沒有帶。"""
        round_trips = []
        remaining = fill.side * fill.qty  # 還沒配對的口數，帶方向
        while self._lots and remaining and self._lots[0].qty * remaining < 0:
            closed = self._close_oldest(
                remaining, fill.dt, fill.order_id, fill.price, trading_date, tag
            )
            round_trips.append(closed)
            remaining += closed.qty
        if remaining:
            self._open(remaining, fill, trading_date, tag)
        return round_trips

    def settle(self, dt: datetime, price: float, trading_date: date) -> list[RoundTrip]:
        """到期結算：剩下的部位全部用結算價結掉。費用跟平倉一樣算，沒有單號。"""
        round_trips = []
        while self._lots:
            qty = -self._lots[0].qty
            closed = self._close_oldest(
                qty,
                dt,
                order_id="",
                price=price,
                trading_date=trading_date,
                tag="settlement",
            )
            round_trips.append(closed)
        return round_trips

    def _open(self, qty: int, fill: OrderFilled, trading_date: date, tag: str) -> None:
        commission = self._fees.commission(fill.price, abs(qty))
        tax = self._fees.tax(fill.price, qty, daytrade=False)
        self._lots.append(
            _Lot(
                qty=qty,
                dt=fill.dt,
                price=fill.price,
                trading_date=trading_date,
                commission=commission,
                tax=tax,
                tag=tag,
                order_id=fill.order_id,
            )
        )
        self.commission += commission
        self.tax += tax

    def _close_oldest(
        self,
        remaining: int,
        dt: datetime,
        order_id: str,
        price: float,
        trading_date: date,
        tag: str,
    ) -> RoundTrip:
        """用 `price` 平最早的那一批，最多平 `remaining` 口。"""
        lot = self._lots[0]
        matched = min(abs(lot.qty), abs(remaining))
        qty = matched if lot.qty > 0 else -matched  # 方向照這一批
        ratio = matched / abs(lot.qty)
        entry_commission, entry_tax = lot.commission * ratio, lot.tax * ratio
        exit_commission = self._fees.commission(price, matched)
        daytrade = lot.trading_date == trading_date
        exit_tax = self._fees.tax(price, -qty, daytrade)
        gross_pnl = (price - lot.price) * qty * self._multiplier

        self.realized += gross_pnl
        self.commission += exit_commission
        self.tax += exit_tax
        if matched == abs(lot.qty):
            self._lots.pop(0)
        else:
            self._lots[0] = lot._replace(
                qty=lot.qty - qty,
                commission=lot.commission - entry_commission,
                tax=lot.tax - entry_tax,
            )
        return RoundTrip(
            qty=qty,
            entry_dt=lot.dt,
            entry_price=lot.price,
            exit_dt=dt,
            exit_price=price,
            gross_pnl=gross_pnl,
            commission=entry_commission + exit_commission,
            tax=entry_tax + exit_tax,
            entry_tag=lot.tag,
            exit_tag=tag,
            entry_order_id=lot.order_id,
            exit_order_id=order_id,
        )
