"""
股票做實驗用的進入點（期貨見 run_futures.py）：改參數、換策略、看績效差多少。

這裡**不做 WT 比對**——要驗證引擎正確性請跑 verify_stock.py。

直接執行這個檔案就好（`python3 backtest/run_stock.py`，或編輯器的執行按鈕）。
"""

import sys
from datetime import date, timedelta
from pathlib import Path

# common/ 在專案根目錄；直接執行這個檔時 sys.path 只有 backtest/（放最後，自己的模組先找到）
sys.path.append(str(Path(__file__).resolve().parents[1]))

from analysis.export import write_trades_csv
from analysis.metrics import summarize
from analysis.report import draw_summary, open_in_viewer
from core.account import Account, Commission
from core.engine import BacktestEngine
from core.execution.risk_manager import RiskManager
from core.instrument import Instrument
from core.market.history import MarketHistory
from core.sim.broker import SimBroker
from core.sim.exchange import SimExchange
from strategies.ma_cross import MaCross

# ---- 報告資訊 ----
OUTPUT_DIR = Path(__file__).resolve().parent / "outputs"
CHART_PATH = OUTPUT_DIR / "summary_stock.png"
TRADES_PATH = OUTPUT_DIR / "trades_stock.csv"
CHART_DARK = False  # IDE 是深色主題就改 True
CHART_OPEN = True  # 跑完把圖開在現有編輯器視窗的分頁裡

# ---- 測試來源 ----
INSTRUMENT = Instrument("TWSE", "STK", "2330")
PERIOD = "d"
INITIAL_CAPITAL = 1_000_000
# 交易區間用交易日：TRADING_START 開盤到 TRADING_END 收盤。引擎從 TRADING_START 往前讀暖身需要的天數
TRADING_START = date(2024, 1, 2)
TRADING_END = date(2026, 10, 1)

# ---- 執行假設 ----
FEE_PLAN = "TW_RETAIL"  # 手續費照哪個收費方案（fee_plans.json）
SLIPPAGE_TICKS = 0  # 整數跳，照價格所在那一級的跳動
SECTION_BOUND = True  # 委託只在所屬那一盤有效，收盤失效（日線策略要送預約單）
LATENCY = timedelta(0)

# ---- 策略 ----
# qty 是股數，一張是 1,000 股
STRATEGIES = {
    "ma_cross": (MaCross, dict(fast=5, slow=20, qty=1000)),
}

if __name__ == "__main__":
    history = MarketHistory(INSTRUMENT, period=PERIOD)
    engine = BacktestEngine(
        history=history,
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
                ticks_in=history.ticks_in,
                latency=timedelta(0),
            ),
            latency=LATENCY,
        ),
        risk=RiskManager(
            max_position=None, flat_before_close=None, margin=None, daily_loss=None
        ),
    )
    # engine.set_trading_range(TRADING_START, TRADING_END)  # 不設就跑整份資料

    strategy_cls, params = STRATEGIES["ma_cross"]
    engine.set_strategy(strategy_cls(**params))
    engine.run()

    result = engine.results()

    path = draw_summary(
        result,
        summarize(result),
        CHART_PATH,
        title=(
            f"回測績效摘要 · {INSTRUMENT.contract} {strategy_cls.__name__}"
            f"　·　{result.start:%Y-%m-%d} ~ {result.end:%Y-%m-%d}"
        ),
        settings={
            "初始資金": f"{INITIAL_CAPITAL:,}",
            **{name: f"{value}" for name, value in params.items()},
            "滑價(跳)": f"{SLIPPAGE_TICKS}",
            "延遲": f"{LATENCY}",
            "盤別失效": "開" if SECTION_BOUND else "關",
        },
        dark=CHART_DARK,
    )
    write_trades_csv(result.trades, TRADES_PATH)

    if CHART_OPEN:
        open_in_viewer(path)
