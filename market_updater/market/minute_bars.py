"""
tick -> 1 分 K，存成 RAW（例如 TAIFEX.TX.RAW_m1，多一欄交易日），透過 Storage。
已經建過的交易日不再從 tick 重算（tick 存了就是定案的）。update 寫檔並回傳有沒有變、get 拿結果。

每天用哪個 code 的 tick 是期貨專用的部分（_expected_codes：問換月排程那天用哪個合約，跟 rollovers.json、
回測讀 tick 是同一份答案），其他跟商品無關。
從 tick 資料夾裡最早的那天到日曆核對過的那天，每個交易日都要有 tick，缺了就報錯（中間少一天，回測不會發現）。
"""

import logging

from common.calendar import TradingCalendar
from common.products import ProductCatalog
from common.rollover import RolloverSchedule
from market.bars import ticks_to_bars
from reference.rollover import Rollovers
from storage.records import Bar
from storage.store import Storage

EXCHANGE = "TAIFEX"
_BASE_SECONDS = 60  # RAW 是 1 分 K


def raw_code(product: str) -> str:
    """每天的近月接起來、不復權的序列，例如 TAIFEX.TX.RAW。"""
    return f"{EXCHANGE}.{product}.RAW"


class MinuteBars:
    def __init__(self, storage: Storage) -> None:
        self.storage = storage
        self._bars = {}  # 商品 -> list[Bar]，讀過或建過就留著

    def get(self, product: str) -> list[Bar]:
        """RAW 1 分 K（照時間排，有 trading_date）；還沒有回 []。"""
        if product not in self._bars:
            self._bars[product] = self.storage.read_bars(
                raw_code(product), "m1", with_trading_date=True
            )
        return self._bars[product]

    def update(
        self,
        products: ProductCatalog,
        calendar: TradingCalendar,
        rollovers: Rollovers,
        futures: list,
    ) -> bool:
        """
        補上新的交易日並寫回；回傳有沒有變。`futures` 例如 ["TX"]。`rollovers` 要先更新過：當天換月的話，
        那一筆要已經在裡面。
        """
        logging.info("=============== Minute Bar Update ===============")
        changed = False
        for product in futures:
            spec = products.get(EXCHANGE, product)
            schedule = rollovers.get(EXCHANGE, product, calendar.confirmed_through)
            closes = products.session_of(spec).closes
            changed |= self._update_product(product, schedule, calendar, closes)
        return changed

    def _update_product(
        self,
        product: str,
        schedule: RolloverSchedule,
        calendar: TradingCalendar,
        session_closes: tuple,
    ) -> bool:
        expected = self._expected_codes(product, schedule, calendar)
        bars = self.get(product)
        built = {b.trading_date for b in bars}
        new_days = [d for d in sorted(expected) if d not in built]
        if not new_days:
            logging.info(f"[{product}] RAW m1: No update needed (no new tick data)")
            return False

        for day in new_days:
            ticks = self.storage.read_ticks(expected[day], day)
            bars.extend(ticks_to_bars(ticks, day, _BASE_SECONDS, session_closes))
        bars.sort(key=lambda b: b.trading_date)  # 同一天內照時間，sort 是穩定的
        self.storage.write_bars(raw_code(product), "m1", bars, with_trading_date=True)
        logging.info(
            f"[{product}] RAW m1: +{len(new_days)} days (through {new_days[-1]})"
        )
        return True

    def _expected_codes(
        self, product: str, schedule: RolloverSchedule, calendar: TradingCalendar
    ) -> dict:
        """
        {交易日: 那天連續合約的 code}，只到日曆核對過的那天（confirmed_through）：之後的日子可能是還沒發現的
        臨時停市（颱風），等日曆確認了再建。核對過的交易日缺 tick 就丟 FileNotFoundError。
        """
        on_disk = [t.day for t in self.storage.scan_ticks(f"{EXCHANGE}.{product}")]
        if not on_disk or calendar.confirmed_through is None:
            return {}
        last = min(max(on_disk), calendar.confirmed_through)
        if max(on_disk) > last:
            logging.info(
                f"[{product}] ticks after {last} wait until the calendar confirms them"
            )

        expected, missing = {}, []
        for day in calendar.trading_days(min(on_disk), last):
            symbol = schedule.contract_on(day)  # 例如 TX202608
            if symbol is None:
                raise ValueError(
                    f"[{product}] rollovers.json 還沒有換月排程，不知道 {day} 用哪個合約"
                )
            code = f"{EXCHANGE}.{product}.{symbol.removeprefix(product)}"
            if self.storage.tick_file(code, day).exists():
                expected[day] = code
            else:
                missing.append(self.storage.tick_file(code, day).name)
        if missing:
            raise FileNotFoundError(
                f"[{product}] 連續合約缺 {len(missing)} 天的 tick：{', '.join(missing)}"
            )
        return expected
