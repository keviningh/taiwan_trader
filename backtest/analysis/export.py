"""
把回測結果落地成 csv。刻意維持**零第三方依賴**——只用標準庫的 csv。

跟 report.py 的分工：report 是「給人看」（終端機排版、PNG 版面），這裡是「給機器讀」
（Excel、pandas、diff、grep）。兩者都吃 BacktestResult，但目標讀者不同。

**四捨五入到源資料的解析度**：引擎讀的是 HOT 復權序列，價格在源 csv 裡就是 2 位小數
（復權是把整數的 RAW 價乘上係數去接合換月，所以那些小數是真的）。但成交價未必等於
bar 價——停損單成交在「計算出來的軌位」上，會帶出更多位數，那些是浮點表示誤差而不是
精度。寫 2 位是對齊資料實際有的解析度：寫更多是宣稱不存在的精度，寫成整數則會把復權
的真實小數抹掉。

⚠️ 損益欄位是用**未四捨五入**的成交價算的。拿 CSV 裡 round 過的價格去反推 gross_pnl，
最後一位可能對不起來——要逐位對得上請直接用 BacktestResult，不要用這份匯出。

為什麼不放進 report.py：那支已經 881 行而且 import matplotlib。只想要一份交易明細
的人不該被迫裝繪圖套件。

寫去哪裡由呼叫端決定（run_*.py 用自己的 OUTPUT_DIR），這裡不知道專案路徑——跟
compare.py 同一個原則。

對應 TODO 的 [0.5]：讓每次回測可重現且可追溯。權益曲線的匯出之後也放這裡。
"""

import csv
from pathlib import Path

from core.account import Trade

# 時間格式寫到秒。bar 是 m1，秒數理論上恆為 0，但寫出來才不會讓下游猜精度。
DT_FORMAT = "%Y-%m-%d %H:%M:%S"

# 價格 2 位：對齊 HOT 源資料的解析度（見上方 docstring）。
# 金額 2 位：錢的慣例。手續費本來就是整數，這裡統一格式而已。
PRICE_DECIMALS = 2
MONEY_DECIMALS = 2

TRADE_HEADER = [
    "no",  # 第幾筆，從 1 開始
    "side",  # LONG / SHORT，由 qty 的正負推出來（衍生）
    "qty",  # 帶號口數，原始值：正為多、負為空
    "entry_dt",
    "entry_price",
    "exit_dt",
    "exit_price",
    "holding_sec",  # 持倉秒數（衍生）
    "gross_pnl",  # 未扣手續費
    "fee",  # 這一趟來回的總費用（開 + 平）
    "net_pnl",  # gross_pnl - fee（衍生）
    "cum_net_pnl",  # 累計淨損益（衍生）
]


def trade_rows(trades: list[Trade]) -> list[list]:
    """
    把 Trade 攤平成 csv 的列。衍生欄位在這裡算，口徑跟 metrics.py 一致：
    「淨」一律是已扣手續費（見 metrics.trade_stats 的勝敗定義）。
    """
    rows = []
    cum = 0.0
    for i, t in enumerate(trades, start=1):
        net = t.gross_pnl - t.fee
        cum += net
        rows.append(
            [
                i,
                "LONG" if t.qty > 0 else "SHORT",
                t.qty,
                t.entry_dt.strftime(DT_FORMAT),
                round(t.entry_price, PRICE_DECIMALS),
                t.exit_dt.strftime(DT_FORMAT),
                round(t.exit_price, PRICE_DECIMALS),
                int((t.exit_dt - t.entry_dt).total_seconds()),
                round(t.gross_pnl, MONEY_DECIMALS),
                round(t.fee, MONEY_DECIMALS),
                round(net, MONEY_DECIMALS),
                round(cum, MONEY_DECIMALS),
            ]
        )
    return rows


def write_trades_csv(trades: list[Trade], path: str | Path) -> Path:
    """
    把每一趟來回寫成 csv，回傳實際寫出的路徑。

    沒有交易時仍然會寫出一個「只有表頭」的檔案，而不是不寫——不然你分不出
    「這次沒交易」和「這次根本沒跑到」。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(TRADE_HEADER)
        writer.writerows(trade_rows(trades))
    return path
