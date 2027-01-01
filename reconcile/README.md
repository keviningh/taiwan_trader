# reconcile

跟 WonderTrader 對帳：同一支策略兩邊各跑一次，逐筆、逐日比。改了引擎的撮合、委託、帳戶或結算，就跑一次。

## 跑

第一次先在專案的根目錄安裝，並用 `market_updater/` 抓好台指期的 1 分 K：

```bash
pip install -e ".[wt]"
```

```bash
python reconcile/run_reconcile.py
```

全部的合約都跑，留倉、日內各一次，大約 20 秒。只想跑某個月份，改 [run_reconcile.py](run_reconcile.py) 最下面的 `CONTRACTS`，例如 `["202611"]`。

## 看結果

留倉、日內各印一份，最後一行是 `PASSED` 或 `FAILED`。`mismatch` 是對不上的趟數，要是 0。

`FAILED` 時會列出前幾筆，全部的在 `reconcile/outputs/<商品>_<overnight 或 intraday>/`：

| 檔案 | 內容 |
|---|---|
| `trips.csv` | 每一趟來回，兩邊並排，和比對的結果 |
| `days.csv` | 每天收盤的損益，兩邊並排 |
| `202611/` | 那個合約兩邊各自的紀錄，和跑的時候印的字 |

**每次執行都會清掉上一次的結果。** 同樣的資料和程式，重跑都一樣，不用留。

怎麼比、哪些不同是已知的、哪些沒有測到，見 [docs/reconcile.md](../docs/reconcile.md)。
