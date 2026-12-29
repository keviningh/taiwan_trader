# 資料源

程式在 `engine/source/historical/`，總覽見 [README.md](README.md)。

| 檔案 | 做什麼 |
|---|---|
| `historical_source.py` | `HistoricalSource`：播放。加上開收盤、排好順序，照時間一筆一筆放出去；不知道檔案格式 |
| `trade_reader.py` | `TradeReader`（基底）、`HistoryTicks`、`HistoryBars`：讀檔，給某一天的成交；不知道時鐘 |

## 以 tick 為本

實盤收到的是 tick，所以資料源放出的只有**交易狀態**（`Status`）與**成交**（`Trade`）。只有 K 棒的時段，K 棒在資料源
拆成近似的 tick；後面的 Gateway 和策略端看不出差別，撮合一律逐筆。

代價：K 棒的時段，一根 K 裡兩張單都觸發時，先後看拆的路徑，不是悲觀規則。真的 tick 不受影響。

## 播放：`HistoricalSource`

```python
HistoricalSource(clock, instrument, reader, first_day, last_day)
source.start(on_data)
```

- **一次播一個合約**，要給具體的合約，播到它的最後交易日就停。要跑好幾個商品，就分開跑好幾次。
- **不認得連續合約和換月**：TX 由外面照換月排程，一個月份跑一次，一個月份接一個月份就是連續的行情。
- **一天一天產生**：用 generator，播完一天才讀下一天，記憶體裡最多一天份。
- **一次放一筆進 clock**，處理完才放下一筆（見 [clock.md](clock.md)）。

### 交易狀態

每一節幾點開收盤問 `Instrument`（`common/sessions.py`），**每個合約各自的**，不看有沒有資料（沒資料就是有開收盤、沒成交）。

| 狀態 | 時間 |
|---|---|
| 換交易日、開盤 | 每一節開盤那一刻；換交易日在當天第一節開盤，排在開盤前 |
| 收盤 | 每一節收盤那一刻 |

- 台指期交易日 D 的夜盤是前一個交易日 15:00 開、隔天 05:00 收；最後交易日的日盤 13:30 收。股票都在當天。

### 同一時刻的先後

換交易日 → 開盤 → 五檔（還沒有資料）→ 成交 → 收盤。tick 會用到：開盤集合競價的成交在開盤之後，收盤那一筆在收盤之前。

### 檢查

每筆成交都要落在它的交易日、那個合約的某一節裡（開盤 ≤ 時間 ≤ 收盤，收盤那一刻算這一節），對不上就報錯：日曆或資料有錯。
K 棒拆出的 tick 在收完前 1 秒，所以開盤前、收盤後多出來的 K 棒一樣抓得到。

## 讀取器

播放不知道資料的格式，只問讀取器「這個合約這一天有哪些成交」：

```python
class TradeReader(ABC):
    @abstractmethod
    def trades(self, symbol, day, sections) -> list[Trade]: ...   # sections：那天的每一節（DatedSection）
```

| 讀取器 | 讀什麼 | 成交的時間 |
|---|---|---|
| `HistoryTicks(tick_dir)` | `<合約>/<合約>_tick_<交易日>.dsb` | tick 本身的時間；同一秒照檔案順序 |
| `HistoryBars(csv_dir, "m1")` | `<合約>_m1.csv`，交易日欄 | 這根收完前 1 秒（08:46 那根在 08:45:59） |
| `HistoryBars(csv_dir, "d")` | `<代號>_d.csv`，交易日欄 | 當天最後一節收盤前 1 秒（股票 13:29:59） |

- **檔案不存在、讀不出來就報錯**，播到那一天才會發現。不擋的話照樣跑完，績效卻少了那幾天。只看檔案，不分期貨、股票。代價是
  遠月合約整天沒有成交時，`market_updater` 不會存檔，這裡也會報錯。
- **檔案在，裡面沒有那天的資料，就是沒有成交**，交易狀態照發：K 棒一個檔放很多天，股票停牌就是這樣。
- **dsb 要 wtpy**：整個 engine 只有 `HistoryTicks` 用它，用到才 import；只跑 K 棒不用裝。
- **週期一定要寫**：檔案缺了不會自己改用另一種，不然回測照樣跑完、結果卻完全不同。

### K 棒怎麼拆

- **時間**：收完前 1 秒。收完之前看不到；又要在收 K 的計時器（收完那一刻）之前到，計時器排在同一刻的資料前面。
- **路徑**：收比開高走 開→低→高→收，否則 開→高→低→收；相鄰同價合併（整分鐘一個價就只有一筆）。
- **量**：平均分，除不盡的零頭從第一筆起各多 1（10 口拆 4 筆是 3、3、2、2），每筆都是整數。量少於拆出的筆數就是資料有錯，報錯。
- 合回來的開高低收量跟原本一樣。拆出來的量是分配的，不是真的成交，不能拿來做量 K。

日 K 一整天只有收盤前那幾筆：策略收 K 時決定的單，一般單到 Gateway 就遇到收盤失效，要用預約單隔天開盤放出。

## 用法

```python
ticks   = HistoryTicks(ROOT / "storage" / "bin" / "ticks")
minutes = HistoryBars(ROOT / "storage" / "csv", period="m1")
days    = HistoryBars(ROOT / "storage" / "csv", period="d")

tx   = Instrument.load("TAIFEX.TX.202608", catalog, calendar)
tsmc = Instrument.load("TWSE.STK.2330", catalog, calendar)

HistoricalSource(clock, tx, ticks, first_day, last_day)     # 真 tick
HistoricalSource(clock, tx, minutes, first_day, last_day)   # 1 分 K
HistoricalSource(clock, tsmc, days, first_day, last_day)    # 日 K
```

## 還沒做

- 不檢查掛牌：給一個那時還沒掛牌的合約，也會有開收盤。
- 即時資料源（`source/live/`，沙盤、實盤用）。
