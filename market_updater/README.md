# market_updater

更新資料的地方：從外部來源抓參考資料與行情資料，寫進根目錄的 `storage/`（`reference/`、`csv/`、`bin/ticks/`），
回測與 WT 都讀那裡。照**資料的種類**分層，不照市場分：參考資料不依賴行情，行情從參考資料決定要抓什麼。

## 分層

```
sources/     外部來源：連線、節流、解析成通用的格式。依來源分（證交所、櫃買中心、期交所）
reference/   參考資料 -> storage/reference/  日曆、標的名冊、換月排程；商品設定讀 `common/products.py`、期貨的到期規則讀 `common/contracts.py`
market/      行情資料 -> storage/csv/、bin/ticks/  照市場抓：StockMarket（股票日線，之後的法人、融資融券）、FuturesMarket（tick，之後的未平倉）；
                                      從抓到的資料建：ContractBars（各合約的 1 分 K）、StitchedBars（照換月接起來）、ContinuousBars（復權後的 HOT）
storage/     行情資料的讀寫：records.py（Bar / Tick）、store.py（Storage：位置、檔名、格式）、
             wt_dsb.py（WT 的 dsb，整個 market_updater 只有這裡 import wtpy）
```

- **一份檔案一個寫入者**：`storage/` 的每一份檔案，只由一支程式寫（`products.json`、`fee_plans.json` 是人手寫）。
- **名冊與追蹤清單分開**：名冊收錄所有上市的標的；追蹤清單只決定要下載哪些行情，寫在進入點。
- **名冊只增不刪**：下市的股票留著，`last_listed` 停在最後一次出現在清單上的那天；同一個交易所最大的
  `last_listed` 就是上次抓清單的日期，等於它的就是還在。期貨由合約規則產生，只有身分。日期一律 `YYYYMMDD`。
- **執行順序照依賴**：參考資料（日曆 -> 換月排程、名冊，都不依賴行情）-> 行情下載（股票日線的檔名要用名冊的商品）
  -> 行情建構（每個合約的 1 分 K -> 連續合約，要用換月排程）。

## 手寫的設定：`storage/reference/products.json`、`fee_plans.json`

在 `storage/reference/`，進 git（`storage/reference/` 除了 `calendar_confirmed.json` 都進 git，見 `.gitignore`）。
費用分兩份：稅是商品的屬性（法律規定，每個人一樣），放 `products.json`；手續費看帳戶用哪個收費方案（同一家券商可能有好幾種），放 `fee_plans.json`。

- `tick_sizes`（跳動級距）、`sessions`（交易時段）、`tax_rates`（交易稅率）、`expiry_rules`（期貨怎麼到期）、`max_order_qty`（一張單的數量上限）是有名字的表，`exchanges -> products` 的商品用名字引用；
  每個商品的 `tick_sizes` 都是表名，固定跳動（期貨的 `TW_FUTURES`）也是一張只有一級的表
- 跳動級距：一串 `{price_from, tick}`，價格由低到高；`price_from` 含這個價格本身（10 元整用 0.05，同證交所的「10 元至未滿 50 元」）
- 交易稅：`buy` / `sell` / `sell_daytrade` 都是成交金額（價格 × 乘數 × 口數）的比率，不課填 0；
  `sell_daytrade` 只寫在有當沖減稅的表，沒寫就等於 `sell`。`TW_FUTURES` 現在只有股價類期貨（十萬分之二）；
  期交稅照契約類別分，加利率、黃金期貨或選擇權時拆成不同的表。現在的稅率沒有生效日期，回測期間拉長要加
- 交易時段：`sections` 照交易日裡的順序排，每節有 `name`（`day`、`night`）；跨過午夜的那一節屬於前一天開盤
  （期交所夜盤屬於下一個交易日，連假也對）。讀檔時檢查：節與節之間要有空檔、整天最多跨午夜一次、最後一節不能跨午夜。
  每節 `open` / `close` 是連續交易，收盤那一刻算在該節；集合競價跟著所屬的那一節。一整天的一節（`open == close`）
  是 7×24：收盤只是交易日的分界，不算收盤
- 到期規則：每個月第 `nth_in_month` 個 `weekday`（星期寫名稱），遇休市順延到下一個交易日；`last_trading_day_sections` 是
  最後交易日那天換掉時間的節（台指期的 `day` 13:30 收，別的月份照常）。計算在 `common/contracts.py`；
  換月日（HOT 怎麼接）不在這裡，在 `reference/rollover.py`
- 原始保證金：期貨必填 `initial_margin`（元／口），照期交所的保證金一覽表。沒有生效日期，期交所會調整，回測期間拉長要加
- 一張單的數量上限 `max_order_qty`：每一節分 `market`（市價）、`limit`（限價），期貨是口、股票是股（499 張 = 499,000 股）；商品沒寫就是不限。
  期貨照期交所的[交易問答](https://www.taifex.com.tw/cht/9/tradersQATrading)；上櫃股票照櫃買中心的說明，上市股票與 ETF 用同樣的數字，還沒對照證交所的條文
- 集合競價的時間還沒對照官方公告
- WT 的格式由 `wt_config.py` 產生：WT 一個時段只有一個 auction，用第一段的開盤集合競價
- `fee_plans.json`：{收費方案: {交易所.商品: {commission, commission_by_volume}}}。`commission_by_volume` 是 true 時
  `commission` 是元/口（期貨），false 時是成交金額的比率（股票）。`TW_RETAIL` 是沒打折的一般散戶費率；
  用哪個方案由呼叫端明確指定。market_updater 不讀這份

## 模組

- `sources/http.py`（共用連線）+ `sources/twse.py`、`tpex.py`、`taifex.py`（一個網站一個，節流各算各的）
- `sources/taiwan_server.py`（`TaiwanServer`，建構時傳入三個網站的 client）
- `reference/calendar.py`（`Calendars`：`load` / `update` / `get` 用名字取出 `TradingCalendar`，格式與 `TradingCalendar` 在 `common/calendar.py`）；`closures` 由程式比對實際交易日找出來，從 2021 年開始
  - 核對到哪天（`confirmed_through`）另外放 `calendar_confirmed.json`，不進 git：它是這台電腦的資料狀態，每次更新都會變，放在日曆裡會讓
    每次更新都有改動。沒有這個檔就從 `start` 重新核對。代價：`calendar.json` 退回舊版時它不會跟著退，中間的臨時停市不會補回來，
    要刪掉它重跑
- `reference/instruments.py`（`Instruments`：`load` / `update_stocks` / `update_futures` / `get`），寫 `storage/reference/instruments.json`：股票只收 STK、ETF（不含外幣），跨月或追蹤清單有新股票才抓；期貨由合約規則產生，跟 tick 同一批合約
- `reference/rollover.py`（`Rollovers`：`load` / `update` / `get` 取出 `RolloverSchedule`，格式與係數規則在 `common/rollover.py`），寫 `storage/reference/rollovers.json`：換月日由到期規則往前推 `_ROLL_DAYS_BEFORE_EXPIRY` 個交易日（HOT 怎麼接只在這裡決定），價格用換月前一天的結算價（到期合約用最後結算價），不再看 tick
- `market/stocks.py`（`StockMarket.update_daily_bars`；商品查名冊，不在名冊的跳過；每次重抓最後一個月、照日期合併；只抓到日曆核對過的那天；從 2021 年開始）
- `market/futures.py`（`FuturesMarket.update_ticks`）：最近 30 個交易日 × 規則決定的月份（近月往後數 `TICK_MONTHS` 個），減掉已經有的 (合約, 日期)，缺的才抓；透過 `Storage.write_ticks` 寫，WT 要的當天累計開高低量在 `WtDsb` 算
- CSV 的時間是收完的時刻：09:01:00 ~ 09:01:59 的成交在標 09:02 那根，日線標當天最後一節的收盤。所有檔同樣 10 欄，最後一欄是交易日（夜盤屬於下一個交易日，股票就是 `date`）。⚠️ 更新只補新的日子，標起點或沒有交易日欄的舊檔不會被改寫，要先刪掉 `storage/csv/`、`storage/his/` 重建
- `market/bars.py`（純轉換，任何商品：`ticks_to_bars`、`aggregate`、`back_adjust`）、`market/contract_bars.py`（`ContractBars`：每個合約的 tick 建那個合約的 1 分 K，例如 `TAIFEX.TX.202608_m1.csv`；只建到日曆核對過的那天，建過的不重算）、`market/stitched_bars.py`（`StitchedBars`：每天用哪個合約問換月排程 `RolloverSchedule.contract_on`，跟回測同一份答案，把各合約的 1 分 K 接成不復權的連續序列，只在記憶體裡交給 `ContinuousBars`；`Rollovers` 要先更新；缺一天就報錯）、`market/continuous.py`（`ContinuousBars`：`RolloverSchedule` 的係數算到 1 分 K 的最後一天，`back_adjust(bars, schedule.factor)` 乘上去，上游有變才重建）
- `storage/`（`records.py`：`Bar` / `Tick`；`store.py`：`Storage`，tick 與 bar 的位置、檔名、格式；`wt_dsb.py`：`WtDsb`）；資料根目錄是 `DATA_ROOT`
- `update_taiwan.py`（追蹤清單在這裡；log 直接 `basicConfig`）
