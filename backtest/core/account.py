"""
記帳：持倉、已實現/未實現損益、手續費、交易明細。

這裡刻意不認識 Bar、也不認識任何市場資料——成交價是由 engine 依它的執行假設決定好、
再告訴 Account 的。所以之後不管執行假設怎麼改（滑價、延遲、限價單），這個檔案都不用動。

Account 擁有「狀態轉換」（開倉 → 持有 → 平倉），engine 決定「什麼時候、什麼價格」。
不做成純被動的資料容器，是因為底下這幾條等式必須永遠成立，得由它自己保證：

    cash     = initial_capital + realized - fee
    position = 所有未平倉批次的帶號口數總和
    equity   = cash + unrealized(現價)

如果讓外面直接改欄位，維護這些等式的責任就會散落各處。
"""

import json
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from common.products import TaxRates

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FEE_PLANS_PATH = PROJECT_ROOT / "storage" / "reference" / "fee_plans.json"


class Commission(NamedTuple):
    """
    手續費：券商給帳戶的條件，來自 fee_plans.json（帳戶用哪個收費方案就讀哪一個）。
    **不分開倉平倉**（台指期與台股都是買賣同價），見 Design 決策 #16。
    """

    amount: float
    by_volume: bool  # True：`amount` 是元/口（期貨）。False：是成交金額的比率（股票）

    @classmethod
    def load(cls, fee_plan: str, key: str) -> "Commission":
        """某個收費方案、某個商品（`key` 例如 "TAIFEX.TX"）的手續費。"""
        data = json.loads(FEE_PLANS_PATH.read_text(encoding="utf-8"))
        if fee_plan not in data:
            raise KeyError(f"fee_plans.json 沒有 {fee_plan}")
        if key not in data[fee_plan]:
            raise KeyError(f"fee_plans.json 的 {fee_plan} 沒有 {key}")
        entry = data[fee_plan][key]
        return cls(amount=entry["commission"], by_volume=entry["commission_by_volume"])


class Lot(NamedTuple):
    """
    一「批」未平倉的部位——同一次成交建立的持倉。
    """

    qty: int
    entry_dt: datetime
    entry_price: float
    commission: float  # 開倉手續費
    tax: float  # 開倉交易稅
    tag: str = ""  # 開倉那張委託的標籤
    order_id: int | None = None  # 開倉那張委託

    @property
    def fee(self) -> float:
        """開倉總費用。部分平倉時兩個欄位各自按比例攤分，所以這個和也會跟著攤。"""
        return self.commission + self.tax


class Trade(NamedTuple):
    """一趟完整的來回。能出現在 Account.trades 裡就代表它已經結束了。"""

    qty: int  # 帶號：正為多、負為空
    entry_dt: datetime
    entry_price: float
    exit_dt: datetime
    exit_price: float
    commission: float  # 這一趟的手續費（開 + 平）
    tax: float  # 這一趟的交易稅（開 + 平）
    gross_pnl: float  # 「毛」損益，未扣費用；淨損益 = gross_pnl - fee
    entry_tag: str = ""
    exit_tag: str = ""
    entry_order_id: int | None = None
    exit_order_id: int | None = None

    @property
    def fee(self) -> float:
        """總費用 = 手續費 + 交易稅。分開記：稅照商品（`TaxRates`），手續費照帳戶的券商（`Commission`）。"""
        return self.commission + self.tax


class Account:
    def __init__(
        self,
        initial_capital: float,
        *,
        multiplier: float,
        tax: TaxRates,
        commission: Commission,
    ) -> None:
        """`multiplier` 是契約乘數（TX = 200、股票 = 1）；稅率是商品的（法律規定），手續費是帳戶的（券商）。"""
        self._initial_capital = initial_capital
        self._multiplier = multiplier
        self._tax_rates = tax
        self._commission_terms = commission

        self._realized = 0.0  # 累計「毛」損益（未扣費用）
        self._commission = 0.0  # 手續費
        self._tax = 0.0  # 稅
        self._lots: list[Lot] = []
        self._trades: list[Trade] = []

    @property
    def initial_capital(self) -> float:
        return self._initial_capital

    @property
    def realized(self) -> float:
        """累計已實現「毛」損益。"""
        return self._realized

    @property
    def commission(self) -> float:
        """累計手續費（不含稅）。"""
        return self._commission

    @property
    def tax(self) -> float:
        """累計交易稅。"""
        return self._tax

    @property
    def fee(self) -> float:
        """總費用 = 手續費 + 交易稅。權益等式用的是這個。"""
        return self._commission + self._tax

    @property
    def trades(self) -> list[Trade]:
        return self._trades

    @property
    def cash(self) -> float:
        return self._initial_capital + self._realized - self.fee

    @property
    def position(self) -> int:
        """目前部位（口數，正多負空）。沒持倉時為 0。"""
        return sum(lot.qty for lot in self._lots)

    def unrealized(self, price: float) -> float:
        """把目前所有批次用 `price` 評價的浮動損益總和；沒持倉時為 0。"""
        return sum(self._lot_pnl(lot, price) for lot in self._lots)

    def equity(self, price: float) -> float:
        return self.cash + self.unrealized(price)

    # ---- 狀態轉換 ----

    def apply_fill(
        self,
        dt: datetime,
        price: float,
        qty: int,
        notional_price: float | None = None,
        tag: str = "",
        order_id: int | None = None,
    ) -> None:
        """
        套用一筆成交：帶號 `qty` 口在 `price` 成交。

        歸結起來只有兩種操作：
          同向（或空手）→ 新增一批
          反向          → 從最早的批次開始配對消化；沒消化完的就是反手，再新增一批

        `notional_price` 是**計費**用的合約金額基礎價，`None` 表示跟 `price` 相同。
        兩者會不同是因為 `price` 可能是復權過的（損益要跨換月連續），但費用按真實
        成交金額課。engine 負責換算 —— Account 不知道復權這回事（決策 #6）。
        """
        if qty == 0:
            raise ValueError("qty cannot be 0")
        if notional_price is None:
            notional_price = price

        current = self.position
        if current == 0 or current * qty > 0:
            self._add_lot(dt, price, qty, notional_price, tag, order_id)
            return

        leftover = self._reduce_lots(dt, price, qty, notional_price, tag, order_id)
        if leftover != 0:
            self._add_lot(dt, price, leftover, notional_price, tag, order_id)

    def _add_lot(
        self,
        dt: datetime,
        price: float,
        qty: int,
        notional: float,
        tag: str = "",
        order_id: int | None = None,
    ) -> None:
        """
        新增一批持倉（開倉或加碼）。

        `Lot.fee` 存的是這批的**開倉總費用**（手續費 + 稅），之後平倉時會按比例攤分。
        稅隨成交價浮動，所以不同批次的 fee 不會相等 —— 這也是為什麼 [0.2] 的守恆
        不變式不能再寫成 `commission × |position|` 那種封閉形式。
        """
        commission = self._commission_for(notional, qty)
        tax = self._tax_for(notional, qty)
        self._lots.append(
            Lot(
                qty=qty,
                entry_dt=dt,
                entry_price=price,
                commission=commission,
                tax=tax,
                tag=tag,
                order_id=order_id,
            )
        )
        self._commission += commission
        self._tax += tax

    def _reduce_lots(
        self,
        dt: datetime,
        price: float,
        qty: int,
        notional: float,
        tag: str = "",
        order_id: int | None = None,
    ) -> int:
        """
        用反向的 `qty` 從最早的批次開始 FIFO 配對，回傳「沒消化完」的量。
        """

        # remaining：這筆成交還沒配對掉的量。帶號，且必與部位反向。
        remaining = qty
        while self._lots and remaining != 0:
            lot = self._lots[0]
            # matched：這批與這筆成交「共同」有幾口。無號。
            matched = min(abs(lot.qty), abs(remaining))
            ratio = matched / abs(lot.qty)

            # closed_qty：matched 掛回【批次】的號，不是成交的號。
            # _lot_pnl 靠這個號讓空單在跌的時候賺；查稅率時要 -closed_qty 翻回成交方向。
            closed_qty = matched if lot.qty > 0 else -matched
            # 開倉費用按比例攤給平掉的這部分，手續費與稅各自攤。
            entry_commission = lot.commission * ratio
            entry_tax = lot.tax * ratio

            exit_commission = self._commission_for(notional, matched)
            # 平倉的成交方向跟持倉相反：平多是賣、平空是買。稅率因此可能不同
            # （台股只有賣出課證交稅），所以要用平倉那一筆的方向去查。
            # 平掉「同一天開的」部位 -> 當沖。股票的交易日就是日曆日，所以直接比 date()
            # 就夠了，不需要把 engine 的交易日邏輯（夜盤算隔天）搬進來。
            same_day = lot.entry_dt.date() == dt.date()
            exit_tax = self._tax_for(notional, -closed_qty, daytrade=same_day)

            trade = Trade(
                qty=closed_qty,
                entry_dt=lot.entry_dt,
                entry_price=lot.entry_price,
                exit_dt=dt,
                exit_price=price,
                commission=entry_commission + exit_commission,
                tax=entry_tax + exit_tax,
                gross_pnl=self._lot_pnl(lot._replace(qty=closed_qty), price),
                entry_tag=lot.tag,
                exit_tag=tag,
                entry_order_id=lot.order_id,
                exit_order_id=order_id,
            )
            self._trades.append(trade)
            self._realized += trade.gross_pnl
            self._commission += exit_commission
            self._tax += exit_tax

            if matched == abs(lot.qty):
                self._lots.pop(0)
            else:
                self._lots[0] = lot._replace(
                    qty=lot.qty - closed_qty,
                    commission=lot.commission - entry_commission,
                    tax=lot.tax - entry_tax,
                )

            # closed_qty 與 remaining 恆反號，所以這個加法是在減絕對值。
            remaining += closed_qty
        return remaining

    def _commission_for(self, notional: float, qty: int) -> float:
        """
        一筆成交的手續費。`notional` 是合約金額基礎價（見 `apply_fill`）。
        """
        terms = self._commission_terms
        if terms.by_volume:
            return terms.amount * abs(qty)
        return abs(qty) * notional * self._multiplier * terms.amount

    def _tax_for(
        self, notional: float, signed_qty: int, daytrade: bool = False
    ) -> float:
        """
        一筆成交的交易稅。按**成交金額**計，方向決定用哪個稅率。
        `notional` 是合約金額基礎價（見 `apply_fill`）。
        """
        if signed_qty > 0:
            rate = self._tax_rates.buy
        elif daytrade:
            rate = self._tax_rates.sell_daytrade
        else:
            rate = self._tax_rates.sell
        return abs(signed_qty) * notional * self._multiplier * rate

    def _lot_pnl(self, lot: Lot, price: float) -> float:
        """
        把一批持倉用 `price` 評價，回傳「毛」損益（不扣手續費）。
        """
        return (price - lot.entry_price) * lot.qty * self._multiplier
