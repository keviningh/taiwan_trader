"""
`job.py` 開的另一個程式：從標準輸入拿設定，跑一次回測。

跑的時候印的、出錯的訊息都到標準錯誤，給網頁當進度；標準輸出只有跑完的資料夾名字。
"""

import json
import sys
from contextlib import redirect_stdout
from datetime import date, timedelta
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[2] / "trading"))

from runners.backtest import run_backtest

if __name__ == "__main__":
    settings = json.load(sys.stdin)
    for name in ("first_day", "last_day"):
        if settings[name]:
            settings[name] = date.fromisoformat(settings[name])
    settings["latency"] = timedelta(seconds=settings["latency"])
    with redirect_stdout(sys.stderr):
        output = run_backtest(**settings)
    print(output.name)
