"""
Manual diagnostic tool: dump a single .dsb tick/bar file to .csv so its contents can be
eyeballed. Not part of the daily update pipeline (market_updater/update_taiwan.py) - run this by
hand when you want to check what actually got written to a .dsb file.
"""

from pathlib import Path

from wtpy.wrapper.WtDtHelper import WtDataHelper

# ---- Settings: edit these before running ----
PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = (
    PROJECT_ROOT / "storage" / "bin" / "ticks" / "TAIFEX.TX.202607"
)  # folder containing the .dsb file (one per contract)
FILE = "TAIFEX.TX.202607_tick_20260715.dsb"  # the .dsb file to convert
IS_BAR = False  # True if FILE holds bar data instead of tick data
OUT_DIR = None  # None = write the .csv next to the source .dsb file

if __name__ == "__main__":
    src = (Path(SRC_PATH) / FILE).resolve()
    if not src.exists():
        print(f"Path not found: {src}")
    else:
        helper = WtDataHelper()
        data = (
            helper.read_dsb_bars(str(src))
            if IS_BAR
            else helper.read_dsb_ticks(str(src))
        )
        if data is None:
            print(f"Failed to read {src}")
        else:
            out_dir = Path(OUT_DIR).resolve() if OUT_DIR else src.parent
            out_dir.mkdir(parents=True, exist_ok=True)
            csv_path = out_dir / (src.stem + ".csv")

            df = data.to_df()
            df.to_csv(csv_path, index=False)
            print(f"{src} -> {csv_path} ({len(df)} rows)")
