"""
商品設定 storage/reference/products.json（手寫）：交易所 -> 商品，商品沒寫的欄位沿用交易所（例如 calendar、timezone）。
`ticks`（跳動級距）、`sessions`（交易時段）、`taxes`（交易稅）、`expiries`（期貨怎麼到期）是有名字的表，
商品用名字引用。欄位只寫在有意義的商品上，不放空值；每種商品必填哪些看 _REQUIRED。

交易時段的 `sections` 照交易日裡的順序排：時間一路往後、不重疊也不相連，最多跨午夜一次，最後一節不能跨午夜；
跨過午夜的那一節（或跨午夜之前的）屬於前一天開盤。

ProductCatalog 讀檔時就把每張表解析成有型別的物件、全部檢查完；Product 是檔案裡那一筆商品（引用的表是名字），
要那個商品的時段、稅、跳動、到期規則，用 session_of / tax_of / ticks_of / expiry_of 問 catalog。每張表怎麼解析、檢查，在各自的型別裡。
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
    "tick",
    "session",
    "tax",
)
_REQUIRED = {
    "stock": (),
    "etf": (),
    "future": ("expiry", "initial_margin"),
}

_DAY_MINUTES = 24 * 60


class Product(NamedTuple):
    exchg: str
    product: str
    name: str
    security_type: str  # stock / etf / future
    timezone: str
    currency: str
    calendar: str  # calendar.json 的市場，例如 TAIWAN
    multiplier: float
    # 以下是有名字的表的名字（跟檔案一樣），內容用 ProductCatalog.ticks_of / session_of / tax_of / expiry_of 拿
    tick: str  # `ticks` 的表名；固定跳動（期貨）也是一張只有一級的表
    session: str  # `sessions` 的表名
    tax: str  # `taxes` 的表名
    expiry: str | None = None  # `expiries` 的表名，期貨才有
    initial_margin: float | None = None  # 每口原始保證金（元），期貨才有

    @property
    def key(self) -> str:
        """例如 TAIFEX.TX，rollovers.json / brokers.json / storage 共用的鍵。"""
        return f"{self.exchg}.{self.product}"


class Section(NamedTuple):
    """一段連續交易，收盤那一刻算在這一段。跨夜的那段 close < open（15:00 -> 隔天 05:00）。"""

    name: str  # 例如 day、night；`expiries` 用它指定是哪一節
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
            raise ValueError(f"{name} 的節名字重複：{names}")
        cls._check_order(name, sections)
        return cls(name, sections, day_boundary=cls._find_day_boundary(sections))

    @property
    def closes(self) -> tuple[time, ...]:
        """
        各段真的收盤的時刻，照段的順序：收盤那一刻的成交併進該段最後一分鐘（決策 #20）。一整天的一段
        （open == close，7×24）沒有收盤，那一刻是下一個交易日的開盤，不列。
        """
        return tuple(s.close for s in self.sections if s.close != s.open)

    @staticmethod
    def _check_order(name: str, sections: tuple[Section, ...]) -> None:
        """
        sections 要照交易日裡的順序排：沿著時間軸走，下一節在上一節收盤之後才開（不重疊、不相連 —— 相連的話
        收盤那一刻屬於兩節），整天最多跨午夜一次、不超過 24 小時；最後一節不能跨午夜（交易日在最後一節收盤，
        夜盤排到日盤後面就是排反了）。
        """

        def minutes(t: time) -> int:
            return t.hour * 60 + t.minute

        day = 0  # 走到這裡跨過幾次午夜
        start = end = None  # 時間軸上的分鐘數
        for s in sections:
            opens = minutes(s.open) + day * _DAY_MINUTES
            if end is not None:
                if opens == end:
                    raise ValueError(f"{name} 的 {s.name} 跟上一節相連：中間要有空檔")
                if opens < end:  # 兩節中間跨過午夜
                    day += 1
                    opens += _DAY_MINUTES
            closes = minutes(s.close) + day * _DAY_MINUTES
            if closes < opens:  # 這一節跨過午夜
                day += 1
                closes += _DAY_MINUTES
            start = opens if start is None else start
            end = closes
        if day > 1 or end - start > _DAY_MINUTES:
            raise ValueError(
                f"{name} 的節重疊或超過一天：sections 要照交易日裡的順序排"
            )
        if sections[-1].close < sections[-1].open:
            raise ValueError(
                f"{name} 的最後一節跨過午夜：sections 要照交易日裡的順序排，交易日在最後一節收盤"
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


class Expiry(NamedTuple):
    """
    期貨怎麼到期：每個月第 `nth_in_month` 個 `weekday`（遇到非交易日順延到下一個交易日，見 common.contracts）。
    最後交易日那天，`last_trading_day_sections` 裡的節換掉指定的時間（台指期的日盤 13:30 收）。
    """

    name: str  # `expiries` 的表名
    weekday: int  # date.weekday()：週一 = 0
    nth_in_month: int  # 這個月裡的第幾個（第 3 個星期三不一定在第 3 週）
    last_trading_day_sections: dict[
        str, dict[str, time]
    ]  # 節的名字 -> {"open" / "close": 時間}

    @classmethod
    def parse(cls, name: str, raw: dict) -> "Expiry":
        overrides = {}
        for section, fields in raw.get("last_trading_day_sections", {}).items():
            unknown = set(fields) - {"open", "close"}
            if unknown:
                raise ValueError(
                    f"{name} 的 {section} 只能換 open / close，收到 {sorted(unknown)}"
                )
            overrides[section] = {k: time.fromisoformat(v) for k, v in fields.items()}
        return cls(
            name=name,
            weekday=parse_weekday(raw["weekday"]),
            nth_in_month=raw["nth_in_month"],
            last_trading_day_sections=overrides,
        )


class Tax(NamedTuple):
    """稅率，一律是成交金額（價格 × 乘數 × 口數）的比率。"""

    buy: float
    sell: float
    sell_daytrade: float  # 沒有當沖減稅的就等於 sell

    @classmethod
    def parse(cls, raw: dict) -> "Tax":
        return cls(
            buy=raw["buy"],
            sell=raw["sell"],
            sell_daytrade=raw.get("sell_daytrade", raw["sell"]),
        )


class TickLevel(NamedTuple):
    price_from: float  # 含這個價格本身
    tick: float


# 離網格點不到這麼多跳就當作已經在網格上：12.30 / 0.05 算出 245.99999 時不要被推到下一格
_ON_GRID = 1e-8


class TickTable:
    """
    跳動級距：價格由低到高的 TickLevel，每一級從自己的 price_from 開始算格子。固定跳動（期貨）是只有一級的表。
    台股每一級的起點都在兩邊的網格上（1000 是 1 和 5 的倍數），所以對齊後一定是合法價位。
    """

    def __init__(self, levels: tuple[TickLevel, ...]) -> None:
        if not levels or levels[0].price_from != 0:
            raise ValueError(f"跳動級距要從 0 開始：{levels}")
        self.levels = levels
        self._starts = [lv.price_from for lv in levels]

    @classmethod
    def parse(cls, raw: list[dict]) -> "TickTable":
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


class ProductCatalog:
    """
    products.json 讀一次：商品表（"TWSE.STK" -> Product，交易所的欄位已套上）與有名字的表
    （ticks、sessions、taxes、expiries），讀的時候全部解析、檢查完。
    """

    def __init__(self, data: dict) -> None:
        self._tick_tables = {
            name: TickTable.parse(levels) for name, levels in data["ticks"].items()
        }
        self._sessions = {
            name: Session.parse(name, raw) for name, raw in data["sessions"].items()
        }
        self._taxes = {name: Tax.parse(raw) for name, raw in data["taxes"].items()}
        self._expiries = {
            name: Expiry.parse(name, raw)
            for name, raw in data.get("expiries", {}).items()
        }
        self._products: dict[str, Product] = {}
        for exchg, exchange in data["exchanges"].items():
            inherited = {
                k: v for k, v in exchange.items() if k not in ("name", "products")
            }
            for product, own in exchange["products"].items():
                spec = self._build_product(exchg, product, {**inherited, **own})
                self._products[spec.key] = spec

    @classmethod
    def load(cls, reference_path: Path) -> "ProductCatalog":
        path = reference_path / PRODUCTS_FILE
        return cls(json.loads(path.read_text(encoding="utf-8")))

    def get(self, exchg: str, product: str) -> Product:
        key = f"{exchg}.{product}"
        if key not in self._products:
            raise KeyError(f"{PRODUCTS_FILE} 沒有 {key}")
        return self._products[key]

    def all(self) -> list[Product]:
        """全部商品，照檔案裡的順序。"""
        return list(self._products.values())

    def session_of(self, product: Product) -> Session:
        return self._sessions[product.session]

    def tax_of(self, product: Product) -> Tax:
        return self._taxes[product.tax]

    def ticks_of(self, product: Product) -> TickTable:
        return self._tick_tables[product.tick]

    def expiry_of(self, product: Product) -> Expiry:
        if product.expiry is None:
            raise ValueError(f"{product.key} 沒有到期規則（不是期貨）")
        return self._expiries[product.expiry]

    # ---- 建構時的解析與檢查 ----

    def _build_product(self, exchg: str, product: str, raw: dict) -> Product:
        key = f"{exchg}.{product}"
        self._check_required(key, raw)
        if not isinstance(raw["tick"], str):
            raise ValueError(
                f"{PRODUCTS_FILE}：{key} 的 tick 要寫 ticks 的表名，"
                f"固定跳動也是一張只有一級的表（不是 {raw['tick']!r}）"
            )
        for table, names, name in (
            ("ticks", self._tick_tables, raw["tick"]),
            ("sessions", self._sessions, raw["session"]),
            ("taxes", self._taxes, raw["tax"]),
        ):
            if name not in names:
                raise KeyError(f"{PRODUCTS_FILE} 的 {table} 沒有 {name}（{key}）")
        if "expiry" in raw:
            self._check_expiry(key, raw["expiry"], self._sessions[raw["session"]])
        return Product(
            exchg=exchg,
            product=product,
            name=raw["name"],
            security_type=raw["security_type"],
            timezone=raw["timezone"],
            currency=raw["currency"],
            calendar=raw["calendar"],
            multiplier=raw["multiplier"],
            tick=raw["tick"],
            session=raw["session"],
            tax=raw["tax"],
            expiry=raw.get("expiry"),
            initial_margin=raw.get("initial_margin"),
        )

    @staticmethod
    def _check_required(key: str, raw: dict) -> None:
        kind = raw.get("security_type")
        if kind not in _REQUIRED:
            raise ValueError(f"{PRODUCTS_FILE}：{key} 的 security_type {kind!r} 不認得")
        missing = [f for f in (*_REQUIRED_ALL, *_REQUIRED[kind]) if f not in raw]
        if missing:
            raise ValueError(f"{PRODUCTS_FILE}：{key} 少了 {', '.join(missing)}")

    def _check_expiry(self, key: str, name: str, session: Session) -> None:
        """到期規則要存在，最後交易日換掉的節要在這個商品的交易時段裡。"""
        if name not in self._expiries:
            raise KeyError(f"{PRODUCTS_FILE} 的 expiries 沒有 {name}（{key}）")
        sections = {s.name for s in session.sections}
        for section in self._expiries[name].last_trading_day_sections:
            if section not in sections:
                raise ValueError(
                    f"{key}：{name} 的 {section} 不在交易時段 {session.name} 裡"
                )
