"""
更新換月排程 storage/reference/rollovers.json（格式、RolloverSchedule 與係數規則在 common/rollover.py；這裡是唯一的寫入者）。
- 換月日是新合約使用的第一天，由到期規則（common.contracts）往前推 _ROLL_DAYS_BEFORE_EXPIRY 個交易日算出，不看 tick 檔。
  HOT 怎麼接只有這裡決定：連續合約（market/stitched_bars.py）與回測都讀 rollovers.json
- 兩個價格都是換月日前一個交易日的結算價：先用每日結算價；到期合約在到期日當天沒有（是 0），改用最後結算價，
  而且這天必須就是它的到期日

從 `start` 那天的近月補到今天已經發生的換月，已經有的不動（`start` 往前調，缺的會補上）。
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

    def get(self, exchg: str, product: str, through: date) -> RolloverSchedule:
        """更新後的排程，係數算到 `through`，直接交給下游（不用重讀檔）；還沒有換月就是空的。"""
        key = f"{exchg}.{product}"
        return RolloverSchedule(parse_rollovers(key, self._data.get(key, {})), through)

    def update(
        self,
        server: TaiwanServer,
        products: ProductCatalog,
        calendar: TradingCalendar,
        futures: list,
        start: date,
    ) -> bool:
        """`futures` 例如 ["TX"]，從 `start` 那天的近月補到今天；有新增就寫回檔案，回傳有沒有變。"""
        logging.info("=============== Rollover Update ===============")
        changed = False
        for product in futures:
            key = f"{EXCHANGE}.{product}"
            spec = products.get(EXCHANGE, product)
            rules = ContractRules(products, spec, calendar)
            rollovers = parse_rollovers(key, self._data.get(key, {}))
            added = self._update_product(server, rules, product, rollovers, start)
            if added:
                self._data[key] = dump_rollovers(rollovers)
                changed = True
            logging.info(
                f"[Rollover] {key}: +{added} rollovers ({len(rollovers)} total)"
            )

        if changed:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(self._data, indent=4, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        return changed

    def _update_product(
        self,
        server: TaiwanServer,
        rules: ContractRules,
        product: str,
        rollovers: list[Rollover],
        start: date,
    ) -> int:
        """補上缺的換月（加進 `rollovers`），回傳新增幾筆；抓不到就停在那裡，下次再補。"""
        today = date.today()
        known = {r.date for r in rollovers}
        added = 0
        month = rules.front_month(start)
        while True:
            roll_date = self._roll_date(rules, month)
            if roll_date > today:
                return added
            if roll_date not in known:
                rollover = self._build(server, rules, product, month, roll_date)
                if rollover is None:
                    return added
                rollovers.append(rollover)
                added += 1
            month = add_months(month, 1)

    def _build(
        self,
        server: TaiwanServer,
        rules: ContractRules,
        product: str,
        month: date,
        roll_date: date,
    ) -> Rollover | None:
        next_month = add_months(month, 1)
        price_date = rules.calendar.previous_trading_day(roll_date)
        try:
            settlements = server.fetch_futures_settlements(product, price_date)
        except Exception as e:
            logging.error(f"[Rollover] {product} settlements {price_date} failed: {e}")
            return None

        old_settle = settlements.get(month, 0.0)
        new_settle = settlements.get(next_month, 0.0)
        if not new_settle:
            logging.error(
                f"[Rollover] {rules.symbol(next_month)} has no settlement on {price_date}"
            )
            return None
        if not old_settle:
            old_settle = self._final_settlement(
                server, rules, product, month, price_date
            )
            if old_settle is None:
                return None

        return Rollover(
            date=roll_date,
            from_symbol=rules.symbol(month),
            to_symbol=rules.symbol(next_month),
            price_date=price_date,
            old_settle=old_settle,
            new_settle=new_settle,
        )

    def _final_settlement(
        self,
        server: TaiwanServer,
        rules: ContractRules,
        product: str,
        month: date,
        price_date: date,
    ) -> float | None:
        """到期合約在到期日當天的最後結算價；price_date 不是它的到期日就是資料有問題。"""
        cache_key = (product, month.year)
        if cache_key not in self._finals:
            try:
                self._finals[cache_key] = server.fetch_final_settlements(
                    product, month.year
                )
            except Exception as e:
                logging.error(
                    f"[Rollover] {product} final settlements {month.year} failed: {e}"
                )
                return None

        final = self._finals[cache_key].get(month)
        if final is None:
            logging.error(f"[Rollover] {rules.symbol(month)} has no final settlement")
            return None
        settle_day, price = final
        if settle_day != price_date:
            logging.error(
                f"[Rollover] {rules.symbol(month)} settles on {settle_day}, "
                f"but the price is needed for {price_date}"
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
