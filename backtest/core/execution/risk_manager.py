"""
風控層：自己的紀律，不是市場規則 —— 上實盤時原封不動。風控只做判斷，動手的是 `OrderManager`：

    restriction   這一刻有什麼限制（收盤前只准減倉、要平倉），OMS 照它改寫意圖、撤單、平倉
    check         一張新單或改單收不收（部位上限，決策 #29），OMS 照它擋下請求

改意圖與擋請求的效果不同：意圖裡拿掉的單等於沒宣告，在外的會被撤掉；被 `check` 擋下的只是這次沒送，
在外的舊單留著。保證金（`MarginRule`）兩種都用；單日虧損（`DailyLossLimit`）只用限制。[L.5] 的 kill switch
也放這裡。幾條規則同時有限制時取最嚴的：平倉 > 停機 > 只准減倉。

單日虧損要記「今天開始時的權益」，所以 `RiskManager` 有狀態：一場回測用一個。
"""

from datetime import date, datetime, timedelta
from enum import Enum
from typing import NamedTuple

from core.account import Account
from core.execution.client_order import ClientOrder
from core.instrument import Section
from model.market import PriceRange
from model.order import Order


class FlatBeforeClose(NamedTuple):
    """
    收盤前要空手：離這一節收盤 `no_new_within` 以內只准減倉，`flatten_within` 以內整份換成平倉單。
    只套用 `sections` 裡的節（products.json 的節名字，例如 {"day", "night"} 就是哪一節都不留倉）。
    離收盤多久看那一天那一節實際的收盤（`Section.close`，結算日日盤 13:30）。
    """

    sections: frozenset[str]
    no_new_within: timedelta
    flatten_within: timedelta


class MarginRule(NamedTuple):
    """
    保證金的自我紀律：門檻比券商的代沖銷線（約 25%）嚴，平常就碰不到那條線。只用一個量 ——
    風險指標 = 權益 ÷ 佔用的原始保證金，佔用 = |部位| × `per_contract`。

    持倉時每一筆都看：權益用上一筆最不利的價（多單看低、空單看高），經過就算。空手時權益連一口都開不了
    就停機 —— 空手的權益不會變、又不模擬入金，之後不可能再交易。下單前看新單全部成交後的最壞部位，
    權益用最新價，在外的單照樣預扣。
    """

    per_contract: float  # 每口原始保證金，呼叫端給 instrument.spec.initial_margin
    no_new_below: float  # 風險指標低於這個：只准減倉，新單也不收（1.0 = 100%）
    flatten_below: float  # 風險指標低於這個：平倉


class DailyLossLimit(NamedTuple):
    """
    一個交易日最多賠多少元（夜盤屬於隔天的交易日）。虧損 = 今天開始時的權益 − 現在的權益，現在的權益
    跟保證金一樣用上一筆最不利的價。超過一次，今天就結束：有部位就平倉，空手就停機，到換交易日才解除 ——
    平倉成交在低點之後、虧損可能回到線內，不記住的話平完又進場、一天被平好幾次。
    今天開始時的權益是換日後第一次檢查時、用上一筆（前一個交易日最後）的價格算的權益。
    """

    max_loss: float


class Limit(Enum):
    """部位這一刻只能怎麼動。"""

    REDUCE_ONLY = "reduce_only"  # 只准減倉：開倉的單拿掉，減倉的口數不超過部位
    HALT = "halt"  # 停機：撤掉在外的單、不送新單，引擎不叫策略；部位留著
    FLATTEN = "flatten"  # 要平倉：撤掉其他單，送一張市價平倉單


class Restriction(NamedTuple):
    """`restriction` 的答案。"""

    limit: Limit
    reason: str  # 為什麼，記進 blocked
    tag: str  # 平倉單帶的 tag，交易明細看得出為什麼出場


class _DayEquity(NamedTuple):
    """單日虧損看的那一天：哪個交易日、開始時的權益、到目前最大的虧損。"""

    date: date
    start_equity: float  # 換日後第一次檢查時的權益（用前一個交易日最後的價格）
    # 用最不利的價算，只會變大：超過上限一次就一直超過，平倉後虧損回到線內也不解除
    worst_loss: float = 0.0


class RiskManager:
    def __init__(
        self,
        *,
        max_position: int | None = None,
        flat_before_close: FlatBeforeClose | None = None,
        margin: MarginRule | None = None,
        daily_loss: DailyLossLimit | None = None,
    ) -> None:
        _check_rules(max_position, flat_before_close, margin, daily_loss)
        self.max_position = max_position  # 最壞情況的部位絕對值上限
        self.flat_before_close = flat_before_close
        self.margin = margin
        self.daily_loss = daily_loss
        self._day_equity: _DayEquity | None = None  # 單日虧損；還沒看過任何一天是 None

    def restriction(
        self,
        account: Account,
        section: Section | None,
        now: datetime,
        *,
        prices: PriceRange,
        trading_date: date,
    ) -> Restriction | None:
        """
        這一刻有什麼限制，沒有是 None。`section` 是 `now` 所在的那一節（收盤那一刻也算，
        Instrument.section_at），`trading_date` 是 `now` 屬於的交易日。`account` 與 `prices`（上一筆處理完的價格）
        給看部位、權益的規則用。
        """
        return _strictest(
            [
                self._before_close(section, now),
                self._margin_restriction(account, prices),
                self._daily_loss_restriction(account, prices, trading_date),
            ]
        )

    def _before_close(
        self, section: Section | None, now: datetime
    ) -> Restriction | None:
        """收盤前：只准減倉，再近一點就平倉。"""
        rule = self.flat_before_close
        if rule is None or section is None or section.name not in rule.sections:
            return None

        left = section.close - now  # 收盤那一刻是 0
        if left <= rule.flatten_within:
            return Restriction(Limit.FLATTEN, "收盤前平倉", "flat_before_close")
        if left <= rule.no_new_within:
            return Restriction(Limit.REDUCE_ONLY, "收盤前不開新倉", "flat_before_close")
        return None

    def _margin_restriction(
        self, account: Account, prices: PriceRange
    ) -> Restriction | None:
        """
        保證金：風險指標用最不利的價算，低了只准減倉，再低就平倉。空手沒有佔用，但權益連一口都開不了就停機。
        """
        rule = self.margin
        if rule is None:
            return None

        position = account.position
        if position == 0:
            level = account.equity(prices.last) / rule.per_contract
            if level < rule.no_new_below:
                reason = f"空手、開一口的風險指標 {level:.1%} 低於 {rule.no_new_below:.1%}，停機"
                return Restriction(Limit.HALT, reason, "margin")
            return None

        adverse = prices.low if position > 0 else prices.high
        level = account.equity(adverse) / (abs(position) * rule.per_contract)
        if level < rule.flatten_below:
            reason = f"風險指標 {level:.1%} 低於 {rule.flatten_below:.1%}，平倉"
            return Restriction(Limit.FLATTEN, reason, "margin")
        if level < rule.no_new_below:
            reason = f"風險指標 {level:.1%} 低於 {rule.no_new_below:.1%}，不開新倉"
            return Restriction(Limit.REDUCE_ONLY, reason, "margin")
        return None

    def _daily_loss_restriction(
        self, account: Account, prices: PriceRange, trading_date: date
    ) -> Restriction | None:
        """單日虧損：超過一次就記到換交易日，有部位就平倉、空手就停機。換交易日先重設基準。"""
        rule = self.daily_loss
        if rule is None:
            return None

        day = self._day_equity
        if day is None or day.date != trading_date:  # 換交易日：整組重設
            day = _DayEquity(trading_date, account.equity(prices.last))

        position = account.position
        if position == 0:
            price = prices.last
        else:
            price = prices.low if position > 0 else prices.high
        loss = day.start_equity - account.equity(price)
        day = day._replace(worst_loss=max(day.worst_loss, loss))
        self._day_equity = day
        if day.worst_loss < rule.max_loss:
            return None

        reason = f"今天虧損最多 {day.worst_loss:,.0f}，超過 {rule.max_loss:,.0f}"
        if position:
            return Restriction(Limit.FLATTEN, f"{reason}，平倉", "daily_loss")
        return Restriction(Limit.HALT, f"{reason}，停機到換交易日", "daily_loss")

    def check(
        self,
        order: Order,
        others: list[ClientOrder],
        account: Account,
        *,
        prices: PriceRange,
    ) -> str:
        """
        回傳擋下的理由，空字串表示通過。`account` 只讀，部位與之後的保證金都從它看，權益用 `prices`。

        部位上限與保證金都看**最壞情況**：這張單可能送出的每一張（`Order.may_send`）各算一次 ——
        現有部位 + 其他在外委託在同方向最大的那一張 + 這一張，全部成交。任何一種超過上限（或風險指標
        低於 `no_new_below`）、而且比沒有這張單時更糟就擋下整張。只擋會讓最壞情況變大的 —— 部位已經
        超限時，減倉的單照樣放行。
        """
        limit, rule = self.max_position, self.margin
        for qty in (o.signed_qty for o in order.may_send):
            base = account.position + _worst_same_side(others, qty > 0)
            before, after = abs(base), abs(base + qty)
            if after <= before:
                continue
            if limit is not None and after > limit:
                return f"最壞部位 {after} 超過上限 {limit}"
            if rule is not None:
                level = account.equity(prices.last) / (after * rule.per_contract)
                if level < rule.no_new_below:
                    return f"最壞部位 {after} 口時風險指標 {level:.1%} 低於 {rule.no_new_below:.1%}"
        return ""


def _check_rules(
    max_position: int | None,
    rule: FlatBeforeClose | None,
    margin: MarginRule | None,
    daily_loss: DailyLossLimit | None,
) -> None:
    """
    規則本身合不合理（建構時就擋）：部位上限要為正；收盤前平倉至少要套用一節，平倉時段要在
    不開新倉的時段裡面；保證金每口要為正，平倉的門檻要低於不開新倉的；單日虧損上限要為正。
    沒開的規則（None）不檢查。跟商品、base 週期合不合是引擎建構時檢查。
    """
    if max_position is not None and max_position <= 0:
        raise ValueError(f"max_position 必須為正：{max_position}")

    if rule is not None:
        if not rule.sections:
            raise ValueError("flat_before_close 至少要套用一節")
        if not timedelta(0) < rule.flatten_within <= rule.no_new_within:
            raise ValueError(f"要 0 < flatten_within <= no_new_within：{rule}")

    if margin is not None:
        if margin.per_contract <= 0:
            raise ValueError(f"margin.per_contract 必須為正：{margin.per_contract}")
        if not 0 < margin.flatten_below < margin.no_new_below:
            raise ValueError(f"要 0 < flatten_below < no_new_below：{margin}")

    if daily_loss is not None and daily_loss.max_loss <= 0:
        raise ValueError(f"daily_loss.max_loss 必須為正：{daily_loss.max_loss}")


# 由鬆到嚴。停機比只准減倉嚴（連減倉也不送）；平倉比停機嚴 —— 要平的部位先平掉，空手之後才停
_STRICTNESS = (Limit.REDUCE_ONLY, Limit.HALT, Limit.FLATTEN)


def _strictest(restrictions: list[Restriction | None]) -> Restriction | None:
    """最嚴的那個，一樣嚴取前面的。都沒有是 None。"""
    strictest = None
    for r in restrictions:
        if r is None:
            continue
        if strictest is None or (
            _STRICTNESS.index(r.limit) > _STRICTNESS.index(strictest.limit)
        ):
            strictest = r
    return strictest


def _worst_same_side(others: list[ClientOrder], buy: bool) -> int:
    """在外委託往這個方向最多加多少：每張取它可能送出的單裡，同方向口數最大的那張。"""
    total = 0
    for w in others:
        if not w.is_open:
            continue
        qtys = [o.signed_qty for o in w.order.may_send if (o.signed_qty > 0) is buy]
        total += max(qtys, key=abs, default=0)
    return total
