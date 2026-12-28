"""
一個合約的全部規格。組裝時每個合約建一個，發給要用的元件：其他地方不拆代號、不查商品目錄，日曆也跟它拿。
手續費看帳戶用哪個收費方案，不在這裡，見 fees.py。
"""

from datetime import date, datetime

from common.calendar import TradingCalendar
from common.products import ProductCatalog, ProductSpec
from common.sessions import DatedSection, ProductSessions
from common.symbol import Symbol


class Instrument:
    def __init__(
        self, symbol: str, spec: ProductSpec, calendar: TradingCalendar
    ) -> None:
        """`symbol` 是具體的合約（TAIFEX.TX.202608、TWSE.STK.2330）；連續合約（HOT）會報錯。"""
        self._parsed = Symbol.parse(symbol)
        self._sessions = ProductSessions(spec, calendar)
        self.symbol = symbol
        self.calendar = calendar
        self.spec = spec  # 乘數、跳動、稅率、保證金、一張單的數量上限
        # 最後交易日的收盤；不會到期的（股票）是 None
        self.expires_at: datetime | None = self._sessions.expiry_close(self._parsed)

    @classmethod
    def load(
        cls, symbol: str, catalog: ProductCatalog, calendar: TradingCalendar
    ) -> "Instrument":
        """從代號查出商品規格。"""
        parsed = Symbol.parse(symbol)
        return cls(symbol, catalog.get(parsed.exchange, parsed.product), calendar)

    def sections_on(self, day: date) -> list[DatedSection]:
        """交易日 `day` 的每一節幾點開、幾點收，照時間排（結算日日盤 13:30 收）。不是交易日、已經到期都報錯。"""
        return self._sessions.sections_on(self._parsed, day)

    def __repr__(self) -> str:
        return f"Instrument({self.symbol})"
