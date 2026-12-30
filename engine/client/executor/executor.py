"""
執行器：OMS 決定該有哪張單，這裡負責把它做完，轉成交易所收的單。上匯流排的委託只從這裡產生。

- 一般的單原樣送一張，單號不變，回報也原樣往上報。
- 要做到完的單（`Submit.keep_trying`）：超過一張的上限就分批，沒有全部成交就隔一下再送，一直到收盤。送出去的是子單，
  單號是「母單-第幾張」；子單的結果在這裡處理，往上只報母單的成交和結束。
- 撤單被拒：隔一下再撤，直到單結束，不往上報。

跟 OMS 一樣，不認得時鐘和匯流排：要送的、要往上報的都放在回傳值裡，要晚一點再看的用 `next_check` 說。
排在條件單後面，條件單放出來的單也從這裡走。還沒做：一般的單沒有全部成交時補送、大單切開。
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import NamedTuple

from engine.client.shared.action import Action, Cancel, Replace, Submit
from engine.client.shared.order_intent import LimitOrder, MarketOrder
from engine.client.shared.situation import Situation
from engine.messages.order.order import Order, OrderType, TimeInForce
from engine.messages.order.report import (
    OrderAccepted,
    OrderCanceled,
    OrderCancelRejected,
    OrderExpired,
    OrderFilled,
    OrderRejected,
    OrderReport,
)
from engine.messages.order.request import (
    CancelOrder,
    NewOrder,
    OrderRequest,
    ReplaceOrder,
)
from engine.reference.instrument import Instrument

# 子單沒成交、撤單被拒，隔多久再試；馬上試會停不下來
_RETRY_AFTER = timedelta(seconds=1)
_STUCK_AFTER = 3  # 連續幾張子單一口都沒成交就通知人
_STUCK_RETRY_AFTER = timedelta(seconds=10)  # 通知之後還是被拒，改成隔這麼久


class Stuck(NamedTuple):
    """要做到完的單連續沒有成交，要通知人。只通知一次，之後還是會繼續試。"""

    dt: datetime
    reason: str


class ExecutorResult(NamedTuple):
    """執行器交出來的。"""

    requests: list[OrderRequest]  # 送去 Gateway
    reports: list[OrderReport]  # 往上報的，單號是母單的
    stuck: list[Stuck]  # 要通知人的


@dataclass(slots=True)
class _Work:
    """一張要做到完的母單做到哪裡。"""

    order: MarketOrder  # 口數是還沒成交的
    sent: int  # 送出幾張子單，最近一張的單號看它
    unfilled: int  # 連續幾張子單一口都沒成交，包括還在外面的
    retry_at: datetime | None  # 什麼時候再送；None 是有一張在外面


class Executor:
    def __init__(self, instrument: Instrument) -> None:
        self._symbol = instrument.symbol
        self._max_order_qty = instrument.spec.max_order_qty
        self._works: dict[str, _Work] = {}  # 母單單號 -> 要做到完的單
        # 要撤、還沒結束的單號 -> 什麼時候再撤；None 是撤單在路上
        self._canceling: dict[str, datetime | None] = {}

    # ---- 外面呼叫的 ----

    def on_actions(self, actions: list[Action], s: Situation) -> ExecutorResult:
        """OMS 要做的事，照順序。"""
        result = ExecutorResult(requests=[], reports=[], stuck=[])
        for action in actions:
            order_id = action.order_id
            match action:
                case Submit(keep_trying=True):
                    work = _Work(action.order, sent=0, unfilled=0, retry_at=None)
                    self._works[order_id] = work
                    result.requests.append(self._send_child(order_id, work, s))
                    # 接手了：從這裡開始 OMS 隨時可以撤
                    result.reports.append(OrderAccepted(*self._head(order_id, s)))
                case Submit():
                    order = self._to_order(action.order)
                    head = self._head(order_id, s)
                    request = NewOrder(*head, order, action.trigger_price)
                    result.requests.append(request)
                case Replace():
                    order = self._to_order(action.order)
                    request = ReplaceOrder(*self._head(order_id, s), order)
                    result.requests.append(request)
                case Cancel():
                    work = self._works.get(order_id)
                    if work is None:
                        result.requests.append(self._cancel(order_id, s))
                    elif work.retry_at is None:
                        child_id = self._child_id(order_id, work)
                        result.requests.append(self._cancel(child_id, s))
                    else:  # 等著再送，外面沒有單
                        del self._works[order_id]
                        result.reports.append(OrderCanceled(*self._head(order_id, s)))
        return result

    def on_report(self, report: OrderReport, s: Situation) -> ExecutorResult:
        """Gateway 的回報：一般的單原樣往上報，子單換回母單。"""
        result = ExecutorResult(requests=[], reports=[], stuck=[])
        order_id = report.order_id
        if isinstance(report, OrderCancelRejected):
            if order_id in self._canceling:  # 不在的是已經結束了
                self._canceling[order_id] = s.now + _RETRY_AFTER
            return result
        is_canceling = order_id in self._canceling
        if self._has_ended(report):
            self._canceling.pop(order_id, None)

        parent_id, _, number = order_id.partition("-")
        if not number:
            result.reports.append(report)
            return result
        work = self._works.get(parent_id)
        if work is None:  # 母單已經結束，晚到的成交還是要記帳
            if isinstance(report, OrderFilled):
                result.reports.append(replace(report, order_id=parent_id))
            return result

        if isinstance(report, OrderFilled):
            left = max(work.order.qty - report.qty, 0)
            filled = replace(report, order_id=parent_id, leaves_qty=left)
            result.reports.append(filled)
            work.unfilled = 0
            if not left:
                del self._works[parent_id]
                return result
            work.order = replace(work.order, qty=left)
        if order_id != self._child_id(parent_id, work) or not self._has_ended(report):
            return result

        # 最近一張子單結束了，母單還沒做完
        if not s.is_open or isinstance(report, OrderExpired):
            del self._works[parent_id]
            result.reports.append(OrderExpired(*self._head(parent_id, s)))
        elif is_canceling:
            del self._works[parent_id]
            result.reports.append(OrderCanceled(*self._head(parent_id, s)))
        elif isinstance(report, OrderFilled):
            result.requests.append(self._send_child(parent_id, work, s))
        else:
            result.stuck.extend(self._retry_later(work, report, s))
        return result

    def review(self, s: Situation) -> ExecutorResult:
        """時間到了：該再撤的、該再送的。收盤時一定要叫：等著再送的在這裡結束，在外面的由 Gateway 回報失效。"""
        if not s.is_open:
            self._canceling.clear()
            waiting = [i for i, work in self._works.items() if work.retry_at]
            for order_id in waiting:
                del self._works[order_id]
            expired = [OrderExpired(*self._head(i, s)) for i in waiting]
            return ExecutorResult(requests=[], reports=expired, stuck=[])
        cancels = [
            self._cancel(order_id, s)
            for order_id, at in self._canceling.items()
            if at is not None and at <= s.now
        ]
        news = [
            self._send_child(order_id, work, s)
            for order_id, work in self._works.items()
            if work.retry_at is not None and work.retry_at <= s.now
        ]
        return ExecutorResult(requests=cancels + news, reports=[], stuck=[])

    def next_check(self, s: Situation) -> datetime | None:
        """不靠行情和回報，什麼時候要再叫一次 `review`。"""
        times = [work.retry_at for work in self._works.values()]
        times += self._canceling.values()
        return min((t for t in times if t is not None and t > s.now), default=None)

    # ---- 子單 ----

    @staticmethod
    def _child_id(parent_id: str, work: _Work) -> str:
        """最近一張子單的單號。"""
        return f"{parent_id}-{work.sent}"

    def _send_child(self, parent_id: str, work: _Work, s: Situation) -> NewOrder:
        """送下一張子單：剩下的全部，最多到一張的上限。"""
        work.sent += 1
        work.unfilled += 1
        work.retry_at = None
        order = work.order
        if self._max_order_qty is not None:
            order = order.capped(self._max_order_qty[s.section.name].market)
        child_id = self._child_id(parent_id, work)
        head = self._head(child_id, s)
        return NewOrder(*head, self._to_order(order), trigger_price=None)

    @staticmethod
    def _retry_later(
        work: _Work, report: OrderCanceled | OrderRejected, s: Situation
    ) -> list[Stuck]:
        """
        子單沒有全部成交，隔一下再送。被取消的維持原本的間隔，對手隨時會回來；一直被拒的，再試多半還是一樣，隔久一點。
        """
        is_rejected = isinstance(report, OrderRejected)
        slow = is_rejected and work.unfilled >= _STUCK_AFTER
        work.retry_at = s.now + (_STUCK_RETRY_AFTER if slow else _RETRY_AFTER)
        if work.unfilled != _STUCK_AFTER:
            return []
        why = (
            f"rejected: {report.reason}" if is_rejected else "canceled, no counterparty"
        )
        reason = f"{work.order.tag} order not filled {work.unfilled} times in a row, last one {why}"
        return [Stuck(s.now, reason)]

    # ---- 轉成匯流排上的訊息 ----

    def _cancel(self, order_id: str, s: Situation) -> CancelOrder:
        self._canceling[order_id] = None
        return CancelOrder(*self._head(order_id, s))

    def _head(self, order_id: str, s: Situation) -> tuple[datetime, str, str]:
        """請求和回報共同的開頭。"""
        return s.now, order_id, self._symbol

    @staticmethod
    def _has_ended(report: OrderReport) -> bool:
        """這張單到這裡結束了。"""
        if isinstance(report, OrderFilled):
            return report.leaves_qty == 0
        return isinstance(report, OrderCanceled | OrderRejected | OrderExpired)

    @staticmethod
    def _to_order(intent: MarketOrder | LimitOrder) -> Order:
        """轉成匯流排上的單。有效期間照期交所的規定：市價單 IOC、限價單 ROD。"""
        match intent:
            case MarketOrder():
                kind, price, tif = OrderType.MARKET, None, TimeInForce.IOC
            case LimitOrder():
                kind, price, tif = OrderType.LIMIT, intent.price, TimeInForce.ROD
            case _:
                raise TypeError(
                    f"a conditional order must be released by ConditionalBook first: {intent!r}"
                )
        return Order(kind, intent.side, intent.qty, price, tif)
