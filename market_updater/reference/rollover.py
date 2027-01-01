"""
更新換月排程 storage/reference/rollovers.json（格式、RolloverSchedule 與係數規則在 common/rollover.py；這裡是唯一的寫入者）。
- 換月日是新合約使用的第一天，由到期規則（common.contracts）往前推 _ROLL_DAYS_BEFORE_EXPIRY 個交易日算出，不看 tick 檔。
  HOT 怎麼接只有這裡決定：連續合約（market/stitched_bars.py）與回測都讀 rollovers.json
- 兩個價格都是換月日前一個交易日的結算價：先用每日結算價；到期合約在到期日當天沒有（是 0），改用最後結算價，
  而且這天必須就是它的到期日
- 換月日和合約不用連網就能記，結算價抓不到就空著，下次再補

從 `start` 那天的近月補到日曆核對過的那天，價格齊的不動（`start` 往前調，缺的會補上）。
"""

import json
import logging
from datetime import date
from pathlib import Path

from common.calendar import TradingCalendar
from common.contracts import ContractRules, add_months
from common.products import ProductCatalog
from common.rollover import (
    ROLLOVERS_FILE,
    Rollover,
    RolloverSchedule,
    dump_rollovers,
    parse_rollovers,
    read_rollovers,
)
from sources.taiwan_server import TaiwanServer

EXCHANGE = "TAIFEX"
# 連續合約在到期前幾個交易日換到下個月；0 = 到期日當天還用它，隔一個交易日才換
_ROLL_DAYS_BEFORE_EXPIRY = 0


class Rollovers:
    """
    rollovers.json：load 讀檔，update 補上缺的換月並寫回，get 取出某個商品的換月排程。
    只讀不更新就不用呼叫 update，也就不需要 server。
    """

    def __init__(self, path: Path, data: dict) -> None:
        self.path = path
        self._data = data
        self._finals = {}  # (商品, 年) -> {月份: (最後結算日, 價格)}，同一年的換月共用一次請求

    @classmethod
    def load(cls, reference_path: Path) -> "Rollovers":
        return cls(reference_path / ROLLOVERS_FILE, read_rollovers(reference_path))

    def get(self, exchange: str, product: str, through: date) -> RolloverSchedule:
        """更新後的排程，係數算到 `through`，直接交給下游（不用重讀檔）；還沒有換月就是空的。"""
        key = f"{exchange}.{product}"
        return RolloverSchedule(parse_rollovers(key, self._data.get(key, {})), through)

    def update(
        self,
        server: TaiwanServer,
        catalog: ProductCatalog,
        calendar: TradingCalendar,
        futures: list,
        start: date,
    ) -> bool:
        """`futures` 例如 ["TX"]，從 `start` 那天的近月補到日曆核對過的那天；有變就寫回檔案，回傳有沒有變。"""
        logging.info("=============== Rollover Update ===============")
        changed = False
        for product in futures:
            key = f"{EXCHANGE}.{product}"
            spec = catalog.get(EXCHANGE, product)
            rules = ContractRules(spec, calendar)
            rollovers = parse_rollovers(key, self._data.get(key, {}))
            added = self._add_missing(rules, rollovers, start)
            filled = self._fill_prices(server, product, rollovers)
            if added or filled:
                self._data[key] = dump_rollovers(rollovers)
                changed = True
            logging.info(
                f"[Rollover] {key}: +{added} rollovers, +{filled} settlement prices "
                f"({len(rollovers)} total)"
            )

        if changed:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(self._data, indent=4, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        return changed

    def _add_missing(
        self, rules: ContractRules, rollovers: list[Rollover], start: date
    ) -> int:
        """
        從 `start` 那天的近月到日曆核對過的那天，缺的換月加進 `rollovers`，結算價先空著；不用連網。回傳加了幾筆。
        還沒核對的不記：到期日可能遇到臨時停市而順延，記了就不會再改。
        """
        confirmed = rules.calendar.confirmed_through
        if confirmed is None:
            return 0
        known = {r.date for r in rollovers}
        added = 0
        month = rules.front_month(start)
        while (roll_date := self._roll_date(rules, month)) <= confirmed:
            next_month = add_months(month, 1)
            if roll_date not in known:
                rollovers.append(
                    Rollover(
                        date=roll_date,
                        from_symbol=rules.symbol(month),
                        to_symbol=rules.symbol(next_month),
                        price_date=rules.calendar.previous_trading_day(roll_date),
                        old_settle=None,
                        new_settle=None,
                    )
                )
                added += 1
            month = next_month
        rollovers.sort()
        return added

    def _fill_prices(
        self, server: TaiwanServer, product: str, rollovers: list[Rollover]
    ) -> int:
        """補上還空著的結算價，回傳補了幾筆；抓不到就停在那裡，下次再補。"""
        filled = 0
        for i, rollover in enumerate(rollovers):
            if rollover.old_settle is not None and rollover.new_settle is not None:
                continue
            prices = self._fetch_prices(server, product, rollover)
            if prices is None:
                break
            old_settle, new_settle = prices
            rollovers[i] = rollover._replace(
                old_settle=old_settle, new_settle=new_settle
            )
            filled += 1
        return filled

    def _fetch_prices(
        self, server: TaiwanServer, product: str, rollover: Rollover
    ) -> tuple[float, float] | None:
        """一次換月的兩個結算價（舊合約、新合約）；有一個抓不到就回 None。"""
        day = rollover.price_date
        try:
            settlements = server.fetch_futures_settlements(product, day)
        except Exception as e:
            logging.warning(f"[Rollover] {product} settlements {day} left empty: {e}")
            return None

        new_settle = settlements.get(rollover.to_symbol.future_month, 0.0)
        if not new_settle:
            logging.warning(
                f"[Rollover] {rollover.to_symbol} has no settlement on {day}"
            )
            return None
        old_settle = settlements.get(rollover.from_symbol.future_month, 0.0)
        if not old_settle:
            old_settle = self._final_settlement(server, product, rollover)
        return None if old_settle is None else (old_settle, new_settle)

    def _final_settlement(
        self, server: TaiwanServer, product: str, rollover: Rollover
    ) -> float | None:
        """到期合約在到期日當天的最後結算價；price_date 不是它的到期日就是資料有問題。"""
        symbol = rollover.from_symbol
        month = symbol.future_month
        cache_key = (product, month.year)
        if cache_key not in self._finals:
            try:
                self._finals[cache_key] = server.fetch_final_settlements(
                    product, month.year
                )
            except Exception as e:
                logging.warning(
                    f"[Rollover] {product} final settlements {month.year} left empty: {e}"
                )
                return None

        final = self._finals[cache_key].get(month)
        if final is None:
            logging.warning(f"[Rollover] {symbol} has no final settlement")
            return None
        settle_day, price = final
        if settle_day != rollover.price_date:
            logging.error(
                f"[Rollover] {symbol} settles on {settle_day}, "
                f"but the price is needed for {rollover.price_date}"
            )
            return None
        return price

    @staticmethod
    def _roll_date(rules: ContractRules, month: date) -> date:
        """
        `month` 換成下個月合約的那天，回傳的是新合約使用的第一天：到期日往前推 _ROLL_DAYS_BEFORE_EXPIRY 個交易日，
        再往後一個交易日（0 就是到期後的第一個交易日）。
        """
        last_day = rules.expiry_date(month)
        for _ in range(_ROLL_DAYS_BEFORE_EXPIRY):
            last_day = rules.calendar.previous_trading_day(last_day)
        return rules.calendar.next_trading_day(last_day)
