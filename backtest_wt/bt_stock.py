import os
import shutil
import sys
from pathlib import Path

from wtpy import EngineType, WtBtEngine
from wtpy.apps import WtBtAnalyst

BACKTEST_DIR = Path(__file__).resolve().parent  # backtest_wt
PROJECT_ROOT = BACKTEST_DIR.parent  # taiwan_trader

os.chdir(BACKTEST_DIR)
# 這幾行必須在下面的 import 之前 —— 腳本模式雖然會自動把 backtest_wt/ 放進 sys.path[0]，
# 但被當成模組載入時不會，明寫出來才不依賴呼叫方式。專案根目錄是給 wt_config 用的 common/。
sys.path.insert(0, str(BACKTEST_DIR))
sys.path.append(str(BACKTEST_DIR / "strategies"))
sys.path.append(str(PROJECT_ROOT))
from MaCross import MaCross
from wt_config import write_wt_basefiles, write_wt_fees  # noqa: E402

if __name__ == "__main__":
    cfg_path = BACKTEST_DIR / "configbt.yaml"
    storage_dir = PROJECT_ROOT / "storage"
    output_dir = BACKTEST_DIR / "outputs_bt"
    sname = "stock"
    analysis_dir = output_dir / sname
    if analysis_dir.exists():
        shutil.rmtree(analysis_dir)

    # 每次跑都從正本重新折算 WT 的費用設定。正本把稅（products.json）與手續費（fee_plans.json）分開，
    # WT 的格式塞不下兩種型態 —— 生成而不是手動維護兩份，才不會無聲分岔。收費方案跟 verify_stock.py 的 FEE_PLAN 一致
    reference_dir = storage_dir / "reference"
    write_wt_fees(reference_dir, "TW_RETAIL", BACKTEST_DIR / "common" / "fees.json")
    # 品種、合約、交易時段、假日同理：configbt.yaml 的 basefiles 指向這裡產生的檔
    write_wt_basefiles(reference_dir, BACKTEST_DIR / "common")

    # 创建一个运行环境，并加入策略
    engine = WtBtEngine(EngineType.ET_CTA, outDir=str(output_dir))
    engine.init(
        folder=str(BACKTEST_DIR),
        cfgfile=str(cfg_path),
    )
    # WT 的起點是「標籤 > start」、日線標籤是 13:30：第一根是 2021-03-02（03-01 二二八補假）。
    # 對應 verify_stock.py 的 START = 交易日 2021-03-02
    engine.configBacktest(202103010859, 202601011330)
    engine.configBTStorage(mode="csv", path=str(storage_dir))
    engine.commitBTConfig()

    straInfo = MaCross(
        name=sname, code="TWSE.STK.2330", barCnt=30, period="d", fast=5, slow=20
    )
    engine.set_cta_strategy(straInfo)

    engine.run_backtest()
    engine.release_backtest()
