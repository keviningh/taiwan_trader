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
from DualThrust import StraDualThrust
from StraRBreaker import StraRBreaker
from wt_config import write_wt_basefiles, write_wt_fees  # noqa: E402

if __name__ == "__main__":
    cfg_path = BACKTEST_DIR / "configbt.yaml"
    storage_dir = PROJECT_ROOT / "storage"
    output_dir = BACKTEST_DIR / "outputs_bt"
    sname = "futures"
    analysis_dir = output_dir / sname
    if analysis_dir.exists():
        shutil.rmtree(analysis_dir)

    # 每次跑都從正本重新折算 WT 的費用設定。正本把稅（products.json）與手續費（fee_plans.json）分開，
    # WT 的格式塞不下兩種型態 —— 生成而不是手動維護兩份，才不會無聲分岔。收費方案跟 verify_futures.py 的 FEE_PLAN 一致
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
    # 從交易日 07-06 的開盤開始：夜盤開在前一個交易日（週五 07-03）15:00。WT 的起點是「標籤 > start」，
    # 第一根標 15:01（收完的時刻）—— 對應 verify_futures.py 的 START = 交易日 07-06。07-03 那一天
    # 是兩邊共同的暖身（資料從 07-02 15:00 開始）
    engine.configBacktest(202607031500, 202609301345)
    engine.configBTStorage(mode="csv", path=str(storage_dir))
    engine.commitBTConfig()

    straInfo = StraDualThrust(
        name=sname,
        code="TAIFEX.TX.HOT",
        barCnt=50,
        period="m1",
        days=30,
        k1=0.1,
        k2=0.1,
        isForStk=False,
    )
    # straInfo = StraRBreaker(
    #     name=sname,
    #     code="TAIFEX.TX.HOT",
    #     barCnt=50,
    #     period="m1",
    #     N=30,
    #     a=0.35,
    #     b=1.07,
    #     c=0.07,
    #     d=0.25,
    #     cleartimes=[[1330, 1345]],
    #     isForStk=False,
    # )
    engine.set_cta_strategy(straInfo)

    engine.run_backtest()
    engine.release_backtest()

    # # 绩效分析
    # output_file = analysis_dir / "analyzing.xlsx"
    # analyst = WtBtAnalyst()
    # analyst.add_strategy(
    #     sname,
    #     folder=str(output_dir),
    #     init_capital=2000000,
    #     rf=0.02,
    #     annual_trading_days=240,
    # )
    # analyst.run_new(outFileName=str(output_file))
