"""
一份簿：上簿、撤單、改單、盤別失效。

交易所掛著的單，與之後券商扣著的條件單，是同一套生命週期 —— 差別只在誰持有、收單規則
是誰的。所以簿不審查：新單收不收、屬於哪一節，由持有者決定後才放進來；改單的規則（`check`）
由持有者注入。
"""

from collections.abc import Callable, Iterator
from datetime import datetime
from typing import NamedTuple

from core.execution.messages import Report, ReportType, Request, RequestType
from core.instrument import Section
from model.order import Order


class Resting(NamedTuple):
    """簿上的一張單。"""

    id: int
    order: Order
    accepted_dt: datetime  # 接單（送達）的時間 —— 時間優先要用；改單不更新
    section: Section | None  # 送達時所在的那一節；不受盤別限制時是 None（一直有效）
    # 條件單觸發送出的子單：券商觸發時看到的市場價格（`Released.price`）。其他單是 None
    arrival_price: float | None = None


class SimBook:
    def __init__(self, *, check: Callable[[Order], str]) -> None:
        self._check = check  # 改單的規則：回傳拒單理由，空字串表示通過
        self._orders: dict[int, Resting] = {}  # 依接單順序

    def __contains__(self, order_id: int) -> bool:
        return order_id in self._orders

    def __iter__(self) -> Iterator[Resting]:
        return iter(self._orders.values())

    def new(
        self,
        order_id: int,
        order: Order,
        arrival: datetime,
        *,
        section: Section | None,
        arrival_price: float | None = None,
    ) -> Report:
        """上簿（已經審查過）。不信任送單的那一方 —— 重複單號直接拒，不能覆蓋簿上那張。"""
        if order_id in self._orders:
            return Report(ReportType.REJECTED, order_id, arrival, reason="重複單號")

        self._orders[order_id] = Resting(
            order_id, order, arrival, section, arrival_price
        )
        return Report(ReportType.ACCEPTED, order_id, arrival)

    def remove(self, order_id: int) -> Resting:
        """移出簿（成交）。"""
        return self._orders.pop(order_id)

    def amend(self, request: Request, arrival: datetime) -> list[Report]:
        """撤單或改單。"""
        reports = []
        resting = self._orders.get(request.order_id)
        # 請求到的時候這一節已經不收請求了（收盤那一刻起）—— 先失效，請求跟著落空。只看
        # 被請求的這張：其他同時到期的單還要留給收盤那一刻的撮合（決策 #20）
        if resting and resting.section and not resting.section.accepts(arrival):
            del self._orders[resting.id]
            reports.append(
                Report(ReportType.EXPIRED, resting.id, resting.section.close)
            )
            resting = None

        cancel = request.kind is RequestType.CANCEL
        rejected = ReportType.CANCEL_REJECTED if cancel else ReportType.REPLACE_REJECTED
        if resting is None:
            reports.append(
                Report(rejected, request.order_id, arrival, reason="單已不在簿上")
            )
        elif cancel:
            del self._orders[resting.id]
            reports.append(Report(ReportType.CANCELED, resting.id, arrival))
        elif reason := self._check(request.order):
            reports.append(Report(rejected, resting.id, arrival, reason=reason))
        else:
            self._orders[resting.id] = resting._replace(order=request.order)
            reports.append(
                Report(ReportType.REPLACED, resting.id, arrival, order=request.order)
            )
        return reports

    def expire(self, now: datetime) -> list[Report]:
        """
        所屬那一節過了，還在簿上的單失效。收盤那一瞬間還能撮（`Section.is_live`，決策 #20）
        —— 起點剛好在收盤的那一筆仍然撮得到。
        """
        done = [
            r for r in self._orders.values() if r.section and not r.section.is_live(now)
        ]
        reports = []
        for r in done:
            del self._orders[r.id]
            reports.append(Report(ReportType.EXPIRED, r.id, r.section.close))
        return reports
