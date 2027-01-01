"""指標跟手算的一樣。"""

from datetime import date, datetime

import pytest

from engine.data_series.indicators.kd import kd
from engine.data_series.indicators.macd import macd
from engine.data_series.indicators.rsi import rsi
from engine.messages.market import Bar


def bar(close: float, high: float | None = None, low: float | None = None) -> Bar:
    """沒給高低就跟收盤一樣；指標不看開盤和量。"""
    high, low = high or close, low or close
    dt, day = datetime(2026, 7, 7, 9), date(2026, 7, 7)
    return Bar(dt, day, open=close, high=high, low=low, close=close, volume=1)


def bars(*closes: float) -> list[Bar]:
    return [bar(c) for c in closes]


def test_kd():
    """K、D 從 50 開始，每根往新的值靠三分之一。"""
    history = [bar(15, 20, 10), bar(20, 20, 10), bar(10, 20, 10)]
    first = kd(history[:2], n=2)  # RSV 100
    assert first.k == pytest.approx(50 + 50 / 3)
    assert first.d == pytest.approx(50 + 50 / 9)
    second = kd(history, n=2)  # RSV 0
    assert second.k == pytest.approx(first.k * 2 / 3)
    assert second.d == pytest.approx(first.d + (second.k - first.d) / 3)


def test_rsi():
    assert rsi(bars(10, 11, 10), n=2) == pytest.approx(50)
    # 前兩次平均是漲 0.5、跌 0.5；再漲 2，變成 1.25、0.25
    assert rsi(bars(10, 11, 10, 12), n=2) == pytest.approx(1.25 / 1.5 * 100)
    assert rsi(bars(10, 11, 12), n=2) == 100
    assert rsi(bars(12, 11, 10), n=2) == 0


def test_macd():
    """快線 1 根就是收盤價；慢線 3 根，新的佔一半：10 -> 15。"""
    history = bars(10, 10, 10, 10, 10, 20)
    result = macd(history, fast=1, slow=3, signal=3)
    assert result.dif == pytest.approx(20 - 15)
    assert result.signal == pytest.approx(2.5)
    assert result.histogram == pytest.approx(2.5)


def test_macd_over_several_bars():
    """慢線 10、15、17.5、18.75、19.375、19.6875；dif 0、5、2.5、1.25、0.625、0.3125。"""
    result = macd(bars(10, 20, 20, 20, 20, 20), fast=1, slow=3, signal=3)
    assert result.dif == pytest.approx(0.3125)
    # 0、2.5、2.5、1.875、1.25
    assert result.signal == pytest.approx((1.25 + 0.3125) / 2)
    assert result.histogram == pytest.approx(result.dif - result.signal)


def test_price_that_never_moves():
    flat = bars(*[10.0] * 10)
    assert kd(flat, n=3) == (50, 50)
    assert rsi(flat, n=3) == 50
    assert macd(flat, fast=2, slow=3, signal=2) == (0, 0, 0)


def test_too_few_bars_raise():
    with pytest.raises(ValueError, match="at least 3"):
        kd(bars(1, 2), n=3)
    with pytest.raises(ValueError, match="at least 4"):
        rsi(bars(1, 2, 3), n=3)
    with pytest.raises(ValueError, match="at least 5"):
        macd(bars(1, 2, 3, 4), fast=2, slow=3, signal=2)


@pytest.mark.parametrize("fast, slow, signal", [(3, 3, 2), (0, 3, 2), (2, 3, 0)])
def test_macd_rejects_impossible_lengths(fast, slow, signal):
    with pytest.raises(ValueError, match="0 < fast < slow"):
        macd(bars(*range(1, 20)), fast=fast, slow=slow, signal=signal)
