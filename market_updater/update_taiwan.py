"""
台灣市場的更新進入點：追蹤清單（要下載哪些行情）寫在這裡，照依賴順序跑每一段。
輸出到 storage.DATA_ROOT 底下的 reference/、csv/、bin/ticks/。
"""

import logging
import sys
from datetime import date
from pathlib import Path

# common/ 在專案根目錄；直接執行這個檔時 sys.path 只有 market_updater/（放最後，自己的 storage/ 先找到）
sys.path.append(str(Path(__file__).resolve().parents[1]))

from common.products import ProductCatalog
from market.continuous import ContinuousBars
from market.contract_bars import ContractBars
from market.futures import FuturesMarket
from market.stitched_bars import StitchedBars
from market.stocks import StockMarket
from reference.calendar import Calendars
from reference.instruments import Instruments
from reference.rollover import Rollovers
from sources.taifex import TaifexClient
from sources.taiwan_server import TaiwanServer
from sources.tpex import TpexClient
from sources.twse import TwseClient
from storage.store import DATA_ROOT, Storage
from storage.wt_dsb import WtDsb

CALENDAR = "TAIWAN"  # 這個進入點處理的市場
STOCKS = ["TWSE.2330", "TPEX.3374"]
FUTURES = ["TX"]
TICK_MONTHS = 2  # 期貨 tick 每天存近月往後數幾個月份：近月與下個月
BAR_PERIODS = ["m1"]  # 期貨從 tick 建的週期，標籤跟回測端的 Period 一樣（"m5"、"d"）
# 期貨的資料從這天開始（tick 從 2026-07-03 起）：換月排程與名冊的期貨合約都從這天的近月算起
FUTURES_START = date(2026, 7, 1)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s"
    )
    reference_path = DATA_ROOT / "reference"
    storage = Storage(DATA_ROOT, WtDsb())

    server = TaiwanServer(
        twse=TwseClient(request_interval=0.5),
        tpex=TpexClient(request_interval=0.5),
        taifex=TaifexClient(request_interval=0.5),
    )
    catalog = ProductCatalog.load(reference_path)  # 手寫的設定，程式不會改，一開始就讀

    # 參考資料：不依賴行情。更新完的結果直接交給下游，不用再讀檔
    calendars = Calendars.load(reference_path)
    calendars.update(CALENDAR, server)
    calendar = calendars.get(CALENDAR)
    rollovers = Rollovers.load(reference_path)
    rollovers_changed = rollovers.update(
        server, catalog, calendar, FUTURES, start=FUTURES_START
    )
    instruments = Instruments.load(reference_path)
    instruments.update_stocks(server, STOCKS)
    instruments.update_futures(
        catalog, calendar, FUTURES, start=FUTURES_START, months=TICK_MONTHS
    )

    # 行情下載：股票日線的檔名要用名冊的商品
    StockMarket(server, storage, instruments, calendar, STOCKS).update_daily_bars()
    FuturesMarket(server, storage, catalog, calendar, FUTURES).update_ticks(
        months=TICK_MONTHS
    )

    # 行情建構：每個合約的 1 分 K 從 tick 建；連續合約照換月排程把各合約接起來、復權，上游有變才重建
    contract_bars = ContractBars(storage)
    contract_changed = contract_bars.update(catalog, calendar, FUTURES)
    stitched = StitchedBars(storage, contract_bars, calendar, rollovers)
    ContinuousBars(storage).update(
        catalog,
        calendar,
        stitched,
        rollovers,
        FUTURES,
        BAR_PERIODS,
        inputs_changed=contract_changed or rollovers_changed,
    )
