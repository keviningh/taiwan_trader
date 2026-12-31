"""
紀錄器：把匯流排上發生過的事馬上寫成檔案，程式中途停掉，前面的也都在。回測、實盤用同一份。
只有組裝認得它，發布的零件不知道有沒有人在記。

    round_trips.csv   一列一趟平掉的來回
    orders.csv        一列一件委託的事：送出的請求、Gateway 的回報、擋下的單
    equity.csv        一列一次權益：開盤期間每分鐘一次，收盤後一次
    alerts.csv        一列一件要注意的事：平不掉的單、有問題的成交、風控的限制變了

列的先後是策略端知道的先後；`dt` 是事情發生的時間，回報晚一點才到，所以不一定一列比一列晚。
"""

import csv
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from engine.account import RoundTrip
from engine.client.client import EquityPoint, LogItem, RequestRecord, TradeIssue
from engine.client.executor.executor import Stuck
from engine.client.oms.order_manager import Blocked
from engine.client.shared.order_intent import LimitOrder
from engine.client.shared.restriction import RestrictionChange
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
    ReplaceOrder,
)
from engine.runtime.transport import LOG, REPORT, Bus

_HEADERS = {
    "round_trips": RoundTrip._fields,
    "orders": (
        "dt",
        "order_id",
        "event",
        "type",
        "side",
        "qty",
        "price",
        "last_price",
        "trigger_price",
        "reason",
    ),
    "equity": EquityPoint._fields,
    # kind 是發生什麼；rule 是哪條風控規則，不是規則造成的留空；detail 是原因
    "alerts": ("dt", "level", "kind", "rule", "detail"),
}

# `alerts.csv` 的 kind -> level：error 是要人處理的，warning 是知道就好，info 只是留紀錄
_LEVELS = {
    "stuck": "error",  # 平不掉
    "flatten": "error",  # 風控：平倉、停、只准減倉、解除
    "halt": "error",
    "reduce_only": "warning",
    "released": "info",
    "trade_issue": "warning",  # 有問題的成交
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
            self._write_alert(item.dt, "stuck", item.reason)
        elif isinstance(item, TradeIssue):
            trade = item.trade
            detail = f"{item.reason} (price {trade.price}, volume {trade.volume})"
            self._write_alert(trade.dt, "trade_issue", detail)
        elif isinstance(item, RestrictionChange):
            self._on_restriction(item)
        elif isinstance(item, Blocked):
            self._on_blocked(item)
        else:
            self._on_request(item)

    def _on_request(self, record: RequestRecord) -> None:
        """撤單沒有內容，價格也不記。"""
        request = record.request
        fields = {}
        if not isinstance(request, CancelOrder):
            order = request.order
            fields = {
                "type": order.type.value,
                "side": order.side.name.lower(),
                "qty": order.qty,
                "price": order.price,
                "last_price": record.last_price,
                "trigger_price": getattr(request, "trigger_price", None),  # 新單才有
            }
        self._write_order(
            dt=request.dt,
            order_id=request.order_id,
            event=_EVENTS[type(request)],
            **fields,
        )

    def _on_blocked(self, blocked: Blocked) -> None:
        """沒有單號。條件單一腳一列。"""
        for order in blocked.order.may_send:
            is_limit = isinstance(order, LimitOrder)
            self._write_order(
                dt=blocked.dt,
                event="blocked",
                type=(OrderType.LIMIT if is_limit else OrderType.MARKET).value,
                side=order.side.name.lower(),
                qty=order.qty,
                price=order.price if is_limit else None,
                reason=blocked.reason,
            )

    def _on_restriction(self, change: RestrictionChange) -> None:
        kind = "released" if change.limit is None else change.limit.name.lower()
        self._write_alert(change.dt, kind, change.reason, rule=change.tag)

    def _on_report(self, report: OrderReport) -> None:
        fields = {}
        if isinstance(report, OrderFilled):
            fields = {
                "side": report.side.name.lower(),
                "qty": report.qty,
                "price": report.price,
            }
        self._write_order(
            dt=report.dt,
            order_id=report.order_id,
            event=_EVENTS[type(report)],
            reason=getattr(report, "reason", None),  # 被拒的才有
            **fields,
        )

    # ---- 寫檔 ----

    def _write_order(self, **fields: Any) -> None:
        """照欄位名字填，沒給的留空。"""
        self._write("orders", [fields.get(name) for name in _HEADERS["orders"]])

    def _write_alert(
        self, dt: datetime, kind: str, detail: str, rule: str = ""
    ) -> None:
        self._write("alerts", (dt, _LEVELS[kind], kind, rule, detail))

    def _write(self, name: str, row: Iterable[Any]) -> None:
        """寫不進去（例如硬碟滿了）就通知一次、不再記，交易不能跟著停。"""
        if name not in self._writers:
            return
        try:
            self._writers[name].writerow(row)
        except OSError as error:
            self._writers.clear()
            print(f"recording stopped, trading goes on: {error}")
