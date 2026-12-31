# 資料源

程式在 `engine/source/`，總覽見 [README.md](README.md)。

| 檔案 | 做什麼 |
|---|---|
| `history_loader.py` | `HistoryLoader`：開始之前的 K。看 `MarketData` 要什麼，挑檔案、合出來 |
| `market_cleaner.py` | `MarketCleaner`：整理行情，每種來源共用 |
| `replay/replay_source.py` | `ReplaySource`：播放。加上開收盤、排好順序，照時間一筆一筆放出去；不知道檔案格式 |
| `replay/trade_reader.py` | `TradeReader`（基底）、`TickReader`、`BarReader`：讀檔，給某一天的成交；不知道時鐘 |

## 以 tick 為本

實盤收到的是 tick，所以資料源放出的只有**交易狀態**（`Status`）與**成交**（`Trade`）。只有 K 棒的時段，K 棒在資料源
拆成近似的 tick，撮合一律逐筆。策略端看不出差別；模擬 Gateway 由組裝告訴它是哪一種，只影響條件單的成交價，見 [gateway.md](../../docs/engine/gateway.md)。

代價：K 棒的時段，一根 K 裡兩張單都觸發時，先後看拆的路徑，不是悲觀規則。真的 tick 不受影響。

## 播放：`ReplaySource`

```python
ReplaySource(clock, instrument, reader, first_day, last_day)
source.start(on_data)
```

- **一次播一個合約**，要給具體的合約，播到它的最後交易日就停。要跑好幾個商品，就分開跑好幾次。
- **不認得連續合約和換月**：TX 由 `trading/runners/months.py` 照換月排程，一個月份跑一次，一個月份接一個月份就是連續的行情。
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
    @abstractmethod
    def days(self, symbol) -> list[date]: ...                     # 有資料的交易日；沒有檔是空的
```

| 讀取器 | 讀什麼 | 成交的時間 |
|---|---|---|
| `TickReader(tick_dir)` | `<合約>/<合約>_tick_<交易日>.dsb` | tick 本身的時間；同一秒照檔案順序 |
| `BarReader(csv_dir, "m1")` | `<合約>_m1.csv`，交易日欄 | 這根收完前 1 秒（08:46 那根在 08:45:59） |
| `BarReader(csv_dir, "d")` | `<代號>_d.csv`，交易日欄 | 當天最後一節收盤前 1 秒（股票 13:29:59） |

- **檔案不存在、讀不出來就報錯**，播到那一天才會發現。不擋的話照樣跑完，績效卻少了那幾天。只看檔案，不分期貨、股票。代價是
  遠月合約整天沒有成交時，`market_updater` 不會存檔，這裡也會報錯。
- **檔案在，裡面沒有那天的資料，就是沒有成交**，交易狀態照發：K 棒一個檔放很多天，股票停牌就是這樣。
- **dsb 要 wtpy**：整個 engine 只有 `TickReader` 用它，用到才 import；只跑 K 棒不用裝。
- **週期一定要寫**：檔案缺了不會自己改用另一種，不然回測照樣跑完、結果卻完全不同。

### K 棒怎麼拆

`BarReader` 分兩步：`bars()` 讀出檔案裡的 K，是事實；`_split()` 猜一根 K 裡面怎麼走，是假設。要直接看檔案裡的 K（例如畫圖）用
`bars()`，沒有成交的分鐘它不會補。

Gateway 只收成交，不收 K：實盤沒有 K 可以撮，停損停利也是策略端看成交觸發的。同一根 K 裡先碰到哪一個，K 本身沒有答案，要準就用
tick。

- **時間**：收完前 1 秒。收完之前看不到；又要在收 K 的計時器（收完那一刻）之前到，計時器排在同一刻的資料前面。
- **路徑**：收比開高走 開→低→高→收，否則 開→高→低→收；相鄰同價合併（整分鐘一個價就只有一筆）。
- **不能有延遲**：拆出來的時間是假的，加了延遲，K 棒裡觸發的條件單會晚一根才成交，所以組裝時延遲不是 0 就報錯。市價、限價單有沒有延遲結果都一樣。
- **量**：平均分，除不盡的零頭從第一筆起各多 1（10 口拆 4 筆是 3、3、2、2），每筆都是整數。量少於拆出的筆數就是資料有錯，報錯。
- 合回來的開高低收量跟原本一樣。拆出來的量是分配的，不是真的成交，不能拿來做量 K。

日 K 一整天只有收盤前那幾筆：策略收 K 時已經收盤，要用預約單，隔天開盤才送出。成交記在收盤前 1 秒，日期和價格是對的，時間不是。

## 整理行情：`MarketCleaner`

```python
items, dropped = cleaner.clean(item)     # 整理好的幾則、成交被丟掉的理由
```

來源放出的每一則，`Engine` 先交給它，再給 Gateway 和策略端，兩邊看到的才會是同一份。

| 收到 | 怎麼處理 |
|---|---|
| 價或量不是正的成交 | 丟掉，`Engine` 發到 `log` |
| 時間不在最近開盤那一節的成交 | 同上。收盤後才到、時間在那一節裡的留著 |
| 開盤來了，上一節還沒收盤 | 先補上一節的收盤，再給這次的開盤 |
| 重複的開盤 | 不理 |

- **不擋的話**：模擬 Gateway 會拿壞的價格撮合；漏掉收盤時，上一節的單會留到下一節才成交。
- **只管哪種來源都可能有的問題**：某一種來源才有的（試撮、時間格式、開盤第一筆比時鐘早到）由那個來源自己處理。
- **由 `Engine` 呼叫，不放進各個來源**：不會漏掉哪一種；來源也不認得匯流排，沒辦法記 `log`。
- **回測幾乎用不到**：開收盤照日曆產生，時間不對的檔案直接報錯。主要是給沙盤、實盤用。
- 補上的收盤不記到 `log`。

## 開始之前的 K：`HistoryLoader`

均線、指標要先有前面的 K。開跑前由它補好，第一根收完就能問策略；策略看到的，跟從更早就開始跑一樣。

```python
HistoryLoader(storage).fetch(instrument, required, before)   # 名字 -> before 這個交易日之前最近的幾根
```

`required` 是 `MarketData.required()`：只有 K，指標要的根數已經算進去，所以它不知道有指標。用哪種檔由它判斷：

| 要的 K | 先找 | 沒有再找 |
|---|---|---|
| 日 K | 日 K 檔 | 1 分 K 檔 → tick 檔 |
| 分鐘 K | 1 分 K 檔 | tick 檔 |
| 量 K | tick 檔 | 不補 |

- **檔案要有開始日的前一個交易日才用**：沒更新到的檔接上去，中間會被平盤填滿，全是假的。
- **1 分 K 檔和 tick 檔合出來的時間 K 一樣**，所以可以自己挑；量 K 不一樣，只用 tick。播放用的讀取器照樣要自己指定，因為它決定成交在
  什麼價。
- **一律重新合，不直接拿檔案裡的 K**：檔案沒有平盤，跟盤中的不一致。合的是同一個 `BarSeries`，配自己的時鐘把前幾天播一遍。
- **先播 1 天，不夠就照差的比例加天數**，到夠了或資料用完為止。
- **不夠就有幾根給幾根**，開始後由 `MarketData` 累積。每種 K 用了哪個檔、拿到幾根都會印出來。
- `storage` 裡沒有 `csv/` 也沒有 `bin/ticks/` 就報錯，是位置寫錯了。

接券商時多寫一個 `TradeReader`，加進候選就好。

## 用法

```python
ticks   = TickReader(ROOT / "storage" / "bin" / "ticks")
minutes = BarReader(ROOT / "storage" / "csv", period="m1")
days    = BarReader(ROOT / "storage" / "csv", period="d")

tx   = Instrument.load("TAIFEX.TX.202608", catalog, calendar)
tsmc = Instrument.load("TWSE.STK.2330", catalog, calendar)

ReplaySource(clock, tx, ticks, first_day, last_day)     # 真 tick
ReplaySource(clock, tx, minutes, first_day, last_day)   # 1 分 K
ReplaySource(clock, tsmc, days, first_day, last_day)    # 日 K
```

## 還沒做

- 不檢查掛牌：給一個那時還沒掛牌的合約，也會有開收盤。
- 即時資料源（`source/live/`，沙盤、實盤用）。
- 盤中才啟動：`HistoryLoader` 只補到開始日之前，當天已經過去的那一段沒有補。
