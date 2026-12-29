"""
商品設定 storage/reference/products.json（手寫）：交易所 -> 商品，商品沒寫的欄位沿用交易所（例如 calendar、timezone）。
`tick_sizes`（跳動級距）、`sessions`（交易時段）、`tax_rates`（交易稅率）、`expiry_rules`（期貨怎麼到期）、
`max_order_qty`（一張單的數量上限）是有名字的表，商品用名字引用。欄位只寫在有意義的商品上，不放空值；每種商品必填哪些看 _REQUIRED。

交易時段的 `sections` 照交易日裡的順序排：時間一路往後、不重疊也不相連，最多跨午夜一次，最後一節不能跨午夜；
跨過午夜的那一節（或跨午夜之前的）屬於前一天開盤。

ProductCatalog 讀檔時就把每張表解析成有型別的物件、全部檢查完，並接到 ProductSpec 上：拿到之後直接用 spec.session、
spec.tick_sizes，不用再查表。每張表怎麼解析、檢查，在各自的型別裡。
"""

import bisect
import json
import math
from datetime import time
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple

from common.calendar import parse_weekday

PRODUCTS_FILE = "products.json"

# 所有商品都要有的（含從交易所繼承的），以及各 security_type 另外要有的
_REQUIRED_ALL = (
    "timezone",
    "currency",
    "calendar",
    "name",
    "security_type",
    "multiplier",
    "tick_sizes",
    "session",
    "tax_rates",
)
_REQUIRED = {
    "stock": (),
    "etf": (),
    "future": ("expiry_rule", "initial_margin"),
}


class Section(NamedTuple):
    """一段連續交易，收盤那一刻算在這一段。跨夜的那段 close < open（15:00 -> 隔天 05:00）。"""

    name: str  # 例如 day、night；`expiry_rules` 用它指定是哪一節
    open: time
    close: time
    opening_auction: tuple[time, time] | None = None
    closing_auction: tuple[time, time] | None = None

    @classmethod
    def parse(cls, raw: dict) -> "Section":
        def span(value: list | None) -> tuple[time, time] | None:
            if not value:
                return None
            return time.fromisoformat(value[0]), time.fromisoformat(value[1])

        return cls(
            name=raw["name"],
            open=time.fromisoformat(raw["open"]),
            close=time.fromisoformat(raw["close"]),
            opening_auction=span(raw.get("opening_auction")),
            closing_auction=span(raw.get("closing_auction")),
        )


class Session(NamedTuple):
    name: str  # `sessions` 的表名，例如 TW_FUTURES
    sections: tuple[Section, ...]
    # 交易日在幾點換到下一天：這個時刻（含）之後屬於下一個交易日。第一節在前一天開盤（期交所夜盤）時是
    # 第一節的開盤 15:00；00:00 就是日曆日（股票）。從 sections 推（_find_day_boundary），見 TradingCalendar.trading_date
    day_boundary: time

    @classmethod
    def parse(cls, name: str, raw: dict) -> "Session":
        sections = tuple(Section.parse(s) for s in raw["sections"])
        names = [s.name for s in sections]
        if len(set(names)) != len(names):
            raise ValueError(f"{name}: duplicate section names: {names}")
        cls._check_order(name, sections)
        return cls(name, sections, day_boundary=cls._find_day_boundary(sections))

    @staticmethod
    def _check_order(name: str, sections: tuple[Section, ...]) -> None:
        """
        sections 要照交易日裡的順序排：沿著時間軸走，下一節在上一節收盤之後才開（不重疊、不相連 —— 相連的話
        收盤那一刻屬於兩節），整天最多跨午夜一次、不超過 24 小時；最後一節不能跨午夜（交易日在最後一節收盤，
        夜盤排到日盤後面就是排反了）。
        """

        def minutes(t: time) -> int:
            return t.hour * 60 + t.minute

        minutes_per_day = 24 * 60
        day = 0  # 走到這裡跨過幾次午夜
        start = end = None  # 時間軸上的分鐘數
        for s in sections:
            opens = minutes(s.open) + day * minutes_per_day
            if end is not None:
                if opens == end:
                    raise ValueError(
                        f"{name}: {s.name} touches the previous section, a gap is needed"
                    )
                if opens < end:  # 兩節中間跨過午夜
                    day += 1
                    opens += minutes_per_day
            closes = minutes(s.close) + day * minutes_per_day
            if closes < opens:  # 這一節跨過午夜
                day += 1
                closes += minutes_per_day
            start = opens if start is None else start
            end = closes
        if day > 1 or end - start > minutes_per_day:
            raise ValueError(
                f"{name}: sections overlap or exceed one day, list them in trading-day order"
            )
        if sections[-1].close < sections[-1].open:
            raise ValueError(
                f"{name}: the last section crosses midnight, list sections in trading-day order (the day ends with the last one)"
            )

    @staticmethod
    def _find_day_boundary(sections: tuple[Section, ...]) -> time:
        """
        交易日在幾點換到下一天。有跨過午夜 —— 某一節 close < open、一整天的一節（open == close）不是從 00:00
        開始、或下一節比上一節收盤還早開 —— 第一節就是在前一天開盤，分界是它的開盤；沒有就是 00:00（日曆日）。
        """
        crosses = any(
            s.close < s.open or (s.close == s.open and s.open != time(0))
            for s in sections
        ) or any(b.open < a.close for a, b in zip(sections, sections[1:]))
        return sections[0].open if crosses else time(0)


class ExpiryRule(NamedTuple):
    """
    期貨怎麼到期：每個月第 `nth_in_month` 個 `weekday`（遇到非交易日順延到下一個交易日，見 common.contracts）。
    最後交易日那天，`last_trading_day_sections` 裡的節換掉指定的時間（台指期的日盤 13:30 收）。
    """

    name: str  # `expiry_rules` 的表名
    weekday: int  # date.weekday()：週一 = 0
    nth_in_month: int  # 這個月裡的第幾個（第 3 個星期三不一定在第 3 週）
    last_trading_day_sections: dict[
        str, dict[str, time]
    ]  # 節的名字 -> {"open" / "close": 時間}

    @classmethod
    def parse(cls, name: str, raw: dict) -> "ExpiryRule":
        overrides = {}
        for section, fields in raw.get("last_trading_day_sections", {}).items():
            unknown = set(fields) - {"open", "close"}
            if unknown:
                raise ValueError(
                    f"{name}: {section} can only change open / close, got {sorted(unknown)}"
                )
            overrides[section] = {k: time.fromisoformat(v) for k, v in fields.items()}
        return cls(
            name=name,
            weekday=parse_weekday(raw["weekday"]),
            nth_in_month=raw["nth_in_month"],
            last_trading_day_sections=overrides,
        )


class TaxRates(NamedTuple):
    """稅率，一律是成交金額（價格 × 乘數 × 口數）的比率。"""

    buy: float
    sell: float
    sell_daytrade: float  # 沒有當沖減稅的就等於 sell

    @classmethod
    def parse(cls, raw: dict) -> "TaxRates":
        return cls(
            buy=raw["buy"],
            sell=raw["sell"],
            sell_daytrade=raw.get("sell_daytrade", raw["sell"]),
        )


class MaxOrderQty(NamedTuple):
    """交易所規定一張單最多多少（期貨是口、股票是股），超過就拒單。"""

    market: int
    limit: int

    @classmethod
    def parse(cls, raw: dict) -> "MaxOrderQty":
        qty = cls(market=raw["market"], limit=raw["limit"])
        if min(qty) <= 0:
            raise ValueError(f"max order qty must be positive: {raw}")
        return qty


class TickLevel(NamedTuple):
    price_from: float  # 含這個價格本身
    tick: float


# 離網格點不到這麼多跳就當作已經在網格上：12.30 / 0.05 算出 245.99999 時不要被推到下一格
_ON_GRID = 1e-8


class TickSizes:
    """
    跳動級距：價格由低到高的 TickLevel，每一級從自己的 price_from 開始算格子。固定跳動（期貨）是只有一級的表。
    台股每一級的起點都在兩邊的網格上（1000 是 1 和 5 的倍數），所以對齊後一定是合法價位。
    """

    def __init__(self, levels: tuple[TickLevel, ...]) -> None:
        if not levels or levels[0].price_from != 0:
            raise ValueError(f"tick levels must start from 0: {levels}")
        self.levels = levels
        self._starts = [lv.price_from for lv in levels]

    @classmethod
    def parse(cls, raw: list[dict]) -> "TickSizes":
        return cls(tuple(TickLevel(lv["price_from"], lv["tick"]) for lv in raw))

    def level_at(self, price: float) -> TickLevel:
        """`price` 落在哪一級（price_from 含在那一級）。"""
        return self.levels[bisect.bisect_right(self._starts, price) - 1]

    def tick_at(self, price: float) -> float:
        return self.level_at(price).tick

    def snap(self, price: float, up: bool) -> float:
        """對齊到網格：`up` 往上取，否則往下。已經在網格上的原樣回傳（1102 跳動 5：往下 1100、往上 1105）。"""
        lv = self.level_at(price)
        n = (price - lv.price_from) / lv.tick
        if abs(n - round(n)) < _ON_GRID:
            n = round(n)
        else:
            n = math.ceil(n) if up else math.floor(n)
        return self._on_tick(lv.price_from + n * lv.tick, lv.tick)

    def step(self, price: float, n: int) -> float:
        """
        從最近的網格點沿著網格走 `n` 跳（正的往上、負的往下）。要一跳一跳走：可能跨過級距的邊界
        （999 往上兩跳是 999 -> 1000 -> 1005，不是 1001）。
        """
        lv = self.level_at(price)
        p = self._on_tick(
            lv.price_from + round((price - lv.price_from) / lv.tick) * lv.tick, lv.tick
        )
        for _ in range(abs(n)):
            if n > 0:
                tick = self.tick_at(p)
            else:
                # 剛好在某一級的起點時，往下一跳是下面那一級的跳動（1000 往下是 999，不是 995）
                i = bisect.bisect_right(self._starts, p) - 1
                tick = (
                    self.levels[i - 1].tick
                    if i > 0 and p == self._starts[i]
                    else self.levels[i].tick
                )
            p = self._on_tick(p + tick if n > 0 else p - tick, tick)
        return p

    @staticmethod
    def _on_tick(price: float, tick: float) -> float:
        """取到跳動的小數位數，去掉浮點誤差（0.05 跳動取到兩位）。"""
        return float(round(price, max(0, -Decimal(str(tick)).as_tuple().exponent)))


class ProductSpec(NamedTuple):
    """一個商品的規則，例如台指期（TAIFEX.TX）。是哪個月份、哪一檔股票不在這裡，見 common/symbol.py。"""

    exchange: str
    product: str
    name: str
    security_type: str  # stock / etf / future
    timezone: str
    currency: str
    # 用 calendar.json 的哪一份，例如 TAIWAN；日曆會更新，所以只存名字，用的人自己讀
    calendar_name: str
    multiplier: float
    tick_sizes: TickSizes
    session: Session
    tax_rates: TaxRates
    expiry_rule: ExpiryRule | None = None  # 期貨才有
    initial_margin: float | None = None  # 每口原始保證金（元），期貨才有
    max_order_qty: dict[str, MaxOrderQty] | None = None  # 節的名字 -> 上限；None 是不限

    @property
    def key(self) -> str:
        """例如 TAIFEX.TX，rollovers.json / fee_plans.json / storage 共用的鍵。"""
        return f"{self.exchange}.{self.product}"


class ProductCatalog:
    """products.json 讀一次："TWSE.STK" -> ProductSpec，交易所的欄位已套上、引用的表已接好，全部檢查完。"""

    def __init__(self, data: dict) -> None:
        self._tick_sizes = {
            name: TickSizes.parse(raw) for name, raw in data["tick_sizes"].items()
        }
        self._sessions = {
            name: Session.parse(name, raw) for name, raw in data["sessions"].items()
        }
        self._tax_rates = {
            name: TaxRates.parse(raw) for name, raw in data["tax_rates"].items()
        }
        self._expiry_rules = {
            name: ExpiryRule.parse(name, raw)
            for name, raw in data.get("expiry_rules", {}).items()
        }
        self._max_order_qty = {
            name: {section: MaxOrderQty.parse(r) for section, r in raw.items()}
            for name, raw in data.get("max_order_qty", {}).items()
        }
        self._specs: dict[str, ProductSpec] = {}
        for exchange, raw in data["exchanges"].items():
            inherited = {k: v for k, v in raw.items() if k not in ("name", "products")}
            for product, own in raw["products"].items():
                spec = self._build_spec(exchange, product, {**inherited, **own})
                self._specs[spec.key] = spec

    @classmethod
    def load(cls, reference_path: Path) -> "ProductCatalog":
        path = reference_path / PRODUCTS_FILE
        return cls(json.loads(path.read_text(encoding="utf-8")))

    def get(self, exchange: str, product: str) -> ProductSpec:
        key = f"{exchange}.{product}"
        if key not in self._specs:
            raise KeyError(f"{PRODUCTS_FILE} has no {key}")
        return self._specs[key]

    def all(self) -> list[ProductSpec]:
        """全部商品，照檔案裡的順序。"""
        return list(self._specs.values())

    # ---- 建構時的檢查與組裝 ----

    def _build_spec(self, exchange: str, product: str, raw: dict) -> ProductSpec:
        key = f"{exchange}.{product}"
        self._check_required(key, raw)
        if not isinstance(raw["tick_sizes"], str):
            raise ValueError(
                f"{PRODUCTS_FILE}: tick_sizes of {key} must be a table name, "
                f"a fixed tick is a table with one level (got {raw['tick_sizes']!r})"
            )

        def look_up(table_name: str, table: dict, name: str):
            if name not in table:
                raise KeyError(
                    f"{PRODUCTS_FILE}: {table_name} has no {name} (used by {key})"
                )
            return table[name]

        session = look_up("sessions", self._sessions, raw["session"])
        expiry_rule = None
        if "expiry_rule" in raw:
            expiry_rule = look_up(
                "expiry_rules", self._expiry_rules, raw["expiry_rule"]
            )
            self._check_expiry_rule(key, expiry_rule, session)
        max_order_qty = None
        if "max_order_qty" in raw:
            max_order_qty = look_up(
                "max_order_qty", self._max_order_qty, raw["max_order_qty"]
            )
            # 每一節都要寫：少寫一節會變成那一節不限，不會報錯
            if set(max_order_qty) != {s.name for s in session.sections}:
                raise ValueError(
                    f"{key}: max_order_qty sections {sorted(max_order_qty)} differ from session {session.name}"
                )
        return ProductSpec(
            exchange=exchange,
            product=product,
            name=raw["name"],
            security_type=raw["security_type"],
            timezone=raw["timezone"],
            currency=raw["currency"],
            calendar_name=raw["calendar"],
            multiplier=raw["multiplier"],
            tick_sizes=look_up("tick_sizes", self._tick_sizes, raw["tick_sizes"]),
            session=session,
            tax_rates=look_up("tax_rates", self._tax_rates, raw["tax_rates"]),
            expiry_rule=expiry_rule,
            initial_margin=raw.get("initial_margin"),
            max_order_qty=max_order_qty,
        )

    @staticmethod
    def _check_required(key: str, raw: dict) -> None:
        kind = raw.get("security_type")
        if kind not in _REQUIRED:
            raise ValueError(
                f"{PRODUCTS_FILE}: {key} has unknown security_type {kind!r}"
            )
        missing = [f for f in (*_REQUIRED_ALL, *_REQUIRED[kind]) if f not in raw]
        if missing:
            raise ValueError(f"{PRODUCTS_FILE}: {key} is missing {', '.join(missing)}")

    @staticmethod
    def _check_expiry_rule(key: str, rule: ExpiryRule, session: Session) -> None:
        """最後交易日換掉的節要在這個商品的交易時段裡。"""
        sections = {s.name for s in session.sections}
        for section in rule.last_trading_day_sections:
            if section not in sections:
                raise ValueError(
                    f"{key}: {section} of {rule.name} is not in session {session.name}"
                )
