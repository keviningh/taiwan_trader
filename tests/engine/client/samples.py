"""策略端測試共用的狀況：台指期 2026-07-07 的日盤，08:45 到 13:45。"""

from datetime import date, datetime

from common.sessions import DatedSection
from engine.client.shared.situation import Situation
from engine.reference.instrument import Instrument

DAY = date(2026, 7, 7)
OPEN, CLOSE = datetime(2026, 7, 7, 8, 45), datetime(2026, 7, 7, 13, 45)
DAY_SECTION = DatedSection("day", OPEN, CLOSE)


def at(hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(2026, 7, 7, hour, minute, second)


def situation(
    instrument: Instrument,
    now: datetime,
    position: int,
    equity: float,
    price: float | None,
    section: DatedSection | None,
    trading_date: date = DAY,
) -> Situation:
    return Situation(
        now, trading_date, section, position, equity, price, instrument.spec
    )
