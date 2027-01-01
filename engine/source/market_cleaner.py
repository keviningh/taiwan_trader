"""整理行情，再分給 Gateway 和策略端：不能用的成交丟掉，漏掉的收盤補上，重複的開盤不理。"""

from dataclasses import replace
from typing import NamedTuple

from engine.messages.market import Status, StatusKind, Trade


class Cleaned(NamedTuple):
    items: list[Status | Trade]  # 整理好的，照順序往下送
    dropped: str  # 成交被丟掉的理由，空字串是沒有丟


class MarketCleaner:
    def __init__(self) -> None:
        self._opening: Status | None = None  # 最近一次開盤，收盤後還留著
        self._is_open = False

    def clean(self, item: Status | Trade) -> Cleaned:
        if isinstance(item, Trade):
            reason = self._reject(item)
            return Cleaned([] if reason else [item], reason)
        return Cleaned(self._on_status(item), dropped="")

    def _on_status(self, status: Status) -> list[Status]:
        if status.kind is StatusKind.CLOSE:
            self._is_open = False
        if status.kind is not StatusKind.OPEN:
            return [status]

        items = [status]
        if self._is_open:
            last = self._opening
            if status.closes_at == last.closes_at:  # 重複的
                return []
            close = replace(
                last, dt=last.closes_at, kind=StatusKind.CLOSE, closes_at=None
            )
            items = [close, status]  # 上一節的收盤漏了，先補
        self._opening = status
        self._is_open = True
        return items

    def _reject(self, trade: Trade) -> str:
        """這一筆不能用的理由，空字串是可以用。"""
        if trade.price <= 0 or trade.volume <= 0:
            return "price or volume is not positive, dropped"
        s = self._opening
        if s is None or not s.dt <= trade.dt <= s.closes_at:
            return "outside the section, dropped"
        return ""
