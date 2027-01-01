"""
股票的回歸測試（期貨見 verify_futures.py）：2330 日線的 MaCross 跟 WonderTrader 的輸出逐項比對。

驗的是股票路徑才有的東西：日線 base（收盤後決策、隔天開盤成交）、股票的稅率。四個階段必須全部零差異。
分級跳動驗不到：市價單、滑價 0 時成交價就是開盤價，用不到跳動表；WT 也只有一級跳動。

⚠️ 資料更新後要重跑 backtest_wt/bt_stock.py 產生新的 WT 基準。
"""

import sys
from datetime import date, datetime, timedelta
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
from strategies.ma_cross import MaCross

WT_OUTPUT_DIR = (
    Path(__file__).resolve().parents[1] / "backtest_wt" / "outputs_bt" / "stock"
)

INSTRUMENT = Instrument("TWSE", "STK", "2330")
PERIOD = "d"

# ---- 以下必須跟 backtest_wt/bt_stock.py 完全一致，改動前先確認那邊也改了 ----
INITIAL_CAPITAL = 1_000_000
FEE_PLAN = "TW_RETAIL"  # write_wt_fees(..., fee_plan=...)
FAST = 5  # MaCross(fast=...)
SLOW = 20  # slow=...
QTY = 1000  # WT 策略裡的 trdUnit
SLIPPAGE_TICKS = 0  # set_cta_strategy 沒設 slippage
# WT 的委託不會收盤失效。預約單不受影響：隔天開盤那一根就成交
SECTION_BOUND = False
# WT 是 configBacktest(202103010859, 202601011330)：WT 的日線標籤是 13:30，「標籤 > start」
# 的第一根是 2021-03-02（03-01 二二八補假）；這裡看那根的起點（開盤 09:00）、「起點 >= start」。
# 資料從 2021-01-04 開始，3 月之前有 33 根，WT 的 barCnt=30 一開始就拿得滿
# 交易日：03-01 二二八補假，第一個交易日是 03-02（WT 的第一根也是）；2026-01-01 休市，最後一天是 12-31
START = date(2021, 3, 2)
END = date(2025, 12, 31)
# 費用的量級檢查：沒有復權，兩邊收一樣的費用，只差 csv 寫到小數兩位的捨入（約 1e-6）
FEE_TOLERANCE = 1e-4


def to_bar_labels(run: ComparableRun) -> ComparableRun:
    """
    WT 的成交時間是那根 bar 的標籤（收盤 13:30），這裡的成交記在那根的起點（開盤 09:00，決策 #20）。
    同一根，比對前換成起點 —— 不換的話每一筆都差這幾個小時，階段一整個不一致。
    """
    _, open_time, _ = INSTRUMENT.session.sections[0]

    def label(dt: datetime) -> datetime:
        return datetime.combine(dt.date(), open_time)

    trades = [
        t._replace(entry_dt=label(t.entry_dt), exit_dt=label(t.exit_dt))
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
    engine.set_strategy(MaCross(fast=FAST, slow=SLOW, qty=QTY))
    engine.run()

    matched = compare(
        to_comparable(engine.results()),
        to_bar_labels(
            load_wt_run(WT_OUTPUT_DIR, holidays=INSTRUMENT.calendar.closed_days)
        ),
        wt_fee_has_commission=True,  # 股票手續費按金額比例，跟稅一起折進 WT 的費率
        fee_tolerance=FEE_TOLERANCE,
    )
    if not matched:  # 回歸檢查：有差就以非零結束，不靠人眼看輸出
        sys.exit(1)
