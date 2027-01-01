"""
期貨連續合約：不復權的連續序列（StitchedBars）照換月排程往回復權，合成各週期，存成 HOT（例如 TAIFEX.TX.HOT_m1；回測端與 WT
讀的也是這個名字），透過 Storage。上游（1 分 K、換月排程）有變或 HOT 檔不存在才整份重建。
係數由換月排程算到 1 分 K 的最後一天（common.rollover 的 RolloverSchedule），交給 bars.back_adjust。
"""

import logging
from datetime import date

from common.calendar import TradingCalendar
from common.products import ProductCatalog
from common.sessions import DatedSection, ProductSessions
from common.symbol import Symbol
from market.bars import aggregate, back_adjust
from market.stitched_bars import StitchedBars
from reference.rollover import Rollovers
from storage.records import Bar
from storage.store import Storage

EXCHANGE = "TAIFEX"


class ContinuousBars:
    def __init__(self, storage: Storage) -> None:
        self.storage = storage

    def get(self, product: str, period: str) -> list[Bar]:
        """連續合約的 bar（沒有 trading_date）；還沒有回 []。"""
        return self.storage.read_bars(self._symbol(product), period)

    def update(
        self,
        catalog: ProductCatalog,
        calendar: TradingCalendar,
        stitched: StitchedBars,
        rollovers: Rollovers,
        futures: list,
        periods: list,
        inputs_changed: bool,
    ) -> bool:
        """
        `periods` 跟回測端的 Period 同樣的標籤，例如 ["m1", "m5", "d"]。`inputs_changed` 是 1 分 K 或換月排程
        這次有沒有變；單獨跑、不知道上游有沒有變就傳 True（整份重建）。回傳有沒有重建。
        """
        logging.info("=============== Continuous Bar Update ===============")
        rebuilt = False
        for product in futures:
            symbol = self._symbol(product)
            missing = [
                p for p in periods if not self.storage.bar_file(symbol, p).exists()
            ]
            if not inputs_changed and not missing:
                logging.info(
                    f"[{product}] HOT: No update needed (no new bars, no new rollovers)"
                )
                continue

            m1 = stitched.get(product)
            if not m1:
                logging.error(f"[{product}] HOT: Skipped, no 1-minute bars yet")
                continue
            # 新合約還沒有資料的換月不算：只算到 1 分 K 的最後一天
            schedule = rollovers.get(EXCHANGE, product, through=m1[-1].trading_date)
            try:
                _ = schedule.factors  # 缺結算價會報錯
            except ValueError as e:
                logging.warning(f"[{product}] HOT: Skipped, {e}")
                continue
            sessions = ProductSessions(catalog.get(EXCHANGE, product), calendar)

            def sections_on(day: date) -> list[DatedSection]:
                """連續合約那天的節 = 當天用的合約的節（結算日 13:30 收）。"""
                return sessions.sections_on(schedule.contract_on(day), day)

            for period in periods:
                bars = m1 if period == "m1" else aggregate(m1, period, sections_on)
                self.storage.write_bars(
                    symbol, period, back_adjust(bars, schedule.factor)
                )
                logging.info(
                    f"[{product}] HOT {period}: rebuilt (through {m1[-1].trading_date})"
                )
            rebuilt = True
        return rebuilt

    @staticmethod
    def _symbol(product: str) -> str:
        return str(Symbol(EXCHANGE, product, "HOT"))
