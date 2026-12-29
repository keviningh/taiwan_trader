"""
某一檔在某個交易日，每一節實際幾點開、幾點收（有日期）。期貨、股票都適用。

products.json 的 Session 是固定的時刻表，沒有日期、不分合約；這裡加上日曆（夜盤開在前一個交易日）與到期規則
（台指期最後交易日的日盤 13:30 收，同一天其他月份照常 13:45）。
"""

from datetime import date, datetime, time, timedelta
from typing import NamedTuple

from common.calendar import TradingCalendar
from common.contracts import ContractRules
from common.products import ProductSpec
from common.symbol import Symbol


class DatedSection(NamedTuple):
    """某個交易日的一節。用欄位名取值，不要照位置拆開（之後會加欄位）。"""

    name: str  # products.json 的節名字，例如 day、night
    opens_at: datetime
    closes_at: datetime


class ProductSessions:
    """
    一個商品的每一檔，某個交易日有哪幾節。`symbol` 是具體的那一檔：TAIFEX.TX.202607、TWSE.STK.2330；
    連續合約（HOT）要先查出當天是哪個月份。
    """

    def __init__(self, spec: ProductSpec, calendar: TradingCalendar) -> None:
        if calendar.name != spec.calendar_name:
            raise ValueError(
                f"{spec.key} uses calendar {spec.calendar_name}, got {calendar.name}"
            )
        self._spec = spec
        self._calendar = calendar
        self._contracts = ContractRules(spec, calendar) if spec.expiry_rule else None

    def sections_on(self, symbol: Symbol, day: date) -> list[DatedSection]:
        """交易日 `day` 的每一節，照時間排。不是交易日、合約已經到期都報錯。"""
        if not self._calendar.is_trading_day(day):
            raise ValueError(f"{day} is not a trading day for {symbol}")
        expiry = self.expiry_date(symbol)
        if expiry is not None and day > expiry:
            raise ValueError(f"{symbol} expired on {expiry}, no trading on {day}")

        session = self._spec.session
        changes = {}  # 節的名字 -> 最後交易日換掉的時間
        if day == expiry:
            changes = self._spec.expiry_rule.last_trading_day_sections

        dated = []
        for s in session.sections:
            s = s._replace(**changes.get(s.name, {}))
            if s.open == s.close:
                raise ValueError(
                    f"{session.name}: {s.name} lasts a whole day, not supported yet"
                )
            # 交易日分界（含）之後開盤的節（期貨夜盤 15:00）開在前一個交易日
            on_previous = (
                session.day_boundary != time(0) and s.open >= session.day_boundary
            )
            open_date = self._calendar.previous_trading_day(day) if on_previous else day
            # 收盤早於開盤就是跨過午夜；週五的夜盤收在週六，所以是日曆日 +1
            close_date = (
                open_date + timedelta(days=1) if s.close < s.open else open_date
            )
            dated.append(
                DatedSection(
                    name=s.name,
                    opens_at=datetime.combine(open_date, s.open),
                    closes_at=datetime.combine(close_date, s.close),
                )
            )
        return dated

    def expiry_date(self, symbol: Symbol) -> date | None:
        """最後交易日；不會到期的（股票）是 None。"""
        if symbol.product_key != self._spec.key:
            raise ValueError(f"{symbol} does not belong to {self._spec.key}")
        if self._contracts is None:
            return None
        return self._contracts.expiry_date(symbol.future_month)

    def expiry_close(self, symbol: Symbol) -> datetime | None:
        """最後交易日的收盤；不會到期的是 None。"""
        day = self.expiry_date(symbol)
        return None if day is None else self.sections_on(symbol, day)[-1].closes_at
