# 策略

框架在 `engine/client/strategy/`，實際的策略在 `engine/strategies/`，一支一個檔。總覽見 [README.md](README.md)。

| 檔案 | 內容 |
|---|---|
| `strategy.py` | `Strategy`：每支策略的基底，寫策略只要看這個檔 |
| `strategy_runner.py` | `StrategyConfig`：跑一支策略要給什麼；`StrategyRunner`：把一支策略的零件接在一起 |
| `strategy_account.py` | `StrategyAccount`：這支策略自己的部位、損益、費用 |

`strategies/` 用到 `client/`，反過來不行：框架只認得基底，不認得任何一支策略。

## 寫一支策略

繼承 `Strategy`，在 `__init__` 收參數、填好 `inputs` 和 `main`，再寫 `decide`：

```python
class MaCrossIntraday(Strategy):
    def __init__(self, fast: int, slow: int, qty: int) -> None:
        self.inputs = {"m1": TimeBars("m1", count=slow + 1)}   # 要哪些資料
        self.main = "m1"                                       # 哪條 K 收完要問它

    def decide(self, market: MarketData, account: StrategyAccount) -> list[Order]:
        closes = [b.close for b in market.series("m1")]
        ...
        return [MarketOrder(Side.BUY, 1)]
```

- **`decide` 回傳這一刻想要在外面的單，整份重講**；沒講到的就撤掉。同一種單、同一個方向只能有一張。
- 兩個參數都只讀不改，`market` 只用 `series`。
- 收盤前平倉、部位上限不寫在策略裡，是規則，見 [oms.md](oms.md)。

## 跑一支策略

```python
StrategyConfig(
    name="ma",                       # 同一個帳戶裡不能重複，單號用它開頭
    strategy=MaCrossIntraday(fast=5, slow=20, qty=1),
    instrument=tx,
    initial_capital=1_000_000,
    strategy_rules=[FlatBeforeClose(...)],   # 沒有就寫 []
    risk_rules=[MaxPosition(max_position=1)],
)
```

## StrategyRunner

一支策略一個，執行順序都寫在這裡。不認得時鐘和匯流排：現在幾點由外面傳進來，要送的、發生過的都放在回傳值裡。

| 方法 | 照順序做什麼 |
|---|---|
| `on_status(status, now)` | 記下交易日、哪一節；開收盤時規則和在外的單再看一次 |
| `on_trade(trade, now)` | 更新價格 → 條件單有沒有碰到 → 規則再看一次 |
| `decide(market, now)` | 問策略 → 交給 OMS |
| `on_report(report, now)` | 先記帳 → 再給 OMS，它才看得到新的部位 |
| `review(now)` | 時間到了再看一次，什麼時候叫看 `next_check(now)` |

OMS 要做的事經過條件單、執行器變成請求。回傳的有兩種：請求送 Gateway；平掉的來回、擋下的單、平不掉的通知拿去記錄。

- **收盤那一刻收完的 K 不問策略**：已經送不出單，問了只會多出一批擋單。做預約單時要改成會問，只有日 K 的策略才能跑。
- **規則說停（`HALT`）也不問**；只准減倉、平倉時照問，由 OMS 改寫。
- **成交的標記由這裡記**：訊息只放匯流排上要用的資料，成交回報不帶 `tag`，所以送出時記下單號對應的標記。
