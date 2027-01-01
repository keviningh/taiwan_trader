"""
更新換月表 `rollovers.json`，這裡是唯一的寫入者，格式見 common/rollover.py。

從 `start` 那天的近月補到日曆核對過的那天，記過的不動。換月日由到期規則算，不用連網，也不看有沒有逐筆檔。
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
    dump_rollovers,
    parse_rollovers,
    read_rollovers,
)

EXCHANGE = "TAIFEX"
# 到期前幾個交易日換到下個月；0 = 到期日當天還用它，隔一個交易日才換
_ROLL_DAYS_BEFORE_EXPIRY = 0


class Rollovers:
    """rollovers.json：load 讀檔，update 補上缺的換月並寫回。"""

    def __init__(self, path: Path, data: dict) -> None:
        self.path = path
        self._data = data

    @classmethod
    def load(cls, reference_path: Path) -> "Rollovers":
        return cls(reference_path / ROLLOVERS_FILE, read_rollovers(reference_path))

    def update(
        self,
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
            rules = ContractRules(catalog.get(EXCHANGE, product), calendar)
            rollovers = parse_rollovers(key, self._data.get(key, {}))
            added = self._add_missing(rules, rollovers, start)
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

    def _add_missing(
        self, rules: ContractRules, rollovers: list[Rollover], start: date
    ) -> int:
        """
        從 `start` 那天的近月到日曆核對過的那天，缺的換月加進 `rollovers`，回傳加了幾筆。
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
                    )
                )
                added += 1
            month = next_month
        rollovers.sort()
        return added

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
