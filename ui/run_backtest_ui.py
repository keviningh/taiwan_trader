"""
開回測的 UI：在瀏覽器跑回測、看 `trading/outputs/` 裡的結果。直接執行這個檔，瀏覽器會自己打開；第一次要先在專案根目錄裝：

    pip install -e ".[ui]"

只有這台電腦連得到。分頁關掉了，再點印出來的網址就好；這個程式停掉，網頁就讀不到資料，正在跑的回測也會停。
"""

import sys
import webbrowser
from pathlib import Path
from threading import Timer

# 回測的紀錄、入口都在 trading/；它不知道有 UI
sys.path.append(str(Path(__file__).resolve().parents[1] / "trading"))

import uvicorn
from backtest.server import create_app
from runners.backtest import OUTPUTS

PORT = 8800

if __name__ == "__main__":
    url = f"http://127.0.0.1:{PORT}"
    print(f"backtest UI: {url} (Ctrl+C to stop)")
    Timer(1, webbrowser.open, [url]).start()  # 下一行會一直跑，等它開好再打開網頁
    uvicorn.run(create_app(OUTPUTS), host="127.0.0.1", port=PORT, log_level="warning")
