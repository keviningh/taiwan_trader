# 策略

基底在 `engine/client/strategy.py`，實際的策略在 engine 外面的 `trading/strategies/`，一支一個檔，寫好後加進對照表 `registry.py`。總覽見 [README.md](README.md)。

| 檔案 | 內容 |
|---|---|
| `strategy.py` | `Strategy`：每支策略的基底，寫策略只要看這個檔 |
| `engine/account.py` | `Account`：部位、損益、費用。`Client` 自己有一個，策略只能看 |

策略用到 engine，反過來不行：engine 只認得基底，不認得任何一支策略。

## 寫一支策略

繼承 `Strategy`，在 `__init__` 收參數、填好 `inputs` 和 `main`，再寫 `decide`。要用的都從 `engine` import：

```python
from engine import (
    Account, MarketData, MarketOrder, OrderIntent, Side, Strategy, TimeBars,
)


class MaCrossIntraday(Strategy):
    rules = [FlatBeforeClose(...)]                             # 交易規則，不寫就是沒有

    def __init__(self, fast: int, slow: int, qty: int) -> None:
        self.inputs = {"m1": TimeBars("m1", count=slow + 1)}   # 要哪些資料
        self.main = "m1"                                       # 哪條 K 收完要問它

    def decide(self, market: MarketData, account: Account) -> list[OrderIntent]:
        closes = [b.close for b in market.series("m1")]
        ...
        return [MarketOrder(Side.BUY, 1)]
```

- **`decide` 回傳這一刻想要在外面的單，整份重講**；沒講到的就撤掉，已經送出的市價單除外（撤不掉）。同一種單、同一個方向只能有一張。
- 兩個參數都只讀不改，`market` 只用 `series`。
- **要看行情的寫在 `decide`，只看時間、部位、錢的寫成規則**：均線反向出場在 `decide`，收盤前平倉在 `rules`。
- **策略只列出規則，由 OMS 執行**（見 [oms.md](oms.md)）：`decide` 要等 K 收完才會被問，用 60 分 K 的話，收盤前最後一次是 12:45，自己平會太早或來不及。
- 部位上限、保證金是風控，不寫在策略裡。

## 跑一支策略

在 `registry.py` 加一行，之後用代稱選：

```python
STRATEGIES = {
    "MaCrossIntraday": StrategyEntry(MaCrossIntraday, {"fast": 20, "slow": 60, "qty": 1}),
}
```

- **參數要寫齊**：少寫、寫錯名字，開跑前就報錯。只想改這一次的，執行時給 `params`。
- **要換交易規則**，寫一個子類別換掉 `rules`，另外取一個代稱。
- 組裝時規則會複製一份，開跑之後再改沒有作用。

合約、資金、風控不在這裡：換策略不用動它們，見 [README.md](README.md) 的「組裝與啟動」。

## Client

在 `engine/client/client.py`。一支策略的零件都由它接，執行順序寫在這裡：

| 什麼時候 | 方法 | 照順序做什麼 |
|---|---|---|
| 開收盤、換交易日 | `_on_status` | 記下交易日、哪一節 → 規則和在外的單再看一次 → 交給 `MarketData` |
| 來一筆成交 | `_on_trade` | 更新價格 → 條件單有沒有碰到 → 規則再看一次 → 交給 `MarketData` 合 K |
| K 收完了 | `_decide` | 問策略 → 交給 OMS |
| 來一個回報 | `_on_report` | 執行器先看，子單換回母單 → 記帳 → 再給 OMS，它才看得到新的部位 |
| 時間到了 | `_on_time` | 執行器該再送、再撤的 → 規則和在外的單再看一次；什麼時候要叫由 OMS 和執行器的 `next_check` 說 |
| 來一份帳戶快照、到期結算 | `_on_account` | 快照：跟自己帳戶的部位、現金核對，收盤後的再記一次權益；結算：把剩下的部位結掉 |
| 開盤期間每分鐘 | `_on_equity_time` | 記一次權益，只記錄，不影響決定 |

收到的行情已經由 `MarketCleaner` 整理過（見 [source.md](../../docs/engine/source.md)），這裡不再檢查。

OMS 的結果都走 `_handle_oms`：條件單 → 執行器。執行器的結果都走 `_handle_executor`：請求先送去 Gateway，再記錄，最後用 `_report_up` 處理回報。送出的請求、平掉的來回、擋下的單、平不掉的通知、風控的限制變了、有問題的成交、權益發到 `log`。

- **收盤那一刻收完的 K 也問策略**：日 K 就是這時候收完的。這時只收預約單，一般的單會擋下、記下來。
- **規則說停（`HALT`）也不問**；只准減倉、平倉時照問，由 OMS 改寫。
- **成交的標記由這裡記**：訊息只放匯流排上要用的資料，成交回報不帶 `tag`，所以送出時記下單號對應的標記。
