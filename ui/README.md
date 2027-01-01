# ui

在瀏覽器跑回測、看結果、比較。

![回測結果的總覽：指標、權益和回撤](../docs/images/ui-overview.png)

## 打開

第一次先在專案的根目錄安裝，並用 `market_updater/` 抓好行情：

```bash
pip install -e ".[ui]"
```

然後執行，瀏覽器會自己打開 http://127.0.0.1:8800 ：

```bash
python ui/run_backtest_ui.py
```

- 分頁關掉了，再點一次網址就好。
- 按 `Ctrl+C` 關掉，正在跑的回測也會停。
- 只有這台電腦連得到。

## 使用

左上角有三種模式：

| 模式 | 怎麼用 |
|---|---|
| 跑回測 | 填參數，按「執行」。點左邊某一次，會帶入那次的設定 |
| 回測結果 | 點左邊某一次，看指標、K 線、每一趟交易 |
| 比較 | 在左邊勾 2 到 5 次同一個商品的，按「執行」 |

清單就是 `trading/outputs/` 裡的資料夾。不想要的，在「回測結果」按右上角的「刪除」；正在跑的要先停掉。

策略寫在 `trading/strategies/`，加了新策略要重開才選得到，見 [trading/README.md](../trading/README.md)。

為什麼這樣設計，見 [docs/ui.md](../docs/ui.md)。
