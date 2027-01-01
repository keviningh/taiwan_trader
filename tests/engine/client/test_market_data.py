"""策略看到的資料：什麼時候叫它、拿到幾筆、指標跟著哪根 K。"""

from functools import partial

import pytest

from engine.client.market_data import MarketData
from engine.data_series.inputs import Indicator, Input, TimeBars, VolumeBars
from engine.messages.market import Bar, Status, StatusKind, Trade
from engine.runtime.clock import SimulatedClock
from tests.engine.client.samples import CLOSE, DAY, OPEN, at
from tests.engine.samples import TX


def closes(bars: list[Bar]) -> tuple[float, ...]:
    """當成指標用：算的時候看到了哪幾根。"""
    return tuple(b.close for b in bars)


M5 = TimeBars("m5", count=2)
LAST_TWO = Indicator(closes, on="m5", window=2, count=1)


def bar(minute: int, close: float) -> Bar:
    return Bar(at(8, minute), DAY, close, close, close, close, volume=1)


class Play:
    """播一段日盤，記下每次叫策略的時刻和當時看到的。"""

    def __init__(
        self,
        inputs: dict[str, Input],
        main: str,
        loaded: dict[str, list[Bar]],
        trades: list[tuple],
    ) -> None:
        clock = SimulatedClock()
        self.asked: list[tuple] = []
        self.market = market = MarketData(
            clock,
            TX,
            inputs,
            main,
            on_ready=lambda: self.asked.append(
                (clock.now(), {name: market.series(name) for name in inputs})
            ),
        )
        for name, bars in loaded.items():
            market.load(name, bars)
        opening = Status(OPEN, TX.symbol, DAY, StatusKind.OPEN, "day", CLOSE)
        clock.post_data(OPEN, partial(market.on_status, opening))
        for arrives_at, dt, price in trades:
            trade = Trade(dt, TX.symbol, DAY, price, volume=1)
            clock.post_data(arrives_at, partial(market.on_trade, trade))
        closing = Status(CLOSE, TX.symbol, DAY, StatusKind.CLOSE, "day", None)
        clock.post_data(CLOSE, partial(market.on_status, closing))
        clock.run()


def test_strategy_is_asked_after_every_bar_of_that_moment_closed():
    """09:45 時 m5、m60 都收完了才叫，而且只叫一次。"""
    played = Play(
        inputs={"m60": TimeBars("m60", count=1), "m5": TimeBars("m5", count=1)},
        main="m5",
        loaded={},
        trades=[(at(8, 45), at(8, 45), 100), (at(9, 44), at(9, 44), 107)],
    )
    assert played.asked[0][0] == at(9, 45)  # 第一根 m60 收完才湊滿
    for now, seen in played.asked:
        assert seen["m5"][-1].dt == now
    first = played.asked[0][1]
    assert (first["m60"][-1].dt, first["m60"][-1].close) == (at(9, 45), 107)
    moments = [now for now, _ in played.asked]
    assert len(set(moments)) == len(moments) == 49


def test_strategy_is_not_asked_until_everything_is_full():
    played = Play(
        inputs={"m5": M5, "seen": LAST_TWO},
        main="m5",
        loaded={"m5": [bar(30, close=90)]},
        trades=[(at(8, 45), at(8, 45), 100)],
    )
    now, seen = played.asked[0]
    assert now == at(8, 50)
    assert closes(seen["m5"]) == (90, 100)
    assert seen["seen"] == [(90, 100)]


def test_late_trade_corrects_the_indicator_without_asking_again():
    played = Play(
        inputs={"m5": M5, "seen": LAST_TWO},
        main="m5",
        loaded={"m5": [bar(30, close=90)]},
        trades=[
            (at(8, 45), at(8, 45), 100),
            (at(8, 50, 2), at(8, 49, 59), 105),
            (at(8, 51), at(8, 51), 110),
        ],
    )
    assert [now for now, _ in played.asked[:2]] == [at(8, 50), at(8, 55)]
    assert played.asked[1][1]["seen"] == [(105, 110)]


def test_required_covers_what_the_indicators_need():
    """指標要 2 個值、每個看 5 根，就要 6 根；策略讀到的還是自己要的 2 根。"""
    inputs = {
        "m5": M5,
        "v": VolumeBars(size=10, count=3),
        "seen": Indicator(closes, on="m5", window=5, count=2),
    }
    market = MarketData(SimulatedClock(), TX, inputs, "m5", on_ready=lambda: None)
    assert market.required() == {
        "m5": TimeBars("m5", count=6),
        "v": VolumeBars(size=10, count=3),
    }
    market.load("m5", [bar(i, close=i) for i in range(1, 6)])
    assert market.missing() == {"v": 3, "seen": 1}
    market.load("m5", [bar(6, close=6)])
    assert closes(market.series("m5")) == (5, 6)
    assert market.series("seen") == [(1, 2, 3, 4, 5), (2, 3, 4, 5, 6)]
    assert market.missing() == {"v": 3}


@pytest.mark.parametrize(
    "inputs, main, message",
    [
        ({"a": M5, "b": TimeBars("m5", count=9)}, "a", "declared twice"),
        ({"m5": M5, "x": Indicator(closes, "m15", 2, 1)}, "m5", "on='m15'"),
        ({"m5": M5, "seen": LAST_TWO}, "seen", "main='seen'"),
        ({"m5": M5}, "m15", "main='m15'"),
    ],
)
def test_wrong_declarations_raise(inputs, main, message):
    with pytest.raises(ValueError, match=message):
        MarketData(SimulatedClock(), TX, inputs, main, on_ready=lambda: None)


def test_unknown_names_raise():
    inputs = {"m5": M5, "seen": LAST_TWO}
    market = MarketData(SimulatedClock(), TX, inputs, "m5", on_ready=lambda: None)
    with pytest.raises(KeyError, match="not declared"):
        market.series("m15")
    with pytest.raises(ValueError, match="not loaded from outside"):
        market.load("seen", [1])


@pytest.mark.parametrize(
    "build",
    [
        lambda: TimeBars("m5", count=0),
        lambda: TimeBars("h1", count=1),
        lambda: VolumeBars(size=0, count=1),
        lambda: VolumeBars(size=1, count=0),
        lambda: Indicator(closes, on="m5", window=0, count=1),
        lambda: Indicator(closes, on="m5", window=1, count=0),
    ],
)
def test_impossible_inputs_raise(build):
    with pytest.raises(ValueError, match="positive|period"):
        build()
