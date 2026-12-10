"""
客戶端：策略的宣告 -> 風控的限制 -> 跟在外的單比對 -> 事前檢查 -> 送出請求（決策 #27、#29）。
上實盤時原封不動 —— 這就是自己的系統。

持有自己的在外委託（open orders），**只有它改自己的單**：送出請求時標 `PENDING_*`，
之後只照券商帶回的回報更新（決策 #31）。交易所那邊是另一份。

引擎呼叫三個入口：策略決策時 `reconcile`、每一筆資料 `on_clock`、每個回報 `on_report`。前兩個走同一條管線
（`_restrict` -> `_requests_for`），只差意圖從哪裡來：策略的宣告，或在外的單。
"""

import itertools
from datetime import datetime
from functools import partial

from core.account import Account
from core.execution.client_order import (
    Blocked,
    ClientOrder,
    Halt,
    OrderStatus,
)
from core.execution.messages import Report, ReportType, Request, RequestType
from core.execution.risk_manager import Limit, Restriction, RiskManager
from core.instrument import Instrument
from model.market import PriceRange
from model.order import MarketOrder, Order, OrderSide


class _AwaitingNew:
    """
    先撤、後送：還有沒被宣告的單在外時，扣著的新單。那些單都結束了才放；扣著的期間任何一張在外的單成交，
    部位就變了，新單是策略在舊部位下算的（反手時停損在撤單途中先成交，「市價賣 2」就會變成反向開倉）——
    作廢，等策略下一次決策重講。

        hold     OrderManager._requests_for 扣新單時
        release  on_clock：該放就交出來
        clear    reconcile：策略重講了意圖
    """

    _FILLED = frozenset({OrderStatus.FILLED, OrderStatus.PARTIALLY_FILLED})

    def __init__(self) -> None:
        self.orders: list[Order] = []  # 扣著的新單
        self.cancels: set[int] = set()  # 等它們結束的單號（沒被宣告、還在外的）
        self._watched: set[int] = set()  # 扣的時候在外的所有單號：看期間有沒有成交

    def hold(
        self, orders: list[Order], *, cancels: set[int], watched: set[int]
    ) -> None:
        self.orders, self.cancels, self._watched = orders, cancels, watched

    def release(self, orders: dict[int, ClientOrder]) -> list[Order]:
        """要等的單都結束了就交出扣著的新單；期間有任何一張成交就作廢。還在等就是空的。"""
        if not self.orders or any(orders[i].is_open for i in self.cancels):
            return []
        filled = any(orders[i].status in self._FILLED for i in self._watched)
        held = self.orders
        self.clear()
        return [] if filled else held

    def clear(self) -> None:
        self.orders, self.cancels, self._watched = [], set(), set()


class OrderManager:
    def __init__(
        self,
        account: Account,
        *,
        instrument: Instrument,
        risk: RiskManager,
    ) -> None:
        self._account = account
        self._instrument = instrument  # 網格：宣告的單比對前先貼回能成交的價位
        self._risk = risk
        self._ids = itertools.count(1)
        self.open_orders: list[ClientOrder] = []  # 還沒結束的
        # 送出過的每一張（含已結束、被拒的），用單號查；dict 照放進去的順序，單號遞增，所以就是建立的順序
        self.orders: dict[int, ClientOrder] = {}
        self.blocked: list[Blocked] = []  # 事前檢查擋下、沒送出的
        self.halts: list[Halt] = []  # 停機的期間
        self._awaiting_new = _AwaitingNew()  # 先撤、後送

    @property
    def halted(self) -> bool:
        """風控說停機（最近一次看限制時）：引擎就不叫策略。"""
        return bool(self.halts) and self.halts[-1].end is None

    # ---------------------------------------------------------------- 入口

    def reconcile(
        self, declared: list[Order], dt: datetime, *, prices: PriceRange
    ) -> list[Request]:
        """
        策略的宣告 -> 要送出的請求（決策 #27）：對齊網格、風控改寫，再跟在外的單比對。`dt` 是決策時間，
        `prices` 是決策前最後處理完的價格，轉給風控。
        """
        # 比對前先貼回能成交的價位
        inst = self._instrument
        snap = partial(inst.snap, trading_date=inst.trading_date(dt))
        declared = [o.aligned(snap) for o in declared]
        self._awaiting_new.clear()  # 策略重講了意圖，之前扣著的新單作廢
        intent = self._restrict(declared, dt, prices)
        return self._requests_for(intent, dt, prices)

    def on_clock(self, now: datetime, *, prices: PriceRange) -> list[Request]:
        """
        每一筆資料都看一次，不等策略決策：要等的單結束了就送出扣著的新單、等著撤的單改得動了就撤，
        風控的限制（收盤前撤開倉單、平倉）也照樣生效。
        拿在外的單當意圖，不重跑上次的宣告 —— 已成交的單會被當成空槽位再開一張。`prices` 轉給風控。
        """
        # 只改改得動的單：撤單或新單還在路上的等回報，不重複送、也不重記
        amendable = [w for w in self.open_orders if w.can_amend]
        current = [w.order for w in amendable]
        # 等著撤的單不放進意圖：改得動了就撤
        waiting = self._awaiting_new.cancels
        intent = [w.order for w in amendable if w.id not in waiting]
        released = self._awaiting_new.release(self.orders)
        adjusted = self._restrict(intent + released, now, prices)
        if adjusted == current:  # 時段外、沒有扣著的新單，或該撤的已經撤了
            return []
        return self._requests_for(adjusted, now, prices)

    def on_report(self, report: Report) -> None:
        """照券商帶回的回報更新自己那份。"""
        w = self.orders[report.order_id]
        # 已經結束的單不再變 —— 例如先成交了，後到的撤單被拒
        if not w.is_open:
            return
        kind = report.kind
        if kind in (ReportType.ACCEPTED, ReportType.CANCELED, ReportType.REPLACED):
            w.acknowledge()
        elif kind in (ReportType.REJECTED, ReportType.REPLACE_REJECTED):
            w.reject(report.reason)
        elif kind is ReportType.FILLED:
            w.transition(OrderStatus.FILLED)
        elif kind is ReportType.EXPIRED:
            w.transition(OrderStatus.EXPIRED)
        else:  # CANCEL_REJECTED 而單還在外：兩邊對不上
            raise RuntimeError(
                f"委託 #{w.id} 撤單被拒，但客戶端認為它仍是 {w.status.name}：{report.reason}"
            )

    # ---------------------------------------------------------------- 管線

    def _restrict(
        self, declared: list[Order], dt: datetime, prices: PriceRange
    ) -> list[Order]:
        """照風控這一刻的限制（`RiskManager.restriction`）改寫意圖，拿掉的單記進 `blocked`。"""
        section = self._instrument.section_at(dt)
        trading_date = self._instrument.trading_date(dt)
        restriction = self._risk.restriction(
            self._account, section, dt, prices=prices, trading_date=trading_date
        )
        self._track_halt(restriction, dt)
        if restriction is None:
            return declared

        if restriction.limit is Limit.FLATTEN:
            kept, dropped = self._flatten(declared, restriction.tag)
        elif restriction.limit is Limit.HALT:  # 整份拿掉：在外的單被撤、不送新單
            kept, dropped = [], declared
        else:
            kept, dropped = self._reduce_only(declared)
        self.blocked += [Blocked(dt, o, restriction.reason) for o in dropped]
        return kept

    def _track_halt(self, restriction: Restriction | None, dt: datetime) -> None:
        """停機開始、解除的那一刻各記一次。限制每次都重算，條件不成立就自動解除。"""
        halting = restriction is not None and restriction.limit is Limit.HALT
        if halting and not self.halted:
            self.halts.append(Halt(dt, None, restriction.reason))
        elif not halting and self.halted:
            self.halts[-1] = self.halts[-1]._replace(end=dt)

    def _reduce_only(self, declared: list[Order]) -> tuple[list[Order], list[Order]]:
        """
        只准減倉：只留減倉的單，依宣告順序累計，口數加總不超過部位 —— 兩張各自減倉的單都成交也會反向開倉。
        會加倉的、或部位已經被前面的單減完的，整張拿掉。回傳（留下的, 拿掉的）。
        """
        position = self._account.position
        kept, dropped = [], []
        remaining = abs(position)  # 還能減的口數
        for o in declared:
            reduces = all(s.signed_qty * position < 0 for s in o.may_send)
            if not (reduces and remaining):
                dropped.append(o)
                continue

            o = o.capped(remaining)
            kept.append(o)
            # OCA 的腳只會成交一腳，取最大的那一腳（跟 RiskManager.check 的最壞部位同一個算法）
            remaining -= max(s.qty for s in o.may_send)
        return kept, dropped

    def _flatten(
        self, declared: list[Order], tag: str
    ) -> tuple[list[Order], list[Order]]:
        """
        平倉：先撤、後平。還有其他在外的單（含撤單或新單還在路上的）就只撤不平 —— 它們可能在路上
        成交，平倉單一起送會重複平倉、反向開倉。都有結果了才照當下的部位送一張市價平倉單。
        回傳（改寫後的意圖, 拿掉的單）。
        """
        position = self._account.position
        flat = None
        if position:
            side = OrderSide.SELL if position > 0 else OrderSide.BUY
            flat = MarketOrder(side=side, qty=abs(position), tag=tag)
        working = [w for w in self.open_orders if w.is_open and w.order != flat]
        if flat is None or working:
            return [], declared
        # on_clock 會把在外的平倉單傳回來：它留著，不算被拿掉
        return [flat], [o for o in declared if o != flat]

    def _requests_for(
        self, intent: list[Order], dt: datetime, prices: PriceRange
    ) -> list[Request]:
        """
        這份意圖要送哪些請求：跟在外的單比對
            槽位空著 -> 新單    內容不同 -> 改單    在外、沒被宣告 -> 撤單    內容相同 -> 不動
        有請求在路上的單先不動，等下次比對。新單、改單過事前檢查，撤單不檢查。

        **先撤、後送**：還有沒被宣告的單在外（撤單這次送、之前送了還沒回報，或還沒被接單、撤單送不出去），新單先
        扣著（`_AwaitingNew`）—— 它們在路上可能先成交，新單一起送就會重複成交。改單只有一張單，不會重複成交，
        照送、也不讓新單等（每根都改停損的策略，新單才不會永遠送不出去）。
        """
        open_orders = [w for w in self.open_orders if w.is_open]
        # 佔用看所有在外的單（含還沒回報的新單），否則延遲時會重複開單。
        occupied = {w.slot: w for w in open_orders}

        to_open, replaces = [], []
        for order in intent:
            w = occupied.pop(order.slot, None)
            if w is None:  # 開新單（下面才送）
                to_open.append(order)
            elif w.can_amend and w.order != order:  # 修改單
                others = [o for o in open_orders if o is not w]
                if self._risk_allows(order, others, dt, prices):
                    w.request_replace(order, dt)
                    replaces.append(Request(RequestType.REPLACE, w.id, order, dt))

        cancels = []
        for w in occupied.values():  # 刪單
            if w.can_amend:
                w.request_cancel(dt)
                cancels.append(Request(RequestType.CANCEL, w.id, None, dt))

        news = []
        if to_open and occupied:  # 先撤、後送：還有沒被宣告的單在外
            self._awaiting_new.hold(
                to_open,
                cancels={w.id for w in occupied.values()},
                watched={w.id for w in open_orders},
            )
        else:
            for order in to_open:
                if self._risk_allows(order, open_orders, dt, prices):
                    w = self._open(order, dt)
                    open_orders.append(w)
                    news.append(Request(RequestType.NEW, w.id, order, dt))

        self.open_orders = open_orders
        return cancels + replaces + news

    def _risk_allows(
        self,
        order: Order,
        others: list[ClientOrder],
        dt: datetime,
        prices: PriceRange,
    ) -> bool:
        """事前檢查（`RiskManager.check`）：風控允不允許。擋下的記進 `blocked`，不送出、不發 id。"""
        reason = self._risk.check(order, others, self._account, prices=prices)
        if reason:
            self.blocked.append(Blocked(dt, order, reason))
            return False
        return True

    def _open(self, order: Order, dt: datetime) -> ClientOrder:
        """發 id、登記，回傳一張新的在外委託。"""
        working = ClientOrder(next(self._ids), order, dt, OrderStatus.PENDING_NEW)
        self.orders[working.id] = working
        return working
