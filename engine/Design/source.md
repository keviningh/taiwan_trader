# 資料源

程式在 `engine/source/`。總覽見 [README.md](README.md)。

## 以 tick 為本

實盤收到的是 tick，所以資料源放出的只有**交易狀態**（`Status`）與**成交**（`Trade`）。只有 K 棒的時段，K 棒在資料源
拆成近似的 tick；交易所之後的各層看不出差別，撮合一律逐筆。

代價：K 棒的時段，一根 K 裡兩張單都觸發時，先後看拆的路徑，不是悲觀規則。真的 tick 不受影響。

## 播放：`HistoricalSource`

```python
HistoricalSource(clock, feeds, first_day, last_day, catalog, calendar, schedules)
source.start(exchange.on_data)
```

- **feed 給合約或商品**：
  - 合約（`TAIFEX.TX.202608`）：播到它的最後交易日就停。
  - 商品（`TAIFEX.TX`）：每天照換月排程（`schedules`）只播當天用的合約，換月自動換。近月一定已經掛牌，tick 也每天都有存。
  - 同一個商品給了商品又給它的合約會報錯：同一個合約會播兩次。
- **訊息一律帶真實的合約代號**：撮合、部位都照真實合約。當成連續的商品來看是策略端的事。
- **一天一天產生**：每個 feed 是一個 generator，播完一天才讀下一天，記憶體裡最多一天份。多個 feed 用 `heapq.merge` 照時間合成一條。
- **一次放一筆進 clock**，處理完才放下一筆（見 [clock.md](clock.md)）。

### 交易狀態

照日曆和商品的交易時段產生，**每個合約各自的**，不看有沒有資料（沒資料就是有開收盤、沒成交）。

| 狀態 | 時間 |
|---|---|
| 換交易日、開盤 | 每一節開盤那一刻；換交易日在當天第一節開盤，排在開盤前 |
| 收盤 | 每一節收盤那一刻 |

- 開盤時間在交易日分界（含）之後的節在前一個交易日開：台指期交易日 D 的夜盤是前一個交易日 15:00 開、隔天 05:00 收。
- 到期合約的最後交易日，節照到期規則換時間（台指期日盤 13:30 收）。
- 股票沒有到期規則，分界是 00:00，所有節都在當天。

### 同一時刻的先後

換交易日 → 開盤 → 五檔 → 成交 → 收盤；不同合約照代號。tick 會用到：開盤集合競價的成交在開盤之後，收盤那一筆在收盤之前。

### 檢查

每筆成交都要落在它的交易日、那個合約的某一節裡（開盤 ≤ 時間 ≤ 收盤，收盤那一刻算這一節），對不上就報錯：日曆或資料有錯。
K 棒拆出的 tick 在收完前 1 秒，所以開盤前、收盤後多出來的 K 棒一樣抓得到。

## 讀取器

播放不知道資料的格式，只問讀取器「這個合約這一天有哪些成交」：

```python
class TradeReader(Protocol):
    def trades(self, symbol, day, sections) -> list[Trade]: ...   # sections：那天各節的（開盤, 收盤）
```

| 讀取器 | 讀什麼 | 成交的時間 |
|---|---|---|
| `HistoryTicks(tick_dir)` | `<合約>/<合約>_tick_<交易日>.dsb` | tick 本身的時間；同一秒照檔案順序 |
| `HistoryBars(csv_dir, "m1")` | `<合約>_m1.csv`，交易日欄 | 這根收完前 1 秒（08:45 那根在 08:45:59） |
| `HistoryBars(csv_dir, "d")` | `<代號>_d.csv`，交易日 = 日期 | 當天最後一節收盤前 1 秒（股票 13:29:59） |

- **沒有檔、沒有那天的資料就是沒有成交**，交易狀態照發。
- **dsb 要 wtpy**：整個 engine 只有 `history_tick.py` 用它，用到才 import；只跑 K 棒不用裝。
- **週期一定要寫**：檔案缺了不會自己改用另一種，不然回測照樣跑完、結果卻完全不同。

### K 棒怎麼拆

- **時間**：收完前 1 秒。收完之前看不到；又要在收 K 的計時器（收完那一刻）之前到，計時器排在同一刻的資料前面。
- **路徑**：收比開高走 開→低→高→收，否則 開→高→低→收；相鄰同價合併（整分鐘一個價就只有一筆）。
- **量**：前面每筆 1，其餘放最後一筆。拆出的每一筆都對應至少一筆真的成交，量不夠分就是資料有錯，報錯。
- 合回來的開高低收量跟原本一樣。拆出來的量是分配的，不是真的成交，不能拿來做量 K。

日 K 一整天只有收盤前那幾筆：策略收 K 時決定的單，一般單到交易所就遇到收盤失效，要用預約單隔天開盤放出。

## 用法

```python
ticks   = HistoryTicks(ROOT / "storage" / "bin" / "ticks")
minutes = HistoryBars(ROOT / "storage" / "csv", period="m1")
days    = HistoryBars(ROOT / "storage" / "csv", period="d")

feeds = [Feed("TAIFEX.TX", reader=ticks)]                 # 台指連續，真 tick
feeds = [Feed("TAIFEX.TX", reader=minutes)]               # 台指連續，1 分 K
feeds = [Feed("TAIFEX.TX.202608", reader=ticks)]          # 單一合約到到期
feeds = [Feed("TAIFEX.TX", reader=ticks),                 # 混在一起
         Feed("TWSE.STK.2330", reader=days)]
```

## 還沒做

- 換月那天只播新合約：日內策略每天空手沒影響；留倉跨換月的策略那天要新舊兩個都播。
- 給單一合約時不檢查掛牌：給一個那時還沒掛牌的合約，也會有開收盤。
- 即時資料源（`live.py`，沙盤用）。
