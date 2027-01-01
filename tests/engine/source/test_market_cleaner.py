"""不能用的成交丟掉、漏掉的收盤補上、重複的開盤不理。"""

from datetime import date, datetime

import pytest

from engine.messages.market import Status, StatusKind, Trade
from engine.source.market_cleaner import Cleaned, MarketCleaner

SYMBOL, DAY = "TAIFEX.TX.202608", date(2026, 7, 7)
NIGHT_OPEN, NIGHT_CLOSE = datetime(2026, 7, 6, 15), datetime(2026, 7, 7, 5)
DAY_OPEN, DAY_CLOSE = datetime(2026, 7, 7, 8, 45), datetime(2026, 7, 7, 13, 45)

OPEN_NIGHT = Status(NIGHT_OPEN, SYMBOL, DAY, StatusKind.OPEN, "night", NIGHT_CLOSE)
CLOSE_NIGHT = Status(NIGHT_CLOSE, SYMBOL, DAY, StatusKind.CLOSE, "night", None)
OPEN_DAY = Status(DAY_OPEN, SYMBOL, DAY, StatusKind.OPEN, "day", DAY_CLOSE)
CLOSE_DAY = Status(DAY_CLOSE, SYMBOL, DAY, StatusKind.CLOSE, "day", None)


def trade(dt: datetime, price: float = 20_000, volume: float = 1) -> Trade:
    return Trade(dt, SYMBOL, DAY, price, volume)


def test_normal_day_passes_untouched():
    cleaner = MarketCleaner()
    items = [
        Status(NIGHT_OPEN, SYMBOL, DAY, StatusKind.DAY_CHANGE, None, None),
        OPEN_NIGHT,
        trade(NIGHT_OPEN),
        trade(NIGHT_CLOSE),  # 收盤那一刻還算
        CLOSE_NIGHT,
        OPEN_DAY,
        CLOSE_DAY,
        trade(DAY_CLOSE),  # 收盤後才到的
    ]
    for item in items:
        assert cleaner.clean(item) == Cleaned([item], dropped="")


def test_small_price_and_volume_are_fine():
    cleaner = MarketCleaner()
    cleaner.clean(OPEN_DAY)
    small = trade(DAY_OPEN, price=0.5, volume=0.5)
    assert cleaner.clean(small).items == [small]


@pytest.mark.parametrize("price, volume", [(0, 1), (-5, 1), (100, 0), (100, -1)])
def test_price_or_volume_not_positive_is_dropped(price, volume):
    cleaner = MarketCleaner()
    cleaner.clean(OPEN_DAY)
    items, dropped = cleaner.clean(trade(DAY_OPEN, price=price, volume=volume))
    assert items == []
    assert dropped == "price or volume is not positive, dropped"


def test_trade_outside_the_latest_section_is_dropped():
    cleaner = MarketCleaner()
    assert cleaner.clean(trade(DAY_OPEN)).items == []  # 還沒開盤過
    cleaner.clean(OPEN_NIGHT)
    cleaner.clean(CLOSE_NIGHT)
    cleaner.clean(OPEN_DAY)
    for dt in (NIGHT_CLOSE, datetime(2026, 7, 7, 13, 45, 1)):
        assert cleaner.clean(trade(dt)) == Cleaned([], "outside the section, dropped")


def test_repeated_open_is_ignored():
    cleaner = MarketCleaner()
    assert cleaner.clean(OPEN_DAY).items == [OPEN_DAY]
    assert cleaner.clean(OPEN_DAY).items == []


def test_missing_close_is_filled_in_before_the_next_open():
    cleaner = MarketCleaner()
    cleaner.clean(OPEN_NIGHT)
    assert cleaner.clean(OPEN_DAY).items == [CLOSE_NIGHT, OPEN_DAY]
