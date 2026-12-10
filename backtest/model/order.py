"""
委託的詞彙。策略與平台共用。

    Order          統稱：策略宣告、OMS 比對的都是它
      MarketOrder  市價 ┐ 交易所看得懂的就這兩種
      LimitOrder   限價 ┘
      TouchOrder   觸價（停損是其中一種）：券商的條件單 —— 價格碰到 trigger 才送出裡面那張
      OCAOrder     一組觸價，一個成立就送出它的單、其他作廢（兩腳就是 OCO）
      ReservedOrder 預約單：券商的服務 —— 盤外收下，下一節開盤才送出裡面那張

客戶端那張帶狀態的單（`ClientOrder`）在 `core/execution/client_order.py` ——
策略碰不到那一層（決策 #27）。
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum, IntEnum
from typing import NamedTuple

from model.market import Bar

# 把價格貼到能成交的價位：`snap(price=..., up=...)`，up 是往上取整。網格由呼叫端給（`Instrument.snap`）
Snap = Callable[..., float]


class OrderSide(IntEnum):
    """
    委託的買賣方向。
    這是**委託**層級的詞彙（FIX 協定 tag 54 就叫Side，1=Buy / 2=Sell，交易所 API 大多沿用）
    """

    BUY = 1
    SELL = -1


class Released(NamedTuple):
    """`Order.release` 的答案：這一根要交給交易所的單，與送出那一刻的市場價格。"""

    order: "MarketOrder | LimitOrder"
    # 到達價（arrival price）：券商觸發時看到的市場價格。
    # bar模擬交易所拿它當基準（bar 內的時間不知道），實盤拿來算滑價。沒有條件的單是 None
    price: float | None


class Order:
    """
    所有委託的統稱。不能直接建，用下面的子類別。

    採宣告式：策略每根 bar 回傳它「現在想要」的委託，OMS 跟在外的單比對、送出差異
    （決策 #27）。所以策略不需要追蹤「上一根掛了什麼、成交了沒」，只要看 position。

    共同介面：`side` / `qty` / `tag`，加上由它們推出來的 `signed_qty` / `is_buy` / `slot`
    —— OMS 與 RiskManager 只用這些，不必知道是哪一種單。怎麼對齊網格（`aligned`）、
    這一根要送什麼到交易所（`release`）也是各種單自己的事。子類別用 frozen dataclass：
    不可變，又有 `__post_init__` 在建構時檢查。

    這裡只寫型別標註、不做成 dataclass：`TouchOrder` 的方向與口數是裡面那張單的，
    不能自己再存一份。
    """

    side: OrderSide
    qty: int  # 恆為正；方向由 side 表示
    tag: str

    def __new__(cls, *args, **kwargs):
        if cls is Order:
            raise TypeError(
                "Order 是統稱，用 MarketOrder / LimitOrder / TouchOrder / OCAOrder / ReservedOrder"
            )
        return super().__new__(cls)

    def __post_init__(self) -> None:
        if self.qty <= 0:
            raise ValueError(f"qty 必須為正：{self.qty}")

    @property
    def signed_qty(self) -> int:
        """帶號數量：買進為正、賣出為負。給 Account 記帳用。"""
        return self.side * self.qty

    @property
    def is_buy(self) -> bool:
        return self.side == OrderSide.BUY

    @property
    def is_conditional(self) -> bool:
        """券商的條件單：券商扣著，條件成立才送出。交易所看不到。"""
        return False

    @property
    def is_reserved(self) -> bool:
        """預約單：券商只在盤外收（`is_conditional` 也是 True）。"""
        return False

    @property
    def may_send(self) -> tuple["MarketOrder | LimitOrder", ...]:
        """
        這張單可能送到交易所的每一張（`release` 會送的）。風控與口數規則看這些 —— 一張單
        不一定只有一個方向。沒有條件的單就是自己。
        """
        return (self,)

    @property
    def slot(self) -> tuple[type, OrderSide]:
        """宣告式 diff 的身分：同一種單、同一個方向是同一張（決策 #27）。"""
        return type(self), self.side

    def aligned(self, snap: Snap) -> "Order":
        """
        委託價貼回「真的能成交的價位」—— 交易所只收跳動單位上的價格，實盤要客戶端自己取整。
        取整方向照決策 #13 的保守性原則選「對自己不利的那一邊」。沒有價格的單原樣回傳。
        """
        return self

    def capped(self, qty: int) -> "Order":
        """口數最多 `qty`（只減倉時砍到部位大小）。市價、限價直接換口數；包著別張單的換裡面那張。"""
        return replace(self, qty=min(self.qty, qty))

    def release(self, bar: Bar) -> Released | None:
        """這一根要送到交易所的單；還不送是 None。沒有條件的單就是自己。"""
        return Released(self, None)


@dataclass(frozen=True)
class MarketOrder(Order):
    """市價：下一根 bar 一定成交。"""

    side: OrderSide
    qty: int
    tag: str = ""


@dataclass(frozen=True)
class LimitOrder(Order):
    """限價：等價格「回來」找你（買在更低、賣在更高）。"""

    side: OrderSide
    qty: int
    price: float
    tag: str = ""

    def aligned(self, snap: Snap) -> "LimitOrder":
        # 限價買往下（掛更低 -> 更難成交）、限價賣往上
        return replace(self, price=snap(price=self.price, up=not self.is_buy))


class Cross(Enum):
    """觸價的方向：價格往上碰到（漲到UP）或往下碰到（跌到Down）觸發價。"""

    UP = "up"
    DOWN = "down"


@dataclass(frozen=True)
class TouchOrder(Order):
    """
    觸價：價格往 `cross` 的方向碰到 `trigger` 才送出 `order`。停損與觸價（MIT）是同一件事，
    差在方向跟買賣怎麼搭 —— 停損買、觸價賣（多單停利）是 UP；停損賣、觸價買是 DOWN。
    裡面放市價或限價。方向、口數、tag 都是裡面那張的。

    這是券商的服務 —— 期交所不收。券商扣著，觸發才把裡面那張交給交易所（決策 #38）。
    """

    trigger: float
    cross: Cross
    order: MarketOrder | LimitOrder

    def __post_init__(self) -> None:
        if not isinstance(self.order, (MarketOrder, LimitOrder)):
            raise TypeError(
                f"觸價後送的要是市價或限價，收到 {type(self.order).__name__}"
            )

    @property
    def side(self) -> OrderSide:
        return self.order.side

    @property
    def qty(self) -> int:
        return self.order.qty

    @property
    def tag(self) -> str:
        return self.order.tag

    @property
    def is_conditional(self) -> bool:
        return True

    @property
    def may_send(self) -> tuple["MarketOrder | LimitOrder", ...]:
        return (self.order,)

    @property
    def slot(self) -> tuple[type, OrderSide, Cross]:
        """同一個買賣方向的停損與停利（多單的跌到賣、漲到賣）是兩張，所以觸價方向也算身分。"""
        return type(self), self.side, self.cross

    def aligned(self, snap: Snap) -> "TouchOrder":
        # 漲到的往上取整（市場要漲到該價位才觸發，只能是下一個更高的網格點）、跌到的往下
        return replace(
            self,
            trigger=snap(price=self.trigger, up=self.cross is Cross.UP),
            order=self.order.aligned(snap),
        )

    def capped(self, qty: int) -> "TouchOrder":
        return replace(self, order=self.order.capped(qty))

    def release(self, bar: Bar) -> Released | None:
        """價格碰到 `trigger` 就送出裡面那張。跳空越過觸發價時，送出那一刻已經是開盤價。"""
        if self.cross is Cross.UP:
            if self.trigger <= bar.high:
                return Released(self.order, max(self.trigger, bar.open))
        elif bar.low <= self.trigger:
            return Released(self.order, min(self.trigger, bar.open))
        return None


@dataclass(frozen=True)
class OCAOrder(Order):
    """
    一組觸價（One-Cancels-All；兩腳就是 OCO）：一腳成立就送出它的單，其他腳作廢 —— 觸發就作廢，
    不等成交：腳都在券商，不必跟交易所協調撤單。整張由券商扣著，客戶端是一張單。

    `legs` 的順序就是優先順序：同一根有好幾腳成立時送第一個。bar 不知道誰先，所以停損排第一
    （保守）。沒有單一的方向、口數、tag（一腳買一腳賣也可以）—— 風控與口數規則看 `may_send`，
    成交帶的是那一腳的單。
    """

    legs: tuple[TouchOrder, ...]

    def __post_init__(self) -> None:
        if len(self.legs) < 2:
            raise ValueError(f"OCA 至少兩腳，一腳就用 TouchOrder：{self.legs}")
        for leg in self.legs:
            if not isinstance(leg, TouchOrder):
                raise TypeError(f"OCA 的每一腳要是觸價，收到 {type(leg).__name__}")

    @property
    def side(self) -> OrderSide:
        raise TypeError("OCA 沒有單一的方向，看 may_send")

    @property
    def qty(self) -> int:
        raise TypeError("OCA 沒有單一的口數，看 may_send")

    @property
    def tag(self) -> str:
        raise TypeError("OCA 沒有單一的 tag，成交帶的是那一腳的單")

    @property
    def is_conditional(self) -> bool:
        return True

    @property
    def may_send(self) -> tuple["MarketOrder | LimitOrder", ...]:
        return tuple(o for leg in self.legs for o in leg.may_send)

    @property
    def slot(self) -> tuple[type, tuple]:
        """每一腳的槽位合起來：同樣結構、只是價位變了的 OCA 是同一張（改單）。"""
        return type(self), tuple(leg.slot for leg in self.legs)

    def aligned(self, snap: Snap) -> "OCAOrder":
        return replace(self, legs=tuple(leg.aligned(snap) for leg in self.legs))

    def capped(self, qty: int) -> "OCAOrder":
        return replace(self, legs=tuple(leg.capped(qty) for leg in self.legs))

    def release(self, bar: Bar) -> Released | None:
        """照順序，第一個成立的那一腳送出它的單。"""
        for leg in self.legs:
            if (released := leg.release(bar)) is not None:
                return released
        return None


@dataclass(frozen=True)
class ReservedOrder(Order):
    """
    預約單：盤外送到券商，券商扣著，下一節開盤才把 `order` 交給交易所。送出之後就是那一節的
    一般單，收盤失效。日線收完才決策、送單一定在盤外，要隔天開盤成交就用它。

    這是券商的服務 —— 盤中不收。裡面放市價或限價，方向、口數、tag 都是裡面那張的。
    """

    order: MarketOrder | LimitOrder

    def __post_init__(self) -> None:
        if not isinstance(self.order, (MarketOrder, LimitOrder)):
            raise TypeError(f"預約的要是市價或限價，收到 {type(self.order).__name__}")

    @property
    def side(self) -> OrderSide:
        return self.order.side

    @property
    def qty(self) -> int:
        return self.order.qty

    @property
    def tag(self) -> str:
        return self.order.tag

    @property
    def is_conditional(self) -> bool:
        return True

    @property
    def is_reserved(self) -> bool:
        return True

    @property
    def may_send(self) -> tuple["MarketOrder | LimitOrder", ...]:
        return (self.order,)

    def aligned(self, snap: Snap) -> "ReservedOrder":
        return replace(self, order=self.order.aligned(snap))

    def capped(self, qty: int) -> "ReservedOrder":
        return replace(self, order=self.order.capped(qty))

    def release(self, bar: Bar) -> Released | None:
        """
        扣著之後看到的第一根就送出：只在盤外收、盤外沒有 bar，所以第一根一定是下一節開盤
        （休市日本來就沒有 bar）。
        """
        return Released(self.order, bar.open)
