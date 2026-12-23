"""
期貨不復權的連續序列：照換月排程，每天取那天用的合約的 1 分 K（ContractBars）接起來，交給 ContinuousBars 復權。
只在記憶體裡，不存檔。

每天用哪個合約問換月排程（跟 rollovers.json、回測讀 tick 是同一份答案）。
從 tick 資料夾裡最早的那天到日曆核對過的那天，每個交易日那天的合約都要有 1 分 K，缺了就報錯（中間少一天，回測不會發現）。
"""

from common.calendar import TradingCalendar
from market.contract_bars import ContractBars
from reference.rollover import Rollovers
from storage.records import Bar
from storage.store import Storage

EXCHANGE = "TAIFEX"


class StitchedBars:
    def __init__(
        self,
        storage: Storage,
        contract_bars: ContractBars,
        calendar: TradingCalendar,
        rollovers: Rollovers,
    ) -> None:
        """`contract_bars`、`rollovers` 要先更新過：當天換月的話，那一筆要已經在裡面。"""
        self.storage = storage
        self.contract_bars = contract_bars
        self.calendar = calendar
        self.rollovers = rollovers
        self._bars = {}  # 商品 -> list[Bar]

    def get(self, product: str) -> list[Bar]:
        """連續序列的 1 分 K（照時間排，有 trading_date，價格是當天合約的）；還沒有資料回 []。"""
        if product not in self._bars:
            self._bars[product] = self._stitch(product)
        return self._bars[product]

    def _stitch(self, product: str) -> list[Bar]:
        confirmed = self.calendar.confirmed_through
        on_disk = [t.day for t in self.storage.scan_ticks(f"{EXCHANGE}.{product}")]
        if not on_disk or confirmed is None:
            return []
        schedule = self.rollovers.get(EXCHANGE, product, confirmed)

        by_code: dict[str, dict] = {}  # code -> {交易日: [Bar]}
        bars, missing = [], []
        for day in self.calendar.trading_days(
            min(on_disk), min(max(on_disk), confirmed)
        ):
            symbol = schedule.contract_on(day)  # 例如 TX202608
            if symbol is None:
                raise ValueError(
                    f"[{product}] rollovers.json 還沒有換月排程，不知道 {day} 用哪個合約"
                )
            code = f"{EXCHANGE}.{product}.{symbol.removeprefix(product)}"
            if code not in by_code:
                grouped = by_code[code] = {}
                for b in self.contract_bars.get(code):
                    grouped.setdefault(b.trading_date, []).append(b)
            day_bars = by_code[code].get(day)
            if day_bars:
                bars.extend(day_bars)
            else:
                missing.append(f"{code} {day}")
        if missing:
            raise FileNotFoundError(
                f"[{product}] 連續合約缺 {len(missing)} 天的 1 分 K：{', '.join(missing)}"
            )
        return bars
