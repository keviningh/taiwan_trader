"""
跑回測：要跑什麼都在這裡改，最下面選跑法。直接執行這個檔就好；第一次要先在專案根目錄裝 engine：

    pip install -e .
"""

from datetime import datetime, timedelta
from pathlib import Path

from runners.months import run_months
from strategies.ma_cross_intraday import MaCrossIntraday

from engine import (
    AccountConfig,
    BacktestConfig,
    BarReader,
    FeePlans,
    HistoryLoader,
    Instrument,
    MarginRule,
    MaxPosition,
    ProductCatalog,
    TickReader,
    TradingCalendar,
    build_backtest,
)

STORAGE = Path(__file__).resolve().parent.parent / "storage"
REFERENCE = STORAGE / "reference"
OUTPUTS = Path(__file__).resolve().parent / "outputs"  # 每次執行一個資料夾

# ---- 哪個合約：規格、日曆、費用都在這裡查好。逐月跑只用它的規格和費用，每個合約都一樣 ----
TX = Instrument.load(
    "TAIFEX.TX.202611",
    ProductCatalog.load(REFERENCE),
    TradingCalendar.load(REFERENCE, "TAIWAN"),
)
TX_FEES = FeePlans.load(REFERENCE).fees("TW_RETAIL", TX.spec)

ACCOUNT = AccountConfig(initial_capital=2_000_000, fees=TX_FEES)

STRATEGY = MaCrossIntraday(fast=20, slow=60, qty=1)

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
    # reader=TickReader(STORAGE / "bin" / "ticks"),
    reader=BarReader(STORAGE / "csv", "m1"),
    history=HistoryLoader(STORAGE),
    first_day=None,  # 交易日，例如 date(2026, 11, 2)；None 是有資料的全部
    last_day=None,
    slippage_ticks=1,
    latency=timedelta(milliseconds=300),
)


def run_product() -> None:
    """台指期每個合約接著跑。"""
    results = run_months(
        "TAIFEX.TX",
        reference=REFERENCE,
        account=ACCOUNT,
        strategy=STRATEGY,
        risk_rules=RISK_RULES,
        backtest=BACKTEST,
        output=_output("TAIFEX.TX"),
    )
    _report(list(results.values()))


def run_contract() -> None:
    """只跑 `TX` 這一個合約。"""
    engine = build_backtest(
        instrument=TX,
        account=ACCOUNT,
        strategy=STRATEGY,
        risk_rules=RISK_RULES,
        backtest=BACKTEST,
        output=_output(TX.symbol),
    )
    _report([engine.run()])


def _output(name: str) -> Path:
    """這次執行的紀錄放在哪。"""
    strategy = type(STRATEGY).__name__
    return OUTPUTS / f"{strategy}_{name}_{datetime.now():%Y%m%d_%H%M%S}"


def _report(results: list) -> None:
    accounts = [r.account for r in results]
    print(
        f"{sum(len(r.round_trips) for r in results)} round trips, "
        f"gross {sum(a.realized for a in accounts):,.0f}, "
        f"commission {sum(a.commission for a in accounts):,.0f}, "
        f"tax {sum(a.tax for a in accounts):,.0f}, "
        f"cash {accounts[-1].cash:,.0f}, position {accounts[-1].position}"
    )


if __name__ == "__main__":
    run_product()
    # run_contract()
