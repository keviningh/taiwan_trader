"""
期貨做實驗用的進入點（股票見 run_stock.py）：改參數、換委託類型、看績效差多少。

這裡**不做 WT 比對**——一旦偏離基準設定，比對本來就會失敗，那不是錯誤。要驗證引擎
正確性請跑 verify_futures.py。

直接執行這個檔案就好（`python3 backtest/run_futures.py`，或編輯器的執行按鈕）——
腳本模式會把腳本自己的目錄放進 sys.path[0]，所以同目錄的 account / engine 等
模組都找得到。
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
from core.execution.risk_manager import (
    DailyLossLimit,
    FlatBeforeClose,
    MarginRule,
    RiskManager,
)
from core.instrument import Instrument
from core.market.history import MarketHistory
from core.sim.broker import SimBroker
from core.sim.exchange import SimExchange
from strategies.dual_thrust import DualThrust
from strategies.dual_thrust_day import DualThrustDay, DualThrustDayOCA
from strategies.ma_cross_intraday import MaCrossIntraday
from strategies.ma_cross_volume import MaCrossVolume
from strategies.r_breaker import RBreaker, RBreakerScaled

# ---- 報告資訊 ----
OUTPUT_DIR = Path(__file__).resolve().parent / "outputs"
CHART_PATH = OUTPUT_DIR / "summary_futures.png"
TRADES_PATH = OUTPUT_DIR / "trades_futures.csv"  # 交易明細
CHART_DARK = False  # IDE 是深色主題就改 True
CHART_OPEN = True  # 跑完把圖開在現有編輯器視窗的分頁裡

# ---- 測試來源 ----
# INSTRUMENT = Instrument("TAIFEX", "TX", "RAW")
# PERIOD = "tick"
INSTRUMENT = Instrument("TAIFEX", "TX", "HOT")
PERIOD = "m1"
INITIAL_CAPITAL = 2000000
# 交易區間用交易日：TRADING_START 開盤（夜盤開在前一個交易日）到 TRADING_END 收盤，跑一天就寫同一天。
# 引擎從 TRADING_START 往前讀暖身需要的天數（照策略的訂閱算），不從頭讀
TRADING_START = date(2026, 11, 2)
TRADING_END = date(2026, 11, 20)

# ---- 執行假設 ----
FEE_PLAN = "TW_RETAIL"  # 手續費照哪個收費方案（fee_plans.json）
SLIPPAGE_TICKS = 0  # 整數跳。0 = 最樂觀，見決策 #17
SECTION_BOUND = True  # 委託只在所屬那一盤有效，收盤失效
LATENCY = timedelta(0)
## 收盤前平倉
# FLAT_BEFORE_CLOSE: FlatBeforeClose | None = None
FLAT_BEFORE_CLOSE = FlatBeforeClose(
    no_new_within=timedelta(minutes=15),
    flatten_within=timedelta(minutes=5),
    sections=frozenset({"day", "night"}),
)
## 保證金：風險指標（權益 ÷ 佔用的原始保證金）
# MARGIN_RULE: MarginRule | None = None
MARGIN_RULE = MarginRule(
    per_contract=INSTRUMENT.spec.initial_margin,
    no_new_below=1.0,
    flatten_below=0.5,
)
# 單日虧損：一個交易日賠超過 max_loss 元，有部位就平倉、空手就停到換交易日。None = 不限制
DAILY_LOSS: DailyLossLimit | None = None
# DAILY_LOSS = DailyLossLimit(max_loss=50000)

# ---- 策略 ----
STRATEGIES = {
    "dual_thrust": (DualThrust, dict(bar_cnt=50, days=30, k1=0.1, k2=0.1)),
    "dual_thrust_day": (DualThrustDay, dict(days=5, k1=0.1, k2=0.1)),
    "dual_thrust_day_oca": (DualThrustDayOCA, dict(days=5, k1=0.1, k2=0.1)),
    "r_breaker": (RBreaker, dict(qty=1)),
    "r_breaker_scaled": (RBreakerScaled, dict(a=0.35, b=0.07, c=0.25, qty=1)),
    "ma_cross_intraday": (MaCrossIntraday, dict(fast=5, slow=60, qty=1)),
    "ma_cross_volume": (MaCrossVolume, dict(threshold=200, fast=5, slow=60, qty=1)),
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
            max_position=None,
            flat_before_close=FLAT_BEFORE_CLOSE,
            margin=MARGIN_RULE,
            daily_loss=DAILY_LOSS,
        ),
    )
    # engine.set_trading_range(TRADING_START, TRADING_END)  # 不設就從頭跑整份資料

    strategy_cls, params = STRATEGIES["ma_cross_intraday"]
    engine.set_strategy(strategy_cls(**params))
    engine.run()

    result = engine.results()

    path = draw_summary(
        result,
        summarize(result),
        CHART_PATH,
        title=(
            f"回測績效摘要 · {strategy_cls.__name__}　·　{result.start:%Y-%m-%d} ~ {result.end:%Y-%m-%d}"
        ),
        settings={
            "初始資金": f"{INITIAL_CAPITAL:,}",
            **{name: f"{value}" for name, value in params.items()},
            "滑價(跳)": f"{SLIPPAGE_TICKS}",
            "延遲": f"{LATENCY}",
            "盤別失效": "開" if SECTION_BOUND else "關",
            "收盤前平倉": (
                f"{FLAT_BEFORE_CLOSE.no_new_within} / {FLAT_BEFORE_CLOSE.flatten_within}"
                if FLAT_BEFORE_CLOSE
                else "關"
            ),
            "保證金": (
                f"{MARGIN_RULE.no_new_below:.0%} / {MARGIN_RULE.flatten_below:.0%}"
                if MARGIN_RULE
                else "關"
            ),
            "單日虧損": f"{DAILY_LOSS.max_loss:,.0f}" if DAILY_LOSS else "關",
        },
        dark=CHART_DARK,
    )
    write_trades_csv(result.trades, TRADES_PATH)

    if CHART_OPEN:
        open_in_viewer(path)
