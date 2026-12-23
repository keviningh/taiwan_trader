"""
OMS：一支策略的委託。策略宣告想要的單，OMS 跟在外的單比對，算出新單、改單、撤單送給券商；
只照券商的回報改自己那份。

- 比對照槽位（`orders.slot`）：槽位空著 → 新單；內容不同 → 改單；在外、沒被宣告 → 撤單；有請求在路上的先不動。
- 送出前：價格對齊網格；連續代號換成現在的合約（新單才換，改單、撤單用那張單原本的合約）。
- 先撤、後送：還有沒被宣告的單在外，新單先扣著，等它們都結束才送；扣著的期間有成交就作廢，等策略重講。
- 每收到一個回報就再看一次：扣著的新單該放就放，當時撤不了的單改得動了就撤。
- 風控：宣告與在外的單先照這一刻的限制改寫（收盤前只准減倉、平倉），新單、改單送出前再過事前檢查。
  限制開始的時刻（`on_time`）也照樣改寫在外的單，不等策略決策。
"""

import itertools
from collections.abc import Callable
from datetime import datetime
from enum import Enum

from typing import NamedTuple

from common.products import TickTable
from engine.client.orders import aligned, capped, market_order, may_send, slot
from engine.client.risk import Limit, RiskManager
from engine.clock import Clock
from engine.messages.order import Order, Side
from engine.messages.report import (
    OrderAccepted,
    OrderCanceled,
    OrderCancelRejected,
    OrderExpired,
    OrderFilled,
    OrderRejected,
    OrderReplaced,
    OrderReplaceRejected,
    Report,
)
from engine.messages.request import CancelOrder, NewOrder, ReplaceOrder, Request


class OrderStatus(Enum):
    """FIX `OrdStatus` 的子集。改單確認後回到原本的狀態，所以沒有 REPLACED。"""

    PENDING_NEW = "pending_new"
    PENDING_REPLACE = "pending_replace"
    PENDING_CANCEL = "pending_cancel"
    NEW = "new"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELED = "canceled"
    REJECTED = "rejected"
    EXPIRED = "expired"


S = OrderStatus
_TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    S.PENDING_NEW: frozenset({S.NEW, S.REJECTED}),
    S.NEW: frozenset(
        {S.PENDING_REPLACE, S.PENDING_CANCEL, S.PARTIALLY_FILLED, S.FILLED, S.EXPIRED}
    ),
    S.PARTIALLY_FILLED: frozenset(
        {S.PENDING_REPLACE, S.PENDING_CANCEL, S.PARTIALLY_FILLED, S.FILLED, S.EXPIRED}
    ),
    # 請求在路上時，交易所那張仍然有效：可能先成交、先失效
    S.PENDING_CANCEL: frozenset({S.CANCELED, S.FILLED, S.EXPIRED}),
    S.PENDING_REPLACE: frozenset({S.NEW, S.PARTIALLY_FILLED, S.FILLED, S.EXPIRED}),
}  # 不在表裡的都是終態

_AMENDABLE = frozenset({S.NEW, S.PARTIALLY_FILLED})
_OPEN = _AMENDABLE | {S.PENDING_NEW, S.PENDING_CANCEL, S.PENDING_REPLACE}


class ClientOrder:
    """策略端手上的一張委託：單的內容加上單號、合約、狀態。改單不換單號，`versions` 留下每一版。"""

    def __init__(self, order_id: str, symbol: str, order: Order, dt: datetime) -> None:
        self.id = order_id
        self.symbol = symbol
        self.order = order  # 券商確認過、目前生效的內容
        self.versions = [order]
        self.status = S.PENDING_NEW
        self.filled_qty = 0
        self.created_dt = dt
        self.reject_reason = ""
        self._pending: Order | None = None  # 改單要換成的內容
        self._resume: OrderStatus | None = None  # 改單確認後回到的狀態

    @property
    def is_open(self) -> bool:
        return self.status in _OPEN

    @property
    def can_amend(self) -> bool:
        """已確認、沒有請求在路上。"""
        return self.status in _AMENDABLE

    def transition(self, to: OrderStatus) -> None:
        if to not in _TRANSITIONS.get(self.status, frozenset()):
            raise ValueError(f"委託 {self.id} 不能從 {self.status.name} 轉到 {to.name}")
        self.status = to

    def request_cancel(self) -> None:
        self.transition(S.PENDING_CANCEL)

    def request_replace(self, order: Order) -> None:
        self._pending, self._resume = order, self.status
        self.transition(S.PENDING_REPLACE)

    def acknowledge(self) -> None:
        """在路上的請求被確認。已經不在路上（例如先成交了）就不動。"""
        if self.status is S.PENDING_NEW:
            self.transition(S.NEW)
        elif self.status is S.PENDING_CANCEL:
            self.transition(S.CANCELED)
        elif self.status is S.PENDING_REPLACE:
            self.order = self._pending
            self.versions.append(self._pending)
            self.transition(self._resume)
            self._pending = self._resume = None

    def reject(self, reason: str) -> None:
        """新單被拒 → REJECTED；改單被拒 → 原內容、原狀態。"""
        self.reject_reason = reason
        if self.status is S.PENDING_NEW:
            self.transition(S.REJECTED)
        elif self.status is S.PENDING_REPLACE:
            self.transition(self._resume)
            self._pending = self._resume = None

    def fill(self, qty: int, leaves_qty: int) -> None:
        """全部成交 → FILLED。部分成交時有請求在路上就維持在路上，確認後回到部分成交。"""
        self.filled_qty += qty
        if not leaves_qty:
            self.transition(S.FILLED)
        elif self.status is S.PENDING_REPLACE:
            self._resume = S.PARTIALLY_FILLED
        elif self.status is not S.PENDING_CANCEL:
            self.transition(S.PARTIALLY_FILLED)

    def __repr__(self) -> str:
        return f"ClientOrder({self.id} {self.symbol} {self.status.name} {self.order})"


class Blocked(NamedTuple):
    """風控擋下、沒有送出的單。"""

    dt: datetime
    order: Order
    reason: str


class _AwaitingNew:
    """先撤、後送時扣著的新單。"""

    def __init__(self) -> None:
        self.clear()

    def hold(self, orders: list[Order], cancels: set[str], watched: set[str]) -> None:
        self.orders, self.cancels, self._watched = orders, cancels, watched

    def release(self, orders: dict[str, ClientOrder]) -> list[Order]:
        """要等的單都結束了就交出來；期間有任何一張成交就作廢。還在等就是空的。"""
        if not self.orders or any(orders[i].is_open for i in self.cancels):
            return []
        filled = any(orders[i].filled_qty for i in self._watched)
        held = self.orders
        self.clear()
        return [] if filled else held

    def clear(self) -> None:
        self.orders: list[Order] = []
        self.cancels: set[str] = set()
        self._watched: set[str] = set()


class OrderManager:
    def __init__(
        self,
        id_prefix: str,
        account: str,
        clock: Clock,
        send: Callable[[Request], None],
        contract: Callable[[], str | None],
        section: Callable[[], tuple[str, datetime] | None],
        position: Callable[[], int],
        ticks_of: Callable[[str], TickTable],
        risk: RiskManager,
    ) -> None:
        """
        `id_prefix` 讓同一個帳戶的多支策略單號不撞；`send` 把請求送給券商。`contract()` 是策略的商品現在的合約，
        `section()` 是最近開盤的那一節（名字, 收盤時間），`position()` 是策略帳戶的部位。
        """
        self._account = account
        self._clock = clock
        self._send = send
        self._contract = contract
        self._section = section
        self._position = position
        self._ticks_of = ticks_of
        self._risk = risk
        self._ids = (f"{id_prefix}{n}" for n in itertools.count(1))
        self.orders: dict[str, ClientOrder] = {}  # 送出過的每一張，照建立順序
        self.open_orders: list[ClientOrder] = []
        self.blocked: list[Blocked] = []
        self._awaiting = _AwaitingNew()

    def reconcile(self, declared: list[Order], now: datetime) -> None:
        """策略的宣告 → 要送的請求。"""
        symbol = self._contract()
        if symbol is None:
            raise ValueError("還不知道現在的合約，不能下單")
        ticks = self._ticks_of(symbol)
        declared = [aligned(o, ticks) for o in declared]
        self._awaiting.clear()  # 策略重講了，之前扣著的作廢
        self._dispatch(self._restrict(declared, now), now)

    def on_report(self, r: Report) -> None:
        w = self.orders[r.order_id]
        if w.is_open:
            self._update(w, r)
        self._follow_up(self._clock.now())

    def on_time(self) -> None:
        """風控的限制開始的時刻：照限制改寫在外的單。"""
        self._follow_up(self._clock.now())

    def _update(self, w: ClientOrder, r: Report) -> None:
        if isinstance(r, (OrderAccepted, OrderCanceled, OrderReplaced)):
            w.acknowledge()
        elif isinstance(r, (OrderRejected, OrderReplaceRejected)):
            w.reject(r.reason)
        elif isinstance(r, OrderFilled):
            w.fill(r.qty, r.leaves_qty)
        elif isinstance(r, OrderExpired):
            w.transition(S.EXPIRED)
        elif isinstance(r, OrderCancelRejected):  # 單還在外卻撤不掉：兩邊對不上
            raise RuntimeError(
                f"委託 {w.id} 撤單被拒，但策略端認為它是 {w.status.name}：{r.reason}"
            )

    def _follow_up(self, now: datetime) -> None:
        """拿在外的單當意圖再比一次：扣著的新單該放就放，當時撤不了的單改得動了就撤。"""
        amendable = [w for w in self.open_orders if w.can_amend]
        current = [w.order for w in amendable]
        waiting = self._awaiting.cancels
        intent = [w.order for w in amendable if w.id not in waiting]
        intent += self._awaiting.release(self.orders)
        intent = self._restrict(intent, now)
        if intent != current:
            self._dispatch(intent, now)

    def _restrict(self, declared: list[Order], now: datetime) -> list[Order]:
        """照風控這一刻的限制改寫意圖，拿掉的記進 `blocked`。"""
        r = self._risk.restriction(now, self._section())
        if r is None:
            return declared
        if r.limit is Limit.FLATTEN:
            kept, dropped = self._flatten(declared, r.tag)
        else:
            kept, dropped = self._reduce_only(declared)
        self.blocked += [Blocked(now, o, r.reason) for o in dropped]
        return kept

    def _reduce_only(self, declared: list[Order]) -> tuple[list[Order], list[Order]]:
        """
        只留減倉的單，照宣告順序累計，口數加總不超過部位 —— 兩張各自減倉的單都成交也會反向開倉。
        二擇一只會成交一腳，取最大的那一腳。
        """
        position = self._position()
        kept, dropped = [], []
        remaining = abs(position)
        for o in declared:
            reduces = all(s.signed_qty * position < 0 for s in may_send(o))
            if not (reduces and remaining):
                dropped.append(o)
                continue
            o = capped(o, remaining)
            kept.append(o)
            remaining -= max(s.qty for s in may_send(o))
        return kept, dropped

    def _flatten(
        self, declared: list[Order], tag: str
    ) -> tuple[list[Order], list[Order]]:
        """
        先撤、後平：還有其他在外的單（含請求在路上的）就只撤不平 —— 它們可能在路上成交，平倉單一起送會反向開倉。
        都有結果了才照當下的部位送一張市價平倉單。
        """
        position = self._position()
        flat = None
        if position:
            side = Side.SELL if position > 0 else Side.BUY
            flat = market_order(side, abs(position), tag)
        working = [w for w in self.open_orders if w.is_open and w.order != flat]
        if flat is None or working:
            return [], declared
        return [flat], [o for o in declared if o != flat]

    def _dispatch(self, intent: list[Order], now: datetime) -> None:
        open_orders = [w for w in self.open_orders if w.is_open]
        occupied = {
            slot(w.order): w for w in open_orders
        }  # 含還沒回報的新單，否則會重複開單

        to_open, requests = [], []
        for order in intent:
            w = occupied.pop(slot(order), None)
            if w is None:
                to_open.append(order)
            elif w.can_amend and w.order != order:
                others = [x.order for x in open_orders if x is not w]
                if self._allows(order, others, now):
                    w.request_replace(order)
                    requests.append(
                        ReplaceOrder(now, w.id, self._account, w.symbol, order)
                    )

        cancels = []
        for w in occupied.values():
            if w.can_amend:
                w.request_cancel()
                cancels.append(CancelOrder(now, w.id, self._account, w.symbol))

        news = []
        if to_open and occupied:  # 先撤、後送
            self._awaiting.hold(
                to_open,
                cancels={w.id for w in occupied.values()},
                watched={w.id for w in open_orders},
            )
        else:
            symbol = self._contract()
            for order in to_open:
                if not self._allows(order, [x.order for x in open_orders], now):
                    continue
                w = ClientOrder(next(self._ids), symbol, order, now)
                self.orders[w.id] = w
                open_orders.append(w)
                news.append(NewOrder(now, w.id, self._account, symbol, order))

        self.open_orders = open_orders
        for req in cancels + requests + news:
            self._send(req)

    def _allows(self, order: Order, others: list[Order], now: datetime) -> bool:
        """事前檢查；擋下的記進 `blocked`。"""
        reason = self._risk.check(order, others, self._position())
        if reason:
            self.blocked.append(Blocked(now, order, reason))
            return False
        return True
