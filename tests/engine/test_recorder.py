"""紀錄寫成的四個檔，一列長什麼樣子。"""

import csv
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from engine.account import RoundTrip
from engine.client.client import EquityPoint, RequestRecord, TradeIssue
from engine.client.executor.executor import Stuck
from engine.client.oms.order_manager import Blocked
from engine.client.shared.order_intent import (
    ConditionalOrder,
    Cross,
    Leg,
    LimitOrder,
    MarketOrder,
    PriceTouch,
)
from engine.client.shared.restriction import Limit, RestrictionChange
from engine.messages.market import Trade
from engine.messages.order.order import Order, OrderType, Side, TimeInForce
from engine.messages.order.report import OrderAccepted, OrderFilled, OrderRejected
from engine.messages.order.request import CancelOrder, NewOrder, ReplaceOrder
from engine.recorder import Recorder
from engine.runtime.clock import SimulatedClock
from engine.runtime.transport import LOG, REPORT, Bus

NOW, DAY = datetime(2026, 7, 7, 9), date(2026, 7, 7)
SYMBOL = "TAIFEX.TX.202608"
HEAD = (NOW, "1", SYMBOL)
SELL = Side.SELL


def record(folder: Path, topic: str, items: list) -> None:
    clock = SimulatedClock()
    bus = Bus(clock, latency=timedelta(0))
    Recorder(bus, folder)
    clock.post_data(NOW, lambda: [bus.publish(topic, x) for x in items])
    clock.run()


def rows(folder: Path, name: str) -> list[dict[str, str]]:
    """只留有填的欄位；時間都一樣，不看。"""
    with (folder / f"{name}.csv").open(encoding="utf-8") as file:
        return [
            {k: v for k, v in row.items() if v and k != "dt"}
            for row in csv.DictReader(file)
        ]


def test_requests_and_blocked_orders(tmp_path):
    folder = tmp_path / "run"
    market = Order(OrderType.MARKET, SELL, 1, None, TimeInForce.IOC)
    limit = Order(OrderType.LIMIT, SELL, 2, 20_100, TimeInForce.ROD)
    either = ConditionalOrder(
        (
            Leg(PriceTouch(19_900, Cross.DOWN), MarketOrder(SELL, 1)),
            Leg(PriceTouch(20_100, Cross.UP), LimitOrder(SELL, 1, 20_100)),
        ),
        one_cancels_others=True,
    )
    record(
        folder,
        LOG,
        [
            RequestRecord(NewOrder(*HEAD, market, trigger_price=19_900), 19_890),
            RequestRecord(ReplaceOrder(*HEAD, limit), last_price=None),
            RequestRecord(CancelOrder(*HEAD), last_price=19_890),
            Blocked(NOW, either, reason="too big"),
        ],
    )
    sell_market = {"type": "market", "side": "sell", "qty": "1"}
    sell_limit = {"type": "limit", "side": "sell", "price": "20100"}
    assert rows(folder, "orders") == [
        {
            "order_id": "1",
            "event": "new",
            **sell_market,
            "last_price": "19890",
            "trigger_price": "19900",
        },
        {"order_id": "1", "event": "replace", **sell_limit, "qty": "2"},
        {"order_id": "1", "event": "cancel"},
        {"event": "blocked", **sell_market, "reason": "too big"},
        {"event": "blocked", **sell_limit, "qty": "1", "reason": "too big"},
    ]


def test_reports(tmp_path):
    folder = tmp_path / "run"
    record(
        folder,
        REPORT,
        [
            OrderAccepted(*HEAD),
            OrderFilled(*HEAD, SELL, price=20_000, qty=1, leaves_qty=0),
            OrderRejected(*HEAD, reason="market is closed"),
        ],
    )
    filled = {"side": "sell", "qty": "1", "price": "20000"}
    assert rows(folder, "orders") == [
        {"order_id": "1", "event": "accepted"},
        {"order_id": "1", "event": "filled", **filled},
        {"order_id": "1", "event": "rejected", "reason": "market is closed"},
    ]


def test_alerts(tmp_path):
    folder = tmp_path / "run"
    bad = Trade(NOW, SYMBOL, DAY, price=0, volume=1)
    record(
        folder,
        LOG,
        [
            Stuck(NOW, reason="canceled 3 times"),
            TradeIssue(bad, "dropped"),
            RestrictionChange(NOW, Limit.REDUCE_ONLY, "margin", "below 100%"),
            RestrictionChange(NOW, Limit.FLATTEN, "margin", "below 25%"),
            RestrictionChange(NOW, None, "margin", reason=""),
        ],
    )
    assert [
        (r["level"], r["kind"], r.get("rule"), r.get("detail"))
        for r in rows(folder, "alerts")
    ] == [
        ("error", "stuck", None, "canceled 3 times"),
        ("warning", "trade_issue", None, "dropped (price 0, volume 1)"),
        ("warning", "reduce_only", "margin", "below 100%"),
        ("error", "flatten", "margin", "below 25%"),
        ("info", "released", "margin", None),
    ]


def test_round_trips_and_equity_use_their_own_fields(tmp_path):
    folder = tmp_path / "run"
    trip = RoundTrip(1, NOW, 20_000, NOW, 20_010, 2000, 100, 160, "a", "b", "1", "2")
    point = EquityPoint(NOW, DAY, 20_010, 0, 1_001_740, 1_001_740)
    record(folder, LOG, [trip, point])
    for name, item in [("round_trips", trip), ("equity", point)]:
        header, line = (folder / f"{name}.csv").read_text().splitlines()
        assert header == ",".join(item._fields)
        assert line == ",".join(str(value) for value in item)


def test_every_row_is_on_disk_right_away(tmp_path):
    """還在跑的時候就讀得到，中途停掉才不會少。"""
    clock = SimulatedClock()
    bus = Bus(clock, latency=timedelta(0))
    recorder = Recorder(bus, tmp_path / "run")
    clock.post_data(NOW, lambda: bus.publish(REPORT, OrderAccepted(*HEAD)))
    clock.run()
    assert len(rows(tmp_path / "run", "orders")) == 1
    del recorder  # 到這裡才關檔


def test_folder_of_an_earlier_run_is_not_overwritten(tmp_path):
    with pytest.raises(FileExistsError):
        record(tmp_path, LOG, [])


def test_failed_write_is_told_once_and_does_not_stop_the_run(tmp_path, capsys):
    """磁碟滿了：通知一次、不再記。"""

    class FullDisk:
        def writerow(self, row):
            raise OSError("disk full")

    clock = SimulatedClock()
    bus = Bus(clock, latency=timedelta(0))
    recorder = Recorder(bus, tmp_path / "run")
    recorder._writers["orders"] = FullDisk()
    for _ in range(3):
        clock.post_data(NOW, lambda: bus.publish(REPORT, OrderAccepted(*HEAD)))
    clock.run()
    assert capsys.readouterr().out == (
        "recording stopped, trading goes on: disk full\n"
    )
