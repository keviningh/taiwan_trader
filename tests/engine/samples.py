"""引擎測試共用的兩個合約，和一份給定的行情。"""

from datetime import date

from common.sessions import DatedSection
from engine.messages.market import Trade
from engine.reference.instrument import Instrument
from engine.source.replay.trade_reader import TradeReader
from tests.samples import CALENDAR, CATALOG

TX = Instrument.load("TAIFEX.TX.202608", CATALOG, CALENDAR)
STOCK = Instrument.load("TWSE.STK.2330", CATALOG, CALENDAR)


class GivenTrades(TradeReader):
    """照給的成交播，不讀檔。"""

    def __init__(self, trades: list[Trade]) -> None:
        self._trades = trades

    def trades(
        self, symbol: str, day: date, sections: list[DatedSection]
    ) -> list[Trade]:
        return [t for t in self._trades if t.trading_date == day]

    def days(self, symbol: str) -> list[date]:
        return sorted({t.trading_date for t in self._trades})
