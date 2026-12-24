"""
期貨合約怎麼到期，純計算、不連網。規則在 products.json 的 `expiries` 表（商品用 `expiry` 引用）：
每個月第 nth_in_month 個 weekday，遇到非交易日順延到下一個交易日。

怎麼把各月合約接成連續合約（HOT）不在這裡 —— 那是 market_updater 建 rollovers.json 的做法，見 reference/rollover.py。

月份一律用該月 1 號的 date 表示（日不管）。
"""

from datetime import date, timedelta

from common.calendar import TradingCalendar
from common.products import Product, ProductCatalog
from common.symbol import Symbol


def add_months(month: date, n: int) -> date:
    # 月份先 -1 換成 0 ~ 11 才能用 // 和 % 拆回年月（不 -1 的話 12 月會變成隔年 0 月），拆完再 +1
    i = month.year * 12 + month.month - 1 + n
    return date(i // 12, i % 12 + 1, 1)


class ContractRules:
    """
    一個期貨商品的合約到期規則。`spec` 是 ProductCatalog.get 的結果，`calendar` 要是商品設定的那份日曆；不是期貨會報錯。
    """

    def __init__(
        self, catalog: ProductCatalog, spec: Product, calendar: TradingCalendar
    ) -> None:
        if calendar.market != spec.calendar:
            raise ValueError(
                f"{spec.key} 用的是 {spec.calendar} 日曆，傳進來的是 {calendar.market}"
            )
        self.spec = spec
        self.expiry = catalog.expiry_of(spec)
        self.calendar = calendar

    def symbol(self, month: date) -> Symbol:
        """`month` 的合約代號，例如 TAIFEX.TX.202611。"""
        return Symbol(self.spec.exchg, self.spec.product, f"{month:%Y%m}")

    def expiry_date(self, month: date) -> date:
        """`month` 合約的到期日，指最後交易日（台指期的最後交易日也就是最後結算日）。"""
        d = self._scheduled(month)
        return (
            d if self.calendar.is_trading_day(d) else self.calendar.next_trading_day(d)
        )

    def front_month(self, d: date) -> date:
        """`d` 該日期的所屬的合約, 也是近月合約"""
        # 順延只會往後：規則上的日期已經 >= d 就一定還沒到期，不用查日曆（明年的休市日表可能還沒公布）
        month = d.replace(day=1)
        while self._scheduled(month) < d and self.expiry_date(month) < d:
            month = add_months(month, 1)
        return month

    def _scheduled(self, month: date) -> date:
        """規則上的到期日（還沒順延）：`month` 第 nth_in_month 個 weekday。"""
        first = month.replace(day=1)
        # Python 的 % 在除數為正時結果一定是 0 ~ 6（-2 % 7 = 5），剛好是「往後幾天到那個星期」；
        # C / C++ 的 -2 % 7 是 -2，照搬會錯
        first_match = first + timedelta(
            days=(self.expiry.weekday - first.weekday()) % 7
        )
        return first_match + timedelta(weeks=self.expiry.nth_in_month - 1)
