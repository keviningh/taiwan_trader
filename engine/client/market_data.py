"""
策略端的市場資料：訂客戶那一側的行情，從成交建 K 棒，策略只讀已經收完的。

- 給合約（`TAIFEX.TX.202608`）就只看它；給商品（`TAIFEX.TX`）就照換月排程，每個交易日只收那天用的合約，
  接成一條連續的序列（價格不復權）。換到新合約時通知換月。
- mN 照時鐘對齊（從午夜算），截在這一節的收盤；收盤那一刻的成交算進最後一根。
  一節中間的 K 由計時器在終點收，不等下一筆；每一節最後一根等收盤狀態才收（那一刻的成交排在收盤狀態之前）。
- 日 K 從這個交易日第一筆成交開始，收在最後一節的收盤狀態。
- 沒有成交的時段沒有 K，不補空的。
"""

import re
from collections import deque
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from typing import NamedTuple

from common.products import ProductCatalog
from common.rollover import RolloverSchedule
from engine.clock import Clock, Timer
from engine.messages.market import Bar, Status, StatusKind, Trade
from engine.transport import Bus, status_topic, trade_topic

_MINUTE = timedelta(minutes=1)


class Period(NamedTuple):
    label: str  # m1、m5、d
    minutes: int | None  # 日 K 是 None

    @classmethod
    def parse(cls, text: str) -> "Period":
        if text == "d":
            return cls(text, None)
        if re.fullmatch(r"m\d+", text) and int(text[1:]) > 0:
            return cls(text, int(text[1:]))
        raise ValueError(f"看不懂的週期 {text!r}（支援 mN 與 d）")


class Subscription(NamedTuple):
    """要哪個商品、哪個週期的 K、最多留幾根。"""

    code: str  # 合約 TAIFEX.TX.202608，或商品 TAIFEX.TX
    period: Period
    count: int


OnBar = Callable[[Subscription, Bar], None]
OnRoll = Callable[[str, str | None, str], None]  # (商品, 舊合約, 新合約)
OnOpen = Callable[[str, str, datetime], None]  # (商品, 節, 收盤時間)


class _Building:
    """進行中的那一根。"""

    def __init__(self, trade: Trade, start: datetime, end: datetime | None) -> None:
        self.symbol, self.trading_date = trade.symbol, trade.trading_date
        self.start, self.end = start, end
        self.open = self.high = self.low = self.close = trade.price
        self.volume = trade.volume
        self.timer: Timer | None = None

    def add(self, trade: Trade) -> None:
        self.high = max(self.high, trade.price)
        self.low = min(self.low, trade.price)
        self.close = trade.price
        self.volume += trade.volume

    def take(self, end: datetime) -> Bar:
        return Bar(
            self.start, end, self.symbol, self.trading_date,
            self.open, self.high, self.low, self.close, self.volume,
        )  # fmt: skip


class BarBuilder:
    """一個訂閱的 K 棒：成交進來，收完的留最近 `count` 根。"""

    def __init__(self, sub: Subscription, clock: Clock, on_bar: OnBar) -> None:
        if sub.count <= 0:
            raise ValueError(f"根數要為正：{sub.count}")
        self.sub = sub
        self.bars: deque[Bar] = deque(maxlen=sub.count)
        self._clock = clock
        self._on_bar = on_bar
        self._building: _Building | None = None

    def add(self, trade: Trade, section_close: datetime) -> None:
        minutes = self.sub.period.minutes
        b = self._building
        if minutes is None:  # 日 K
            if b is not None and b.trading_date != trade.trading_date:
                raise ValueError(
                    f"{self.sub.code} 的日 K 跨了交易日：{b.trading_date} -> {trade.trading_date}"
                )
            if b is None:
                start = trade.dt.replace(second=0, microsecond=0)
                self._building = _Building(trade, start, None)
            else:
                b.add(trade)
            return

        # 收盤那一刻的成交算進最後一分鐘
        dt = trade.dt - _MINUTE if trade.dt == section_close else trade.dt
        start = _floor(dt, minutes)
        if b is not None and b.start != start:
            raise ValueError(
                f"{self.sub.code} {b.start} 那根沒收就來了 {trade.dt} 的成交"
            )
        if b is not None:
            b.add(trade)
            return
        end = min(start + timedelta(minutes=minutes), section_close)
        b = self._building = _Building(trade, start, end)
        if end < section_close:  # 最後一根等收盤狀態
            b.timer = self._clock.set_timer(end, self._finish)

    def close_section(self, dt: datetime, last_of_day: bool) -> None:
        """這一節收盤：mN 收掉進行中的；日 K 只在最後一節收。"""
        if self._building is None:
            return
        if self.sub.period.minutes is None:
            if last_of_day:
                self._finish(dt)
            return
        if self._building.timer is not None:
            self._building.timer.cancel()
        self._finish()

    def _finish(self, end: datetime | None = None) -> None:
        b, self._building = self._building, None
        bar = b.take(end or b.end)
        self.bars.append(bar)
        self._on_bar(self.sub, bar)


class _Instrument:
    """一個商品（或合約）的狀態與它的各個週期。"""

    def __init__(self, code: str, last_section: str) -> None:
        self.code = code
        self.last_section = last_section
        self.contract: str | None = None
        self.trading_date: date | None = None
        self.section_close: datetime | None = None  # 開著的那一節幾點收；收著是 None
        self.section: tuple[str, datetime] | None = (
            None  # 最近開盤的那一節，收盤後還留著
        )
        self.builders: list[BarBuilder] = []


class MarketData:
    def __init__(
        self,
        clock: Clock,
        bus: Bus,
        catalog: ProductCatalog,
        schedules: dict[str, RolloverSchedule],
        subscriptions: list[Subscription],
        on_bar: OnBar,
        on_roll: OnRoll,
        on_open: OnOpen,
    ) -> None:
        """`schedules` 是商品的換月排程，訂商品才用得到。`on_bar` 每收完一根叫一次，`on_open` 每一節開盤叫一次。"""
        if len(set(subscriptions)) != len(subscriptions):
            raise ValueError("訂閱重複")
        self._schedules = schedules
        self._on_roll = on_roll
        self._on_open = on_open
        self._instruments: dict[str, _Instrument] = {}
        self._builders: dict[tuple[str, str], BarBuilder] = {}
        for sub in subscriptions:
            if (sub.code, sub.period.label) in self._builders:
                raise ValueError(f"{sub.code} 的 {sub.period.label} 訂了兩次")
            inst = self._instruments.get(sub.code)
            if inst is None:
                inst = self._instruments[sub.code] = self._instrument(catalog, sub.code)
                self._subscribe(bus, sub.code)
            builder = BarBuilder(sub, clock, on_bar)
            inst.builders.append(builder)
            self._builders[sub.code, sub.period.label] = builder

    def bars(self, code: str, period: str) -> list[Bar]:
        """已經收完的 K，照時間排，最多訂閱的根數。"""
        builder = self._builders.get((code, period))
        if builder is None:
            raise KeyError(
                f"沒有訂閱 {code} 的 {period}，訂了的是 {list(self._builders)}"
            )
        return list(builder.bars)

    def contract(self, code: str) -> str | None:
        """這個商品現在的合約；還沒收到行情是 None。"""
        return self._instruments[code].contract

    def section(self, code: str) -> tuple[str, datetime] | None:
        """最近開盤的那一節（名字, 收盤時間）；收盤之後還是它，直到下一節開盤。"""
        return self._instruments[code].section

    def trading_date(self, code: str) -> date | None:
        """這個商品現在的交易日；還沒收到行情是 None。"""
        return self._instruments[code].trading_date

    # ---- 行情 ----

    def _subscribe(self, bus: Bus, code: str) -> None:
        on_trade = lambda t: self._on_trade(code, t)  # noqa: E731
        on_status = lambda s: self._on_status(code, s)  # noqa: E731
        if code == _product_of(code):  # 商品：它的每個合約
            bus.subscribe_prefix(trade_topic(code) + ".", on_trade)
            bus.subscribe_prefix(status_topic(code) + ".", on_status)
        else:
            bus.subscribe(trade_topic(code), on_trade)
            bus.subscribe(status_topic(code), on_status)

    def _on_status(self, code: str, s: Status) -> None:
        inst = self._instruments[code]
        if not self._accepts(inst, s.symbol, s.trading_date):
            return
        if s.kind is StatusKind.OPEN:
            inst.section_close = s.closes_at
            inst.section = (s.section, s.closes_at)
            self._on_open(code, s.section, s.closes_at)
        elif s.kind is StatusKind.CLOSE:
            inst.section_close = None
            for b in inst.builders:
                b.close_section(s.dt, last_of_day=s.section == inst.last_section)

    def _on_trade(self, code: str, t: Trade) -> None:
        inst = self._instruments[code]
        if not self._accepts(inst, t.symbol, t.trading_date):
            return
        if inst.section_close is None:
            raise ValueError(f"{t.symbol} {t.dt} 的成交不在開盤中")
        for b in inst.builders:
            b.add(t, inst.section_close)

    def _accepts(self, inst: _Instrument, symbol: str, day: date) -> bool:
        """這則屬不屬於這個商品那一天用的合約；換到新合約時通知換月。"""
        if symbol != self._contract_on(inst.code, day):
            return False
        inst.trading_date = day
        if symbol != inst.contract:
            old, inst.contract = inst.contract, symbol
            self._on_roll(inst.code, old, symbol)
        return True

    def _contract_on(self, code: str, day: date) -> str:
        if code != _product_of(code):
            return code
        schedule = self._schedules.get(code)
        if schedule is None:
            raise ValueError(f"{code} 是商品，但沒有給它的換月排程")
        symbol = schedule.contract_on(day)  # 例如 TX202608
        if symbol is None:
            raise ValueError(f"{code} 的換月排程不知道 {day} 用哪個合約")
        return f"{code}.{symbol.removeprefix(code.split('.')[1])}"

    def _instrument(self, catalog: ProductCatalog, code: str) -> _Instrument:
        exchg, product = _product_of(code).split(".")
        session = catalog.session_of(catalog.get(exchg, product))
        return _Instrument(code, session.sections[-1].name)


def _product_of(code: str) -> str:
    return ".".join(code.split(".")[:2])


def _floor(dt: datetime, minutes: int) -> datetime:
    """對齊到從午夜算起每 `minutes` 分鐘的格子。"""
    m = (dt.hour * 60 + dt.minute) // minutes * minutes
    return datetime.combine(dt.date(), time()) + timedelta(minutes=m)
