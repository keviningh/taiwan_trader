"""
委託管理（OMS）：策略想要的單 → 照規則的限制改寫 → 跟在外的單比對 → 要送、要改、要撤的單。

不認得時鐘、匯流排、行情、帳戶：狀況由外面傳進來，要送的東西放在回傳值裡，要晚一點再看的用 `next_check` 說。
該不該有哪張單只在這裡決定，策略的規則和風控都只給限制，所以不會重複平倉。一張單怎麼做完（分批、重試）是執行器的事。

條件單還沒觸發時（`UNTRIGGERED`）就在自己的程式裡，改和撤馬上生效，下面說的等待都跟它無關。
改單、撤單還沒有結果時，策略的新要求先留著（`_held`），等回報到了再做；策略又講一次就整份換掉。
預約單也留在 `_held`，開盤那次 `review` 才當成一般的單送出，規則照那時候的狀況檢查。
"""

import itertools
from dataclasses import replace
from datetime import datetime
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
    ReservedOrder,
    only_reduces,
)
from engine.client.shared.restriction import (
    Limit,
    Restriction,
    RestrictionChange,
)
from engine.client.shared.situation import Situation
from engine.messages.order.order import Side
from engine.messages.order.report import OrderFilled, OrderReport
from engine.reference.instrument import Instrument


class Blocked(NamedTuple):
    """沒有送出的單。"""

    dt: datetime
    order: OrderIntent
    reason: str


class OmsResult(NamedTuple):
    """OMS 交出來的。"""

    actions: list[Action]  # 要做的，照順序；給條件單和執行器
    blocked: list[Blocked]  # 擋下的，拿去記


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
        self._unwanted: set[str] = set()  # 不要了、還沒結束的單號
        # 留著的要求：槽位 -> 單。現在不能送的：還有請求在路上，或是預約單
        self._held: dict[tuple, OrderIntent] = {}
        self._held_position = 0  # 留著的要求是看著哪個部位講的
        self._flat_id = ""  # 最近一張平倉單的單號
        self._last_risk: Restriction | None = None  # 上次 `risk_change` 看到的限制

    # ---- 外面呼叫的 ----

    def declare(self, orders: list[OrderIntent], s: Situation) -> OmsResult:
        """策略這一刻想要在外面的單，整份重講：沒講到的撤掉。收盤後只收預約單，盤中不收。"""
        self._held = {}  # 之前留著的由這一份取代
        orders = [self._aligned(o) for o in orders]
        if len({self._slot(o) for o in orders}) != len(orders):
            raise ValueError(f"only one order per type and side: {orders}")
        reserved = [o for o in orders if isinstance(o, ReservedOrder)]
        orders = [o for o in orders if not isinstance(o, ReservedOrder)]
        if not s.is_open:
            for order in reserved:
                self._hold(order, s.position)
            blocked = [Blocked(s.now, o, "market is closed") for o in orders]
            return OmsResult(actions=[], blocked=blocked)
        reason = "reserved orders are only accepted after the close"
        blocked = [Blocked(s.now, o, reason) for o in reserved]
        declared = {self._slot(o): o for o in orders}
        for parent in self._open.values():  # 部位可能跟送出時不同了，照現在的重新認
            order = declared.get(self._slot(parent.order))
            parent.is_exit = order is not None and only_reduces(order, s.position)
        result = self._apply(orders, s)
        return OmsResult(result.actions, blocked + result.blocked)

    def on_report(self, report: OrderReport, s: Situation) -> OmsResult:
        """收到回報。`s` 的部位要已經算進這次成交。"""
        self._update(report)
        return self.review(s)

    def on_triggered(self, triggered: Triggered) -> OmsResult:
        """條件單碰到價格了：記下來，把放出來的那張送出去。"""
        self._open[triggered.order_id].trigger(triggered.order)
        submit = Submit(
            triggered.order_id,
            triggered.order,
            keep_trying=False,
            trigger_price=triggered.trigger_price,
        )
        return OmsResult(actions=[submit], blocked=[])

    def review(self, s: Situation) -> OmsResult:
        """
        狀況變了（成交、時間到、開收盤）：拿在外的單當意圖再走一次，限制才會隨時生效。
        收盤時一定要叫：待觸發的條件單在這裡撤掉，其他掛著的由 Gateway 回報失效。
        """
        if not s.is_open:
            self._held = {  # 只有預約單留到下一節
                slot: order
                for slot, order in self._held.items()
                if isinstance(order, ReservedOrder)
            }
            cancels = [
                self._cancel_untriggered(parent) for parent in self._all_untriggered()
            ]
            return OmsResult(actions=cancels, blocked=[])
        self._update_held(s.position)
        intent = {}
        for parent in self._open.values():
            if (
                parent.id in self._unwanted
                or parent.status is OrderStatus.PENDING_CANCEL
            ):
                continue
            order = parent.target
            if parent.is_exit:
                order = self._exit_for(order, s.position)
                if order is None:
                    continue  # 沒有部位可以出了：不放進意圖就會被撤掉
            intent[self._slot(order)] = order
        # 留著的比較新，蓋過去；還不能送的，比對時會再留著
        for order in self._held.values():
            if isinstance(order, ReservedOrder):
                order = order.order  # 開盤了：從這裡開始是一般的單
            intent[self._slot(order)] = order
        self._held = {}
        return self._apply(list(intent.values()), s)

    def restriction(self, s: Situation) -> Restriction | None:
        """這一刻最嚴的限制。是停（`HALT`）的話，外面就不問策略。"""
        found = [r for rules in self._rule_sets if (r := rules.strictest(s))]
        return max(found, key=lambda r: r.limit, default=None)

    def risk_change(self, s: Situation) -> RestrictionChange | None:
        """
        風控的限制跟上次問的時候比，有變才回傳。級別或規則不同才算，理由裡的數字一直在動。
        策略自己的規則不算：收盤前平倉是每天都有的正常動作。
        """
        _, risk_rules = self._rule_sets
        was, now = self._last_risk, risk_rules.strictest(s)
        self._last_risk = now
        if now is None:
            return was and RestrictionChange(s.now, None, was.tag, reason="")
        if was is not None and (was.limit, was.tag) == (now.limit, now.tag):
            return None
        return RestrictionChange(s.now, now.limit, now.tag, now.reason)

    def next_check(self, s: Situation) -> datetime | None:
        """不靠行情和回報，什麼時候要再叫一次 `review`。"""
        times = [rules.next_check(s) for rules in self._rule_sets]
        return min((t for t in times if t is not None and t > s.now), default=None)

    # ---- 回報 ----

    def _update(self, report: OrderReport) -> None:
        parent = self._open.get(report.order_id)
        if parent is None:
            return  # 已經結束的單
        was_replacing = parent.status is OrderStatus.PENDING_REPLACE
        parent.apply(report)
        if not parent.is_open:
            del self._open[parent.id]
            if (
                was_replacing
                and parent.id not in self._unwanted
                and not isinstance(report, OrderFilled)
            ):
                # 改單還在路上，單就先結束了：新的內容留著重送
                self._held.setdefault(self._slot(parent.target), parent.target)
            self._unwanted.discard(parent.id)

    # ---- 留著的要求 ----

    def _hold(self, order: OrderIntent, position: int) -> None:
        self._held[self._slot(order)] = order
        self._held_position = position

    def _is_waiting(self) -> bool:
        """還有改單、撤單沒有結果，或不要的單還沒結束。"""
        return bool(self._unwanted) or any(
            parent.is_changing for parent in self._open.values()
        )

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

    def _apply(self, intent: list[OrderIntent], s: Situation) -> OmsResult:
        restriction = self.restriction(s)
        if restriction is None:
            return self._dispatch(intent, s, is_flat=False)
        is_flat = restriction.limit is Limit.FLATTEN
        if is_flat:
            kept, dropped = self._flatten(intent, restriction.tag, s)
        elif restriction.limit is Limit.HALT:
            kept, dropped = [], intent
        else:
            kept, dropped = self._reduce_only(intent, s.position)
        blocked = [Blocked(s.now, o, restriction.reason) for o in dropped]
        result = self._dispatch(kept, s, is_flat)
        return OmsResult(result.actions, blocked + result.blocked)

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
        # 待觸發的條件單馬上就撤掉，不用等
        others = len(self._open) > len(self._all_untriggered())
        if others or not s.position:
            return [], intent
        side = Side.SELL if s.position > 0 else Side.BUY
        return [MarketOrder(side, abs(s.position), tag)], intent

    # ---- 跟在外的單比對 ----

    def _dispatch(
        self, intent: list[OrderIntent], s: Situation, is_flat: bool
    ) -> OmsResult:
        """
        同一個槽位：沒有在外的 → 新單；內容不同 → 改單；內容相同 → 不動。在外而沒被宣告的 → 撤單。
        `is_flat`：正在平倉，這時候的新單只會是平倉單，交代執行器做到完。

        先撤、後送：還有不要的單沒結束，新單就留著，一起送會重複成交；改單照送，它只有一張。
        不要的市價單撤不掉，等它自己結束。
        條件單觸發後放出去的是市價單，馬上就會有結果：策略還要它就不動，改了價也不管。
        這張單自己有請求在路上，或因為別的請求在路上才過不了規則，也先留著。
        """
        blocked: list[Blocked] = []
        cancels: list[Action] = []
        replaces: list[Action] = []
        news: list[Action] = []
        leftover = {self._slot(parent.order): parent for parent in self._open.values()}
        to_replace: list[tuple[ParentOrder, OrderIntent]] = []
        to_open: list[OrderIntent] = []
        for order in intent:
            slot = self._slot(order)
            parent = leftover.get(slot)
            if parent is None:
                to_open.append(order)
                continue
            if self._can_change(parent) and self._needs_new_order(parent, order):
                to_open.append(order)  # 舊的留在 leftover 裡，會被撤掉
                continue
            del leftover[slot]
            self._unwanted.discard(parent.id)
            if parent.status is OrderStatus.PENDING_CANCEL:
                self._hold(order, s.position)  # 又要它了：看撤單的結果再決定
            elif parent.target == order or isinstance(parent.triggered, MarketOrder):
                continue
            elif parent.is_untriggered or self._can_change(parent):
                to_replace.append((parent, order))
            else:
                self._hold(order, s.position)

        for parent in leftover.values():
            if parent.is_untriggered:
                cancels.append(self._cancel_untriggered(parent))
                continue
            if self._can_change(parent):
                parent.request_cancel()
                cancels.append(Cancel(parent.id))
            self._unwanted.add(parent.id)

        for parent, order in to_replace:
            if why := self._too_big(order, s) or self._refuse(
                order, s, replacing=parent
            ):
                blocked += self._block_or_hold(order, why, s)
                continue
            if parent.is_untriggered:
                parent.replace_untriggered(order)
            else:
                order = replace(order, qty=parent.order.qty)  # 口數是原本的，不是剩下的
                parent.request_replace(order)
            replaces.append(Replace(parent.id, order))

        for order in to_open:
            if self._unwanted:
                self._hold(order, s.position)
                continue
            too_big = "" if is_flat else self._too_big(order, s)  # 平倉單會分批
            if why := too_big or self._refuse(order, s, replacing=None):
                blocked += self._block_or_hold(order, why, s)
                continue
            order_id = str(next(self._numbers))
            is_exit = only_reduces(order, s.position)
            parent = ParentOrder(order_id, order, is_exit=is_exit)
            self._open[parent.id] = parent
            if is_flat:
                self._flat_id = parent.id
            submit = Submit(parent.id, order, keep_trying=is_flat, trigger_price=None)
            news.append(submit)
        return OmsResult(cancels + replaces + news, blocked)

    def _can_change(self, parent: ParentOrder) -> bool:
        """
        可以改單、撤單。市價單（條件單放出來的也算）送出去馬上會有結果，不改也不撤，等它結束；
        平倉單例外：它會分批、重試，中途可以停。
        """
        is_market = isinstance(parent.triggered or parent.order, MarketOrder)
        return parent.can_change and (not is_market or parent.id == self._flat_id)

    def _all_untriggered(self) -> list[ParentOrder]:
        return [parent for parent in self._open.values() if parent.is_untriggered]

    def _cancel_untriggered(self, parent: ParentOrder) -> Cancel:
        """撤掉待觸發的條件單：馬上就結束，不會有回報。"""
        del self._open[parent.id]
        return Cancel(parent.id)

    def _block_or_hold(
        self, order: OrderIntent, why: str, s: Situation
    ) -> list[Blocked]:
        """過不了規則：還有請求在路上就留著，有結果再判斷一次；都沒有就是真的擋下。"""
        if self._is_waiting():
            self._hold(order, s.position)
            return []
        return [Blocked(s.now, order, why)]

    @staticmethod
    def _needs_new_order(parent: ParentOrder, order: OrderIntent) -> bool:
        """
        不能改單，要撤掉重送。市價、限價只能改價；條件單放出去的限價單還掛著時，策略改了內容也要重來。
        """
        if isinstance(order, ConditionalOrder):
            return (
                isinstance(parent.triggered, LimitOrder) and order != parent.remaining
            )
        return order.qty != parent.remaining.qty

    def _refuse(
        self, order: OrderIntent, s: Situation, replacing: ParentOrder | None
    ) -> str:
        """規則不收這張新單或改單的理由，空字串是可以送。"""
        others = [
            parent.worst_case
            for parent in self._open.values()
            if parent is not replacing
        ]
        reasons = (rules.refuse(order, others, s) for rules in self._rule_sets)
        return next((r for r in reasons if r), "")

    def _too_big(self, order: OrderIntent, s: Situation) -> str:
        """超過這一節一張單的上限的理由，空字串是沒有超過。"""
        limits = self._instrument.spec.max_order_qty
        if limits is None:
            return ""
        of_section = limits[s.section.name]
        for o in order.may_send:
            is_market = isinstance(o, MarketOrder)
            max_qty = of_section.market if is_market else of_section.limit
            if o.qty > max_qty:
                return f"order qty {o.qty} exceeds the limit {max_qty}"
        return ""

    # ---- 看單的內容 ----

    @staticmethod
    def _slot(order: OrderIntent) -> tuple:
        """
        槽位：比對時用來認「同一張」。市價、限價是種類加方向；條件單是每一腳觸價的方向加買賣方向，
        所以同一個方向的停損和停利是兩張。
        """
        if isinstance(order, ReservedOrder):
            return ReservedOrder, type(order.order), order.order.side
        if isinstance(order, ConditionalOrder):
            return tuple((g.when.cross, g.order.side) for g in order.legs)
        return type(order), order.side

    def _aligned(self, order: OrderIntent) -> OrderIntent:
        """
        價格貼到跳動網格上，取對自己不利的那邊：限價買往下、賣往上；往上碰的觸發價往上、往下碰的往下。
        """
        snap = self._instrument.spec.tick_sizes.snap
        if isinstance(order, MarketOrder):
            return order
        if isinstance(order, LimitOrder):
            return replace(order, price=snap(order.price, up=order.side is Side.SELL))
        if isinstance(order, ReservedOrder):
            return replace(order, order=self._aligned(order.order))

        legs = []
        for leg in order.legs:
            up = leg.when.cross is Cross.UP
            when = replace(leg.when, trigger=snap(leg.when.trigger, up=up))
            legs.append(replace(leg, when=when, order=self._aligned(leg.order)))
        return replace(order, legs=tuple(legs))
