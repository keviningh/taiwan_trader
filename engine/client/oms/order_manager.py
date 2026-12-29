"""
委託管理（OMS）：策略想要的單 → 照規則的限制改寫 → 跟在外的單比對 → 要送、要改、要撤的單。

不認得時鐘、匯流排、行情、帳戶：狀況由外面傳進來，要送的東西放在回傳值裡，要晚一點再看的用 `next_check` 說。
撤單和平倉只寫在這裡，策略的規則和風控都只給限制，所以不會重複平倉。

條件單還沒觸發時（`ARMED`）就在自己的程式裡，改和撤馬上生效，下面說的等待都跟它無關。
改單、撤單還沒有結果時，策略的新要求先留著（`_held`），等回報到了再做；策略又講一次就整份換掉。
"""

import itertools
from dataclasses import replace
from datetime import datetime, timedelta
from typing import NamedTuple

from engine.client.oms.parent_order import OrderStatus, ParentOrder
from engine.client.rules.rule import RuleSet
from engine.client.shared.action import Action, Cancel, Replace, Submit, Triggered
from engine.client.shared.order_intent import (
    ConditionalOrder,
    Cross,
    LimitOrder,
    MarketOrder,
    OrderIntent,
    PriceTouch,
    only_reduces,
)
from engine.client.shared.restriction import Limit, Restriction
from engine.client.shared.situation import Situation
from engine.messages.order.order import Side
from engine.messages.order.report import (
    OrderCanceled,
    OrderCancelRejected,
    OrderFilled,
    OrderRejected,
    OrderReport,
)
from engine.reference.instrument import Instrument

# 平倉單沒成、撤單被拒，隔多久再試；馬上試會停不下來
_RETRY_AFTER = timedelta(seconds=1)
_STUCK_AFTER = 3  # 同一節平倉單連續幾張一口都沒成交就通知人
_STUCK_RETRY_AFTER = timedelta(seconds=10)  # 通知之後還是被拒，改成隔這麼久


class Blocked(NamedTuple):
    """沒有送出的單。"""

    dt: datetime
    order: OrderIntent
    reason: str


class Stuck(NamedTuple):
    """平倉單連續沒有成交，要通知人。只通知一次，之後還是會繼續試。"""

    dt: datetime
    reason: str


Output = Action | Blocked | Stuck


class OrderManager:
    def __init__(
        self,
        instrument: Instrument,
        strategy_rules: RuleSet,
        risk_rules: RuleSet,
    ) -> None:
        self._instrument = instrument
        self._rule_sets = (strategy_rules, risk_rules)  # 一樣嚴時，策略的規則在前
        self._numbers = itertools.count(1)
        self._open: dict[str, ParentOrder] = {}  # 還沒結束的，照送出先後
        self._unwanted: set[str] = set()  # 不要了、還沒結束的單號：撤單被拒就再撤
        # 留著的要求：槽位 -> 單。因為有請求還在路上，現在不能送的
        self._held: dict[tuple, OrderIntent] = {}
        self._held_position = 0  # 留著的要求是看著哪個部位講的
        self._cancel_retries: dict[str, datetime] = {}  # 撤單被拒的單 -> 什麼時候再撤
        # 平倉單
        self._flat_id = ""  # 最近一張的單號
        self._flat_retry_at: datetime | None = None
        self._flat_failures = 0  # 連續幾張被拒、或一口都沒成交就被取消
        self._flat_section: datetime | None = None  # 上面兩個是哪一節的（開盤時間）

    # ---- 外面呼叫的 ----

    def declare(self, orders: list[OrderIntent], s: Situation) -> list[Output]:
        """策略這一刻想要在外面的單，整份重講：沒講到的撤掉。"""
        self._held = {}  # 之前留著的由這一份取代
        orders = [self._aligned(o) for o in orders]
        if len({self._slot(o) for o in orders}) != len(orders):
            raise ValueError(f"only one order per type and side: {orders}")
        if not s.is_open:
            return [Blocked(s.now, o, "market is closed") for o in orders]
        declared = {self._slot(o): o for o in orders}
        for w in self._open.values():  # 部位可能跟送出時不同了，照現在的重新認
            order = declared.get(self._slot(w.order))
            w.is_exit = order is not None and only_reduces(order, s.position)
        return self._apply(orders, s)

    def on_report(self, report: OrderReport, s: Situation) -> list[Output]:
        """收到回報。`s` 的部位要已經算進這次成交。"""
        out = self._update(report, s)
        return out + self.review(s)

    def on_triggered(self, triggered: Triggered) -> list[Output]:
        """條件單碰到價格了：記下來，把放出來的那張送出去。"""
        self._open[triggered.order_id].trigger(triggered.order)
        return [Submit(triggered.order_id, triggered.order)]

    def review(self, s: Situation) -> list[Output]:
        """
        狀況變了（成交、時間到、開收盤）：拿在外的單當意圖再走一次，限制才會隨時生效。
        收盤時一定要叫：待觸發的條件單在這裡撤掉，其他掛著的由 Gateway 回報失效。
        """
        if not s.is_open:
            self._held = {}  # 不留到下一節
            return [self._cancel_armed(w) for w in self._all_armed()]
        if s.section.opens_at != self._flat_section:
            self._flat_section = s.section.opens_at
            self._flat_retry_at, self._flat_failures = None, 0
        for order_id, at in list(self._cancel_retries.items()):
            if at <= s.now:
                del self._cancel_retries[order_id]
                if order_id in self._open:
                    self._open[order_id].cancel_failed()
        self._update_held(s.position)
        intent = {}
        for w in self._open.values():
            if w.id in self._unwanted or w.status is OrderStatus.PENDING_CANCEL:
                continue
            order = w.target
            if w.is_exit:
                order = self._exit_for(order, s.position)
                if order is None:
                    continue  # 沒有部位可以出了：不放進意圖就會被撤掉
            intent[self._slot(order)] = order
        intent |= self._held  # 比較新的要求蓋過去；還不能送的，比對時會再留著
        self._held = {}
        return self._apply(list(intent.values()), s)

    def restriction(self, s: Situation) -> Restriction | None:
        """這一刻最嚴的限制。是停（`HALT`）的話，外面就不問策略。"""
        found = [r for rules in self._rule_sets if (r := rules.strictest(s))]
        return max(found, key=lambda r: r.limit, default=None)

    def next_check(self, s: Situation) -> datetime | None:
        """不靠行情和回報，什麼時候要再叫一次 `review`。"""
        times = [rules.next_check(s) for rules in self._rule_sets]
        times += [self._flat_retry_at, *self._cancel_retries.values()]
        return min((t for t in times if t is not None and t > s.now), default=None)

    # ---- 回報 ----

    def _update(self, report: OrderReport, s: Situation) -> list[Output]:
        w = self._open.get(report.order_id)
        if w is None:
            return []  # 已經結束的單，例如先成交了、撤單後到被拒
        was_replacing = w.status is OrderStatus.PENDING_REPLACE
        w.apply(report)
        if not w.is_open:
            del self._open[w.id]
            if (
                was_replacing
                and w.id not in self._unwanted
                and not isinstance(report, OrderFilled)
            ):
                # 改單還在路上，單就先結束了：新的內容留著重送
                self._held.setdefault(self._slot(w.target), w.target)
            self._unwanted.discard(w.id)
        if isinstance(report, OrderCancelRejected):
            self._cancel_retries[w.id] = s.now + _RETRY_AFTER
        if w.id != self._flat_id:
            return []

        if isinstance(report, OrderFilled):
            self._flat_failures = 0
            return []
        if isinstance(report, OrderCanceled):  # 市價單沒有對手，剩下的被取消
            why = "canceled, no counterparty"
        elif isinstance(report, OrderRejected):
            why = f"rejected: {report.reason}"
        else:
            return []
        if not w.is_partially_filled:
            self._flat_failures += 1
        # 被取消的維持原本的間隔，對手隨時會回來；一直被拒的，再試多半還是一樣
        slow = isinstance(report, OrderRejected) and self._flat_failures >= _STUCK_AFTER
        self._flat_retry_at = s.now + (_STUCK_RETRY_AFTER if slow else _RETRY_AFTER)
        if self._flat_failures == _STUCK_AFTER:
            reason = f"{self._flat_failures} flattening orders in a row not filled, last one {why}"
            return [Stuck(s.now, reason)]
        return []

    # ---- 留著的要求 ----

    def _hold(self, order: OrderIntent, position: int) -> None:
        self._held[self._slot(order)] = order
        self._held_position = position

    def _is_waiting(self) -> bool:
        """還有改單、撤單沒有結果，或不要的單還沒結束。"""
        return bool(self._unwanted) or any(w.is_changing for w in self._open.values())

    def _update_held(self, position: int) -> None:
        """
        等的期間成交了、部位變了：開倉和反手是照舊部位算的，作廢，等策略重講；出場單留著，口數縮到現在的部位，
        不然部位會沒有保護。
        """
        if position == self._held_position:
            return
        exits = {
            slot: self._exit_for(order, position)
            for slot, order in self._held.items()
            if only_reduces(order, self._held_position)
        }
        self._held = {slot: order for slot, order in exits.items() if order is not None}
        self._held_position = position

    def _exit_for(self, order: OrderIntent, position: int) -> OrderIntent | None:
        """出場單照現在的部位該是什麼：口數不超過部位；沒有部位可以出了是 None。"""
        if not only_reduces(order.capped(1), position):
            return None
        return order.capped(abs(position))

    # ---- 照限制改寫意圖 ----

    def _apply(self, intent: list[OrderIntent], s: Situation) -> list[Output]:
        restriction = self.restriction(s)
        if restriction is None:
            return self._dispatch(intent, s)
        if restriction.limit is Limit.FLATTEN:
            kept, dropped = self._flatten(intent, restriction.tag, s)
        elif restriction.limit is Limit.HALT:
            kept, dropped = [], intent
        else:
            kept, dropped = self._reduce_only(intent, s.position)
        blocked = [Blocked(s.now, o, restriction.reason) for o in dropped]
        out = self._dispatch(kept, s)
        if restriction.limit is Limit.FLATTEN:
            for r in out:
                if isinstance(r, Submit):  # 平倉時的新單只會是平倉單
                    self._flat_id = r.order_id
        return blocked + out

    def _reduce_only(
        self, intent: list[OrderIntent], position: int
    ) -> tuple[list[OrderIntent], list[OrderIntent]]:
        """
        只留減倉的單，每張各自不超過部位，停損和停利才會都留著。其中一張成交後，另一張會跟著部位縮小。
        回傳（留下的, 拿掉的）。
        """
        kept, dropped = [], []
        for order in intent:
            exit_order = self._exit_for(order, position)
            if exit_order is None:
                dropped.append(order)
            else:
                kept.append(exit_order)
        return kept, dropped

    def _flatten(
        self, intent: list[OrderIntent], tag: str, s: Situation
    ) -> tuple[list[OrderIntent], list[OrderIntent]]:
        """
        先撤、後平：還有別的單在外面就只撤不平。它們可能在路上成交，平倉單一起送會變成反向開倉。
        回傳（改寫後的意圖, 拿掉的）。
        """
        flat = self._open.get(self._flat_id)
        if flat is not None:  # 平倉單還在外面：留著它
            return [flat.target], [o for o in intent if o != flat.target]
        waiting = self._flat_retry_at is not None and s.now < self._flat_retry_at
        # 待觸發的條件單馬上就撤掉，不用等
        others = len(self._open) > len(self._all_armed())
        if others or not s.position or waiting:
            return [], intent
        side = Side.SELL if s.position > 0 else Side.BUY
        # 超過一張單的上限就先送到上限，成交後再送下一張
        order = MarketOrder(side, abs(s.position), tag)
        max_qty = self._max_qty(order, s)
        return [order if max_qty is None else order.capped(max_qty)], intent

    # ---- 跟在外的單比對 ----

    def _dispatch(self, intent: list[OrderIntent], s: Situation) -> list[Output]:
        """
        同一個槽位：沒有在外的 → 新單；內容不同 → 改單；內容相同 → 不動。在外而沒被宣告的 → 撤單。

        先撤、後送：還有不要的單沒結束，新單就留著，一起送會重複成交；改單照送，它只有一張。
        條件單觸發後放出去的是市價單，馬上就會有結果：策略還要它就不動，改了價也不管。
        這張單自己有請求在路上，或因為別的請求在路上才過不了規則，也先留著。
        """
        blocked: list[Output] = []
        cancels: list[Output] = []
        replaces: list[Output] = []
        news: list[Output] = []
        leftover = {self._slot(w.order): w for w in self._open.values()}
        to_replace: list[tuple[ParentOrder, OrderIntent]] = []
        to_open: list[OrderIntent] = []
        for order in intent:
            slot = self._slot(order)
            w = leftover.get(slot)
            if w is None:
                to_open.append(order)
                continue
            if w.can_amend and self._needs_new_order(w, order):
                to_open.append(order)  # 舊的留在 leftover 裡，會被撤掉
                continue
            del leftover[slot]
            self._unwanted.discard(w.id)
            if w.status is OrderStatus.PENDING_CANCEL:
                self._hold(order, s.position)  # 又要它了：看撤單的結果再決定
            elif w.target == order or isinstance(w.triggered, MarketOrder):
                continue
            elif w.is_armed or w.can_amend:
                to_replace.append((w, order))
            else:
                self._hold(order, s.position)

        for w in leftover.values():
            if w.is_armed:
                cancels.append(self._cancel_armed(w))
                continue
            if w.can_amend:
                w.request_cancel()
                cancels.append(Cancel(w.id))
            self._unwanted.add(w.id)

        for w, order in to_replace:
            if why := self._refuse(order, s, replacing=w):
                blocked += self._block_or_hold(order, why, s)
                continue
            if w.is_armed:
                w.amend(order)
            else:
                order = replace(order, qty=w.order.qty)  # 口數是原本的，不是剩下的
                w.request_replace(order)
            replaces.append(Replace(w.id, order))

        for order in to_open:
            if self._unwanted:
                self._hold(order, s.position)
                continue
            if why := self._refuse(order, s, replacing=None):
                blocked += self._block_or_hold(order, why, s)
                continue
            order_id = str(next(self._numbers))
            is_exit = only_reduces(order, s.position)
            w = ParentOrder(order_id, order, is_exit=is_exit)
            self._open[w.id] = w
            news.append(Submit(w.id, order))
        return blocked + cancels + replaces + news

    def _all_armed(self) -> list[ParentOrder]:
        return [w for w in self._open.values() if w.is_armed]

    def _cancel_armed(self, w: ParentOrder) -> Cancel:
        """撤掉待觸發的條件單：馬上就結束，不會有回報。"""
        del self._open[w.id]
        return Cancel(w.id)

    def _block_or_hold(
        self, order: OrderIntent, why: str, s: Situation
    ) -> list[Output]:
        """過不了規則：還有請求在路上就留著，有結果再判斷一次；都沒有就是真的擋下。"""
        if self._is_waiting():
            self._hold(order, s.position)
            return []
        return [Blocked(s.now, order, why)]

    @staticmethod
    def _needs_new_order(w: ParentOrder, order: OrderIntent) -> bool:
        """
        不能改單，要撤掉重送。市價、限價只能改價；條件單放出去的限價單還掛著時，策略改了內容也要重來。
        """
        if isinstance(order, ConditionalOrder):
            return isinstance(w.triggered, LimitOrder) and order != w.remaining
        return order.qty != w.remaining.qty

    def _refuse(
        self, order: OrderIntent, s: Situation, replacing: ParentOrder | None
    ) -> str:
        """不送這張新單或改單的理由，空字串是可以送。"""
        for o in order.may_send:
            max_qty = self._max_qty(o, s)
            if max_qty is not None and o.qty > max_qty:
                return f"order qty {o.qty} exceeds the limit {max_qty}"
        others = [w.worst_case for w in self._open.values() if w is not replacing]
        reasons = (rules.refuse(order, others, s) for rules in self._rule_sets)
        return next((r for r in reasons if r), "")

    def _max_qty(self, order: MarketOrder | LimitOrder, s: Situation) -> int | None:
        """這種單這一節一張最多多少，None 是不限。"""
        limits = self._instrument.spec.max_order_qty
        if limits is None:
            return None
        of_section = limits[s.section.name]
        return of_section.market if isinstance(order, MarketOrder) else of_section.limit

    # ---- 看單的內容 ----

    @staticmethod
    def _slot(order: OrderIntent) -> tuple:
        """
        槽位：比對時用來認「同一張」。市價、限價是種類加方向；條件單是每一腳的條件加方向，
        所以同一個方向的停損和停利是兩張。
        """
        if not isinstance(order, ConditionalOrder):
            return type(order), order.side
        return tuple(
            (
                type(g.when),
                g.when.cross if isinstance(g.when, PriceTouch) else None,
                g.order.side,
            )
            for g in order.legs
        )

    def _aligned(self, order: OrderIntent) -> OrderIntent:
        """
        價格貼到跳動網格上，取對自己不利的那邊：限價買往下、賣往上；往上碰的觸發價往上、往下碰的往下。
        """
        snap = self._instrument.spec.tick_sizes.snap
        if isinstance(order, MarketOrder):
            return order
        if isinstance(order, LimitOrder):
            return replace(order, price=snap(order.price, up=order.side is Side.SELL))

        legs = []
        for leg in order.legs:
            when = leg.when
            if isinstance(when, PriceTouch):
                up = when.cross is Cross.UP
                when = replace(when, trigger=snap(when.trigger, up=up))
            legs.append(replace(leg, when=when, order=self._aligned(leg.order)))
        return replace(order, legs=tuple(legs))
