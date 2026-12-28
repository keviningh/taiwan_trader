"""
跑回測：要跑什麼都在這裡改。在專案根目錄執行：

    python -m engine.run_backtest
"""

from datetime import date, timedelta
from pathlib import Path

from common.calendar import TradingCalendar
from common.products import ProductCatalog
from engine.assembly import AccountConfig, build_backtest
from engine.client.rules.risk_rules import MarginRule, MaxPosition
from engine.client.rules.strategy_rules import FlatBeforeClose
from engine.client.strategy.strategy_runner import StrategyConfig
from engine.reference.instrument import Instrument
from engine.source.historical.history_ticks import HistoryTicks
from engine.strategies.ma_cross_intraday import MaCrossIntraday

STORAGE = Path(__file__).resolve().parent.parent / "storage"
REFERENCE = STORAGE / "reference"

# ---- 跑哪個合約、哪幾天 ----
TX = Instrument.load(
    "TAIFEX.TX.202611",
    ProductCatalog.load(REFERENCE),
    TradingCalendar.load(REFERENCE, "TAIWAN"),
)
FIRST_DAY = date(2026, 11, 2)  # 交易日，兩端都含
LAST_DAY = date(2026, 11, 18)
READER = HistoryTicks(STORAGE / "bin" / "ticks")  # HistoryBars(STORAGE / "csv", "m1")

# ---- 成交的假設 ----
SLIPPAGE_TICKS = 1
LATENCY = timedelta(milliseconds=300)

# ---- 帳戶和策略 ----
ACCOUNT = AccountConfig(
    name="main",
    fee_plan="TW_RETAIL",
    strategies=[
        StrategyConfig(
            name="ma",
            strategy=MaCrossIntraday(fast=20, slow=60, qty=1),
            instrument=TX,
            initial_capital=2_000_000,
            strategy_rules=[
                FlatBeforeClose(
                    no_new_within=timedelta(minutes=15),
                    flatten_within=timedelta(minutes=5),
                    sections=frozenset({"day", "night"}),
                )
            ],
            risk_rules=[
                MaxPosition(max_position=1),
                MarginRule(
                    per_contract=TX.spec.initial_margin,
                    no_new_below=1.0,
                    flatten_below=0.5,
                ),
            ],
        ),
    ],
)


def main() -> None:
    engine = build_backtest(
        ACCOUNT,
        FIRST_DAY,
        LAST_DAY,
        READER,
        reference_path=REFERENCE,
        slippage_ticks=SLIPPAGE_TICKS,
        latency=LATENCY,
    )
    result = engine.run()
    for name, account in result.accounts.items():
        print(
            f"{name}：{len(result.round_trips(name))} 趟，毛損益 {account.realized:,.0f}，"
            f"手續費 {account.commission:,.0f}，稅 {account.tax:,.0f}，"
            f"現金 {account.cash:,.0f}，剩 {account.position} 口"
        )


if __name__ == "__main__":
    main()
