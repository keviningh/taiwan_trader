"""
紀錄器：把匯流排上發生過的事馬上寫成檔案，程式中途停掉，前面的也都在。回測、實盤用同一份。
只有組裝認得它，發布的零件不知道有沒有人在記。

    round_trips.csv   一列一趟平掉的來回
    orders.csv        一列一件委託的事：送出的請求、Gateway 的回報、擋下的單
    equity.csv        一列一次權益：開盤期間每分鐘一次，收盤後一次
    alerts.csv        一列一件要注意的事：平不掉的單、有問題的成交

列的先後是策略端知道的先後；`dt` 是事情發生的時間，回報晚一點才到，所以不一定一列比一列晚。
"""

import csv
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from engine.account import RoundTrip
from engine.client.client import EquityPoint, LogItem, TradeIssue
from engine.client.executor.executor import Stuck
from engine.client.oms.order_manager import Blocked
from engine.client.shared.order_intent import LimitOrder
from engine.messages.order.order import OrderType
from engine.messages.order.report import (
    OrderAccepted,
    OrderCanceled,
    OrderCancelRejected,
    OrderExpired,
    OrderFilled,
    OrderRejected,
    OrderReplaced,
    OrderReplaceRejected,
    OrderReport,
)
from engine.messages.order.request import (
    CancelOrder,
    NewOrder,
    OrderRequest,
    ReplaceOrder,
)
from engine.runtime.transport import LOG, REPORT, Bus

_HEADERS = {
    "round_trips": RoundTrip._fields,
    "orders": ("dt", "order_id", "event", "type", "side", "qty", "price", "reason"),
    "equity": EquityPoint._fields,
    "alerts": ("dt", "kind", "detail"),
}

# `orders.csv` 的 event；擋下的單是 blocked
_EVENTS = {
    NewOrder: "new",
    ReplaceOrder: "replace",
    CancelOrder: "cancel",
    OrderAccepted: "accepted",
    OrderRejected: "rejected",
    OrderReplaced: "replaced",
    OrderReplaceRejected: "replace_rejected",
    OrderCanceled: "canceled",
    OrderCancelRejected: "cancel_rejected",
    OrderFilled: "filled",
    OrderExpired: "expired",
}


class Recorder:
    def __init__(self, bus: Bus, folder: Path) -> None:
        """`folder` 是這次執行專用的，已經存在就報錯，才不會跟別次的混在一起。"""
        folder.mkdir(parents=True)
        self._writers = {}  # 檔名 -> 寫的人；寫檔失敗後是空的
        for name, header in _HEADERS.items():
            path = folder / f"{name}.csv"
            # buffering=1：每一列馬上寫出去
            file = path.open("w", buffering=1, newline="", encoding="utf-8")
            self._writers[name] = csv.writer(file, lineterminator="\n")
            self._writers[name].writerow(header)

        bus.subscribe(LOG, self._on_log)
        bus.subscribe(REPORT, self._on_report)

    # ---- 匯流排來的 ----

    def _on_log(self, item: LogItem) -> None:
        if isinstance(item, RoundTrip):
            self._write("round_trips", item)
        elif isinstance(item, EquityPoint):
            self._write("equity", item)
        elif isinstance(item, Stuck):
            self._write("alerts", (item.dt, "stuck", item.reason))
        elif isinstance(item, TradeIssue):
            trade = item.trade
            detail = f"{item.reason} (price {trade.price}, volume {trade.volume})"
            self._write("alerts", (trade.dt, "trade_issue", detail))
        elif isinstance(item, Blocked):
            self._on_blocked(item)
        else:
            self._on_request(item)

    def _on_request(self, request: OrderRequest) -> None:
        content = [None] * 4
        if not isinstance(request, CancelOrder):
            order = request.order
            content = [
                order.type.value,
                order.side.name.lower(),
                order.qty,
                order.price,
            ]
        event = _EVENTS[type(request)]
        self._write("orders", (request.dt, request.order_id, event, *content, None))

    def _on_blocked(self, blocked: Blocked) -> None:
        """沒有單號。條件單一腳一列。"""
        for order in blocked.order.may_send:
            is_limit = isinstance(order, LimitOrder)
            row = (
                blocked.dt,
                None,
                "blocked",
                (OrderType.LIMIT if is_limit else OrderType.MARKET).value,
                order.side.name.lower(),
                order.qty,
                order.price if is_limit else None,
                blocked.reason,
            )
            self._write("orders", row)

    def _on_report(self, report: OrderReport) -> None:
        content = [None] * 4
        if isinstance(report, OrderFilled):
            content = [None, report.side.name.lower(), report.qty, report.price]
        event = _EVENTS[type(report)]
        reason = getattr(report, "reason", None)  # 被拒的才有
        self._write("orders", (report.dt, report.order_id, event, *content, reason))

    # ---- 寫檔 ----

    def _write(self, name: str, row: Iterable[Any]) -> None:
        """寫不進去（例如硬碟滿了）就通知一次、不再記，交易不能跟著停。"""
        if name not in self._writers:
            return
        try:
            self._writers[name].writerow(row)
        except OSError as error:
            self._writers.clear()
            print(f"recording stopped, trading goes on: {error}")
