"""
煙霧測試：確認 backtest 的模組都載得進來、路徑常數仍然指得對。

這支不驗策略邏輯（那是 [0.1] / [0.2] 的事），只驗「模組結構與路徑」沒被弄壞——
尤其是各模組用 __file__ 推出來的那幾個路徑（`config.py` 已刪，見決策 #19）。

為什麼這裡是 `import core.engine` 而不是 `import backtest.core.engine`：
backtest 刻意維持平坦模組（進入點 run_*.py / verify_*.py 就住在裡面，可以直接用
編輯器的執行按鈕跑），靠 pyproject.toml 的 `pythonpath = ["backtest"]` 把那個
目錄推進 sys.path。core/ 與 analysis/ 沒有 __init__.py，是 namespace package。
"""

import importlib
from pathlib import Path

import pytest

MODULES = [
    "core.instrument",
    "core.market.bars",
    "core.market.history",
    "core.market.ticks",
    "core.account",
    "core.engine",
    "core.execution.client_order",
    "core.execution.order_manager",
    "core.execution.risk_manager",
    "core.sim.broker",
    "core.sim.exchange",
    "analysis.metrics",
    "analysis.compare",
    "strategies.dual_thrust",
    "strategies.dual_thrust_day",
]


@pytest.mark.parametrize("name", MODULES)
def test_module_imports(name):
    importlib.import_module(name)


def test_report_needs_matplotlib():
    """analysis.report 屬於 plot 那一層。沒裝 matplotlib 時應該乾脆地失敗，不是靜默降級。"""
    pytest.importorskip("matplotlib")
    importlib.import_module("analysis.report")


def test_strategies_resolves_inside_backtest():
    """
    `strategies` 這個名字在 repo 裡有兩個：backtest/strategies/ 與
    backtest_wt/strategies/（WonderTrader 那側）。平坦模式下靠 sys.path 決定選到誰，
    所以釘住它。
    """
    from strategies import dual_thrust

    # 不能只看路徑裡有沒有 "backtest"：backtest_wt 也有
    assert Path(dual_thrust.__file__).parents[1].name == "backtest"


def test_data_modules_locate_the_project_root():
    """
    `config.py` 已經刪掉 —— 路徑改由「誰要讀它」自己管（決策 #19）。這條釘住那些
    模組仍然找得到參考資料與行情資料，免得哪天搬檔案時無聲地指到別的地方。
    """
    from core import account, instrument
    from core.market import bars, ticks

    assert instrument.PROJECT_ROOT.name == "taiwan_trader"
    assert instrument.REFERENCE_DIR.name == "reference"
    assert account.FEE_PLANS_PATH.parent.name == "reference"
    assert bars.CSV_DIR.parent.name == "storage"
    assert ticks.TICKS_DIR.parent.parent.name == "storage"


@pytest.mark.parametrize("name", ["verify_futures", "verify_stock"])
def test_wt_output_dir_survives_the_subdirectory_move(name):
    """
    WT 對帳來源的路徑原本寫在 compare.py，用 __file__ 往上推一層；compare.py 搬進
    analysis/ 之後那樣會少算一層。現在由 verify_*.py 自己算 —— 只有它們用得到。
    """
    verify = importlib.import_module(name)

    assert verify.WT_OUTPUT_DIR.parent.parent.name == "backtest_wt"
