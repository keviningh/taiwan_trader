"""
跑回測：要跑什麼都在這裡改。在專案根目錄執行：

    python -m engine.run_backtest
"""

from datetime import date, timedelta
from pathlib import Path

from common.calendar import TradingCalendar
from common.products import ProductCatalog
from engine.assembly import BacktestConfig, build_backtest
from engine.client.client import AccountConfig, StrategyConfig
from engine.client.rules.risk_rules import MarginRule, MaxPosition
from engine.client.rules.strategy_rules import FlatBeforeClose
from engine.reference.fees import FeePlans
from engine.reference.instrument import Instrument
from engine.source.historical.trade_reader import HistoryTicks
from engine.strategies.ma_cross_intraday import MaCrossIntraday

STORAGE = Path(__file__).resolve().parent.parent / "storage"
REFERENCE = STORAGE / "reference"

# ---- 哪個合約：規格、日曆、費用都在這裡查好，後面不再讀設定檔 ----
TX = Instrument.load(
    "TAIFEX.TX.202611",
    ProductCatalog.load(REFERENCE),
    TradingCalendar.load(REFERENCE, "TAIWAN"),
)
TX_FEES = FeePlans.load(REFERENCE).fees("TW_RETAIL", TX.spec)

ACCOUNT = AccountConfig(name="main", initial_capital=2_000_000, fees=TX_FEES)

STRATEGY = StrategyConfig(
    strategy=MaCrossIntraday(fast=20, slow=60, qty=1),
    rules=[
        FlatBeforeClose(
            no_new_within=timedelta(minutes=15),
            flatten_within=timedelta(minutes=5),
            sections=frozenset({"day", "night"}),
        )
    ],
)

# 風控：換策略也一樣要守
RISK_RULES = [
    MaxPosition(max_position=1),
    MarginRule(
        per_contract=TX.spec.initial_margin,
        no_new_below=1.0,
        flatten_below=0.5,
    ),
]

BACKTEST = BacktestConfig(
    reader=HistoryTicks(
        STORAGE / "bin" / "ticks"
    ),  # HistoryBars(STORAGE / "csv", "m1")
    first_day=date(2026, 11, 2),
    last_day=date(2026, 11, 18),
    slippage_ticks=1,
    latency=timedelta(milliseconds=300),
)


def main() -> None:
    engine = build_backtest(
        instrument=TX,
        account=ACCOUNT,
        strategy=STRATEGY,
        risk_rules=RISK_RULES,
        backtest=BACKTEST,
    )
    result = engine.run()
    account = result.account
    print(
        f"{len(result.round_trips)} 趟，毛損益 {account.realized:,.0f}，"
        f"手續費 {account.commission:,.0f}，稅 {account.tax:,.0f}，"
        f"現金 {account.cash:,.0f}，剩 {account.position} 口"
    )


if __name__ == "__main__":
    main()
