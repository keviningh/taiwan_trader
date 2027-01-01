"""
回歸測試：用基準設定跑一次，跟 WonderTrader 的輸出逐項比對。

這不是實驗，是**引擎正確性的驗證**——每次重構（改記帳、改撮合、改資料結構）之後都該跑，
四個階段必須全部零差異。如果變了，就是重構弄壞了什麼。

沒有它的話，引擎就算算錯帳也照樣會印出漂亮的數字，而你不會發現——這是回測最危險的
失敗模式：不是報錯，是安靜地給你錯的答案。

⚠️ 資料更新後（跑過 market_updater）要重跑 backtest_wt/bt_futures.py 產生新的 WT 基準，
   而且要先刪掉 storage/his/min1/TAIFEX/HOT.dsb——那是 WT 的快取，來源 csv 改了
   它不會自動失效。
"""

import sys
from datetime import date, timedelta
from pathlib import Path

# common/ 在專案根目錄；直接執行這個檔時 sys.path 只有 backtest/（放最後，自己的模組先找到）
sys.path.append(str(Path(__file__).resolve().parents[1]))

from analysis.compare import ComparableRun, compare, load_wt_run, to_comparable
from core.account import Account, Commission
from core.engine import BacktestEngine
from core.execution.risk_manager import RiskManager
from core.instrument import Instrument
from core.market.history import MarketHistory
from core.sim.broker import SimBroker
from core.sim.exchange import SimExchange
from strategies.dual_thrust import DualThrust

# WonderTrader 的回測輸出目錄。裡面有哪些檔案是 analysis/compare.py 的知識，
# 「它放在哪裡」才是這裡的事。
WT_OUTPUT_DIR = (
    Path(__file__).resolve().parents[1] / "backtest_wt" / "outputs_bt" / "futures"
)

INSTRUMENT = Instrument("TAIFEX", "TX", "HOT")
PERIOD = "m1"

# ---- 以下必須跟 backtest_wt/bt_futures.py 完全一致，改動前先確認那邊也改了 ----
INITIAL_CAPITAL = 500000  # analyst.add_strategy(init_capital=...)
FEE_PLAN = "TW_RETAIL"  # write_wt_fees(..., fee_plan=...)
BAR_CNT = 50  # StraDualThrust(barCnt=...)
DAYS = 30  # days=...
K1 = 0.1
K2 = 0.1
SLIPPAGE_TICKS = 0  # 跟 bt_futures.py 的 set_cta_strategy(slippage=...) 一致。
SECTION_BOUND = False  # WT 的委託不會收盤失效
# 交易日：07-06 開盤（夜盤 07-03 15:00）到 09-30 收盤。WT 那邊是 configBacktest(202607031500, 202609301345)
# —— WT 的起點是「標籤 > start」，第一根標 15:01，兩邊從同一根開始決策。07-03 那一天是兩邊共同的暖身
START = date(2026, 7, 6)
END = date(2026, 9, 30)
# 費用的量級檢查：WT 用 HOT 價算稅、這裡用真實金額，每筆差的就是那天的復權係數，所以總和的相對差
# 不會超過區間內係數偏離 1 最多的那天。多留 1e-3 給捨入 —— 要擋的是差好幾個數量級的設定錯誤
FEE_TOLERANCE = (
    max(
        abs(INSTRUMENT.factor_for(d) - 1)
        for d in INSTRUMENT.calendar.trading_days(START, END)
    )
    + 1e-3
)


def to_bar_labels(run: ComparableRun) -> ComparableRun:
    """
    WT 的成交時間是那根 bar 的標籤（收完的時刻，跟 csv 一樣），這裡的成交記在那根的起點（決策 #20）。
    同一根，比對前換成起點 —— 不換的話每一筆都差一分鐘，階段一整個不一致。
    """
    minute = timedelta(minutes=1)
    trades = [
        t._replace(entry_dt=t.entry_dt - minute, exit_dt=t.exit_dt - minute)
        for t in run.trades
    ]
    return run._replace(trades=trades)


if __name__ == "__main__":
    engine = BacktestEngine(
        history=MarketHistory(INSTRUMENT, period=PERIOD),
        account=Account(
            INITIAL_CAPITAL,
            multiplier=INSTRUMENT.spec.multiplier,
            tax=INSTRUMENT.tax,
            commission=Commission.load(FEE_PLAN, INSTRUMENT.key),
        ),
        broker=SimBroker(
            SimExchange(
                INSTRUMENT,
                slippage_ticks=SLIPPAGE_TICKS,
                section_bound=SECTION_BOUND,
                ticks_in=None,
                latency=timedelta(0),
            ),
            latency=timedelta(0),  # WT 下單即時
        ),
        risk=RiskManager(
            max_position=None, flat_before_close=None, margin=None, daily_loss=None
        ),
    )
    engine.set_trading_range(START, END)
    engine.set_strategy(DualThrust(bar_cnt=BAR_CNT, days=DAYS, k1=K1, k2=K2))
    engine.run()

    matched = compare(
        to_comparable(engine.results()),
        to_bar_labels(
            load_wt_run(WT_OUTPUT_DIR, holidays=INSTRUMENT.calendar.closed_days)
        ),
        wt_fee_has_commission=False,  # 期貨手續費每口固定，WT 的費率裝不下，只剩稅
        fee_tolerance=FEE_TOLERANCE,
    )
    if not matched:  # 回歸檢查：有差就以非零結束，不靠人眼看輸出
        sys.exit(1)
