"""
期貨合約怎麼到期，純計算、不連網：每個月第 nth_in_month 個 weekday，遇到非交易日順延到下一個交易日。
規則是商品的 `expiry_rule`。月份一律用該月 1 號的 date 表示（日不管）。
"""

from datetime import date, timedelta

from common.calendar import TradingCalendar
from common.products import ProductSpec
from common.symbol import Symbol


def add_months(month: date, n: int) -> date:
    # 月份先 -1 換成 0 ~ 11 才能用 // 和 % 拆回年月，拆完再 +1
    i = month.year * 12 + month.month - 1 + n
    return date(i // 12, i % 12 + 1, 1)


class ContractRules:
    """
    一個期貨商品的合約：代號、到期日、近月。`calendar` 要是商品設定的那份日曆；不是期貨會報錯。
    """

    def __init__(self, spec: ProductSpec, calendar: TradingCalendar) -> None:
        if calendar.name != spec.calendar_name:
            raise ValueError(
                f"{spec.key} uses calendar {spec.calendar_name}, got {calendar.name}"
            )
        if spec.expiry_rule is None:
            raise ValueError(f"{spec.key} has no expiry rule (not a future)")
        self.spec = spec
        self.expiry_rule = spec.expiry_rule
        self.calendar = calendar

    def symbol(self, month: date) -> Symbol:
        """`month` 的合約代號，例如 TAIFEX.TX.202611。"""
        return Symbol(self.spec.exchange, self.spec.product, f"{month:%Y%m}")

    def expiry_date(self, month: date) -> date:
        """`month` 合約的到期日，指最後交易日（台指期的最後交易日也就是最後結算日）。"""
        d = self._scheduled(month)
        return (
            d if self.calendar.is_trading_day(d) else self.calendar.next_trading_day(d)
        )

    def front_month(self, d: date) -> date:
        """`d` 那天的近月合約，到期日當天還是它。"""
        # 順延只會往後：規則上的日期已經 >= d 就一定還沒到期，不用查日曆（明年的休市日表可能還沒公布）
        month = d.replace(day=1)
        while self._scheduled(month) < d and self.expiry_date(month) < d:
            month = add_months(month, 1)
        return month

    def _scheduled(self, month: date) -> date:
        """規則上的到期日（還沒順延）：`month` 第 nth_in_month 個 weekday。"""
        first = month.replace(day=1)
        # Python 的 -2 % 7 是 5，剛好是「往後幾天到那個星期」；C++ 是 -2，照搬會錯
        first_match = first + timedelta(
            days=(self.expiry_rule.weekday - first.weekday()) % 7
        )
        return first_match + timedelta(weeks=self.expiry_rule.nth_in_month - 1)
