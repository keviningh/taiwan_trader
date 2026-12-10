# 改動紀錄

每天做了什麼，一天幾行。為什麼這樣設計看 [Design/](backtest/Design/README.md) 的決策編號，
接下來要做什麼看 [TODO.md](TODO.md)。新的在上面。

## 2026-11-06

- RAW（[2.8]）：照換月排程逐日換約、價格不復權的連續合約，只從 tick 讀（tick 封存本來就找當天的合約，只是不乘係數）。
  `Instrument` 拆成 `is_continuous`（照排程換約）與 `is_adjusted`（乘係數，只有 HOT）。不復權的部位不能跨換月，引擎要求
  每節收盤前平倉。07-14 的 R-Breaker：RAW 跟直接指定 7 月合約完全一樣（44482 → 44850），HOT 因為乘法復權多賠約 1.7%；
  07～09 月連跑，每天空手、依序用 7～10 月合約
- `MaCrossIntraday`：m1 日內均線交叉，多空都做、交叉就反手，收盤前平倉交給風控
- 交易區間用交易日（[2.8]）：`set_trading_range(first, last)` 從第一天的開盤（夜盤開在前一個交易日，`Instrument.day_start`）
  到最後一天收盤，不再給時間。資料從第一天往前推暖身需要的天數開始讀，天數照策略的訂閱算（日線一根一天、分鐘線照一天的
  交易分鐘數換算，再多留一天）；跑一天 R-Breaker（RAW tick）從 76 秒變 3 秒。資料不夠早就晚點開始交易，不報錯。
  寫到週末、假日就往內找（起點往後、終點往前），整段沒有交易日才報錯
- 對帳改從完整的交易日開始：期貨兩邊都從交易日 07-06（07-03 15:00 的夜盤）開始，07-03 變成共同的暖身，13,678 → 13,602 筆，
  仍然逐筆、逐日一致；股票從 2021-03-02（第一個交易日）開始，結果不變
- 測試：RAW 8 個、拿掉「RAW 不能建立」那一條；交易日區間、往內找、暖身推算、`day_start`、`stream(since)` 16 個；615 → 638

## 2026-11-03

- 保證金的自我紀律（[1.2] 的一半）：`MarginRule` —— 風險指標（權益 ÷ 佔用的原始保證金）低於門檻只准減倉、再低就平倉
  （tag `margin`），送出前預扣在外的單。每一筆用上一根最不利的價（多單看低、空單看高），經過就算；原始保證金寫進
  `products.json`（TX 70.1 萬／口）。預設關，兩支對帳不變。資金 76 萬跑 `DualThrustDay`：沒開時權益最低跌到 42.4 萬，
  開了在 69.85 萬平倉（門檻 70.1 萬，bar base 晚一根約 12 點）。券商端的拒單、代沖銷、追繳還沒模擬
- 引擎把上一筆處理完的價格（`PriceRange`：低、高、最新價）經 OMS 交給風控，還沒處理的那一筆看不到；第一筆不呼叫
  `on_clock`，往下一定有價格
- R-Breaker（[P.6] 結案）：自己寫、不跟 WT 對帳 —— WT 版的突破價落在兩個觀察價之間、反手不看觀察價。經典版 `RBreaker`、
  參數版 `RBreakerScaled`（只換價位算法）。策略不寫測試：基準策略由對帳檢查，實驗策略會一直改
- 停機（`Limit.HALT`）：風控說停，OMS 撤掉在外的單、不送新單，引擎不叫策略，資料與權益照走到最後；`results().halts`
  記期間，條件不成立就自動解除。保證金在空手、權益不夠開一口時停機：76 萬那組平倉後 `blocked` 從 35,132 筆變 3 筆
- 單日虧損（`DailyLossLimit`）：一個交易日賠超過上限，有部位就平倉、空手就停機到換交易日；超過一次就記到換日，
  不然平倉成交在低點之後、虧損回到線內，策略又進場、一天被平好幾次。`DualThrustDay` 200 萬、上限 5 萬：三個月 39 天
  被平倉並停到隔天
- 測試：保證金 20 個、停機 3 個、單日虧損 6 個；兩支策略測試拿掉，604 → 615

## 2026-10-31

- 收盤前平倉補完（[2.5] 完成）：風控只判斷、OMS 動手 —— `RiskManager.restriction` 回答這一刻的限制（只准減倉、平倉），
  `OrderManager` 照限制改寫意圖；`FlatBeforeClose` 可以選套用哪幾節
- 結算日：到期合約的最後交易日日盤 13:30 收（`products.json` 的 `expiries`），盤別失效、收盤前平倉（13:25）、m60 與日線都照
  那一天收。收盤一律問 `Instrument.section_at` / `day_end`，彙總器不再收每天固定的收盤時刻。DualThrust 開收盤前平倉時，
  跨過收盤的交易從 2 筆（都在結算日）變成 0
- 參考資料用參數描述規則，不用規則名：每一節有名字、`opens_on` 拿掉（從節的順序推）、到期規則改成 `expiries` 表
  （星期名稱 + 第幾個 + 最後交易日換掉的節）、`calendar.json` 的星期寫名稱。合約到期規則搬進 `common/contracts.py`；
  換月幾天前換只留在 market_updater 的 `Rollovers`，1 分 K 改讀換月排程。交易日、換月、WT 設定檔全部不變
- 交易時段的節在讀檔時照交易日的順序檢查（要有空檔、最多跨午夜一次）；`day_start` 改成 `day_boundary`，永遠是一個時刻
  （股票 00:00）。7×24 的一整天一節在時段這一層支援了，還沒有商品
- 先撤、後送：還有沒被宣告的單在外時，OMS 先扣著新單，那些單都結束、期間沒有成交才送。延遲 90 秒的反手不再重複成交
  （最大部位 2 → 1）；`DualThrustDay` 與 OCA 版、兩支對帳都不變
- 測試補完：收盤前平倉、先撤後送、到期規則、節的順序、結算日、一整天的一節，533 → 604 個

## 2026-10-30

- 對帳拆成期貨、股票兩支（`verify_futures.py` / `verify_stock.py`，WT 那側 `bt_futures.py` / `bt_stock.py`）。股票是 2330 日線
  `MaCross`，2021-03 ~ 2025 跟 WT 四階段全部一致（36 筆、1181 個交易日）；WT 日線標在收盤 13:30、這裡標在開盤，比對前換算。
  WT 版的 `MaCross` 原本只成交一筆：股票只能做多，WT 忽略 `stra_enter_short`，出場改用 `stra_exit_long`
- 費用照 WT 的費率裝了什麼來對照：股票的手續費與稅都按比例，WT 兩個都收，兩邊費用完全相等；期貨手續費每口固定、WT 只收稅。
  量級檢查的容許差由呼叫端給，期貨從復權係數算（WT 用 HOT 價課稅，基準區間差 1.3%），原本固定的 1e-2 每次都誤報
- 收盤前平倉（`FlatBeforeClose`）：收盤前只准減倉（反手只平倉、減倉口數加總不超過部位）、再平倉；平倉先撤乾淨再送。
  引擎每一筆資料呼叫 `OrderManager.on_clock`，main 比 base 長的策略也照樣在決策之間平倉

## 2026-10-28

- 股票的分級跳動（[P.7]）：`common/products.TickTable` 照價格所在那一級對齊、往上下數跳，股票、ETF、期貨走同一條路
  （期貨是只有一級的表），連續合約先除回 RAW 再對齊。滑價照網格數跳，可以跨級距。2330、3374 的 OHLC 全部在網格上
- `ProductCatalog` 讀 `products.json` 時一次解析成型別化的表（跳動、時段、稅），引用不存在的表在讀檔時就報錯。
  `ProductSpec` 拿掉，`Instrument` 建構時把 `spec`、`tax`、`ticks`、`session`、`calendar`、`rollovers` 組好，之後都是一般欄位
- `RolloverSchedule` 建構時帶 `through`，係數只算一次
- `run.py` 拆成 `run_futures.py` 與 `run_stock.py`。新增日線策略 `MaCross`（只做多）檢查日線 base：隔天開盤成交、手續費與稅、
  跨級距的滑價都對；但盤別失效開著時，13:30 收完才送的單全部因盤外被拒
- 券商端預約單 `ReservedOrder`（[P.7] 日頻 base）：盤外收、券商扣著，下一節開盤才送出裡面那張，之後就是那一節的一般單。
  `MaCross` 改送預約單、`run_stock.py` 打開盤別失效，2330 的交易明細跟關掉時逐 byte 相同

## 2026-10-27

- 回測與 WT 改讀 market_updater 的資料，[P.8] 完成：`marketdata/`、`utils/`、根目錄的 `common/` 刪掉，資料都在根目錄的 `storage/`
  （`reference/` 進 git，tick 備份 repo 改成一個合約一個資料夾、補上下個月的 tick）
- HOT 的換月係數改用 `rollovers.json`（換月前一天的結算價，舊的是收盤價）：`verify.py` 筆數 13692 → 13678，新資料上跟 WT
  四個階段仍然全部歸零。防分岔的測試改成逐根驗 RAW × 係數 = HOT
- 手續費從 `ContractSpec` 移到 `Account` 的 `Commission`（`brokers.json` 照券商讀，呼叫端明確指定）；`ContractSpec` 只剩商品規格，
  欄位改名 `multiplier` / `tick`，股票的分級跳動是 `None`
- WT 的品種、合約、交易時段、假日、費用全部由 `wt_config.py` 產生，放在 `backtest_wt/common/`，不再有手寫的 WT 設定
- 移入後第一次跑：10/23 颱風停市由日曆比對實際交易日自動找出來，不用手動加
- `backtest_mini/` 改名 `backtest/`；`ContractSpec` 改名 `ProductSpec`（乘數、跳動、稅來自商品層級，TX 每個月份共用一份）
- 新增 `common/`：商品設定、日曆、換月排程的讀取與規則只剩一份，market_updater、backtest、`wt_config` 都經過它。
  只讀不寫，寫檔留在 market_updater（一份檔案一個寫入者）
- 交易日改成直接比時間：交易時段的 `day_start`（夜盤開盤 15:00）之後算隔天，不再用 offset，也就沒有落在 24:00 的分界。
  WT 只吃 offset，換算只留在 `wt_config`，而且分界要比開盤早一小時：剛好從開盤那刻算時，WT 把 24:00 整算進前一天，逐日權益整條錯開
- 換月係數只算到資料有的那天（`RolloverSchedule.factors(through)`）：回測原本沒有這條，換月日的 bar 還沒建時會跟 HOT csv
  無聲分岔。HOT csv 算到 1 分 K 的最後一天，回測算到日曆核對過的那天，兩者一樣

## 2026-10-26

- `datahub/` 改名 `market_updater/`；staging 照根目錄 `storage/` 的結構，參考資料放 `reference/`
- `fees.json` 拆成兩份：稅是商品的屬性，變成 `products.json` 的 `taxes` 表（商品用名字引用，跟 `ticks`、`sessions` 一樣）；
  手續費跟券商有關，放 `brokers.json`（現在只有 `TW_RETAIL`）

## 2026-10-25

- datahub（還在 `datahub/staging/`）：tick 改成「最近 30 個交易日 × 規則決定的月份 − 已經有的」，缺的才抓；中間漏掉的日子、
  少掉的月份下次跑會自動補，週末與休市日不再打期交所
- 名冊改成 `Instruments`：期貨由合約規則產生、只有身分（`name`、`product`）；股票 `last_listed`，跨月或追蹤清單有新股票才抓清單
- 抓資料照市場分：`StockMarket`、`FuturesMarket`；之後的三大法人、未平倉是它們的新方法
- 股票日線從 2021 年重抓、只抓到日曆核對過的那天，日子跟日曆的交易日完全一致

## 2026-10-23

- datahub（還在 `datahub/staging/`）：連續合約改讀 `rollovers.json`，只算新合約已經有資料的換月，最後一段一定是真實價格；
  第一次真的換月（10/22，TX202611）新的一段等於 RAW、前一段剛好乘上換月係數。N 分 K 改照時鐘切（照根數切時缺一根就錯位）
- 一個 class 負責一份資料（`load` / `update` / `get`）：`Calendars`、`Rollovers`、`MinuteBars`、`ContinuousBars`；
  更新完的結果直接交給下游，上游有變才重建
- 行情資料的讀寫集中在 `datahub/storage/`：`Storage`（位置、檔名、格式，進出都是 `Bar` / `Tick`）、`WtDsb`（只有它 import wtpy）；
  `ticks_to_bars`、`aggregate`、`back_adjust` 跟商品無關
- 期貨 tick 備份在另一個 repo `taiwan_trader_ticks`（期交所只留約 30 個交易日，這是唯一的一份）；datahub 的 tick 照 code 分資料夾
- tick 存近月與下個月，回補了期交所還保留的 29 天：下個月平常只有幾百口，到期前 2～3 天才有意義的量
- 1 分 K 只建到日曆核對過的那天，還沒確認的臨時停市（10/23 颱風）不會被當成缺 tick

## 2026-10-22

- datahub 重新設計（還在 `datahub/staging/`，回測仍讀 `marketdata/`）：照「規則 → 抓的 → 建的」分，參考資料不再從 tick 反推
- 日曆改成自己的格式：`weekdays` + 事先公布的 `holidays` + 臨時的 `closures`；`closures` 比對證交所實際交易日找出來，不用手寫。
  比舊的 `calendar.json` 多抓到 10 天休市：2023–2024 年 6 天颱風，以及 2021–2022 年春節前 4 天只辦結算交割（休市表名稱寫「最後交易日」）
- `products.json`：交易所 -> 商品，跳動級距與交易時段是有名字的表；時段寫出夜盤屬於下一個交易日，集合競價跟著所屬的那一段
- 期貨合約規則：到期日（第三個星期三，遇休市順延）、近月、連續合約的換月日；2021-01 起 70 個月跟期交所公布的最後結算日全部一致
- 換月排程 `rollovers.json` 從規則產生，係數改用換月前一天的結算價（到期合約用最後結算價），取代收盤價
- datahub 全部改用 `date`；client 收 `date`、自己轉成網站的格式

## 2026-10-21

- `marketdata/` 搬到 `datahub/`：照資料種類分成 `sources/`（一個網站一個 client）、`reference/`、`market/`，輸出到 `staging/`；每一段跟舊的逐 byte 比對
- 標的名冊 `instruments.json`：扁平、只增不刪（`last_seen`），只收 STK、ETF、期貨；舊名冊把 53 檔 REIT、ETN、特別股、DR 當成股票
- 股票日線每次重抓最後一個月、照日期合併：證交所會在事後修正成交量，只往後接會留著舊的數字

## 2026-10-20

- 停損與觸價合成 `TouchOrder(trigger, cross, order)`：觸發方向（`Cross.UP` / `DOWN`）由策略明寫，不再從買賣推；槽位加上方向，同一邊的停損與停利是兩張。行為不變（#27）
- `Order.may_send`：風控照每一個可能結果分方向算最壞部位，券商審每一張可能送出的單；只有一種結果的單算法不變（#27、#29）
- OCA：`OCAOrder(legs)` 由券商扣著，一腳觸發就送出、其他腳作廢；券商不用改（#27、#38）
- `dual_thrust_day_oca.py`：空手時上下軌各掛一腳觸價；`DualThrustDay` 的持倉停損改成出場後回到空手（口數 = 部位）
- `DESIGN.md` 拆成 `Design/`：一份總覽加五個子系統，只寫現在的設計

## 2026-10-18

- 引擎的定位記成決策：CTA 型（宣告式策略）跑在兩種資料精度上，bar 研究、tick 驗證；HFT 型之後從策略介面那一層加，執行層共用（#37）
- 每一種單都回答「這一根要送什麼到交易所」：`Order.release` 回傳子單與到達價（券商觸發時看到的市場價格）（#27）
- 停損改由券商扣著，觸發才把子單交給交易所（`submit_released`）；交易所只收市價與限價。分四步搬，搬家前後 DualThrustDay 與兩邊掛停損的測試策略 16 組逐筆相同（#38）
- 收盤那一刻才觸發的停損失效（子單送到時已收盤），跟實盤一樣；觸發後只能撤、改單由券商拒（#38）
- tick 模式的停損下一筆才成交；到達價只在子單送到的那一根有效，順便修掉 bar 模式券商到交易所有延遲時沿用舊觸發價（#38）
- 停損限價：到達價能成交就成交在到達價、不套滑價；開盤就觸發等於一般限價，盤中才觸發只信到達價與收盤（#38）
- 券商的 `receive` 拆成新單／撤改／轉送，跟交易所同一個形狀

## 2026-10-17

- 策略的進入點 `on_bar` 改名 `decide`：策略是回傳想要的單的純函式，不是事件處理器（#23）
- `reconcile` 的送出順序照用途：先撤、再改、最後下新單，取代依單號排序（#27）
- 單拆成 `MarketOrder` / `LimitOrder` / `StopOrder`（統稱 `Order`），拿掉 `OrderType`；槽位由單自己提供（#27）
- 對齊網格移到客戶端：`Order.aligned` + `Instrument.snap`，OMS 比對前對齊；成交不變（[1.8]）
- 單記所屬的 `Section`，取代失效時間：`accepts`（收不收請求）與 `is_live`（還能不能成交）各管收盤那一刻的一條規則（#29）
- 簿抽成 `SimBook`（上簿、撤改、失效、移出），交易所委派給它；重複單號只在簿裡擋，送達的那一節只算一次（#29、#31）
- 交易所跟券商同形狀（`submit` / `step`），自己決定收請求、失效、撮合的順序；券商到交易所的延遲放進 `SimExchange`（#28、#31）

## 2026-10-16

- 日線標籤改成開盤那一分鐘：股票 09:00、台指期前一個營業日 15:00；既有股票 CSV 原地改寫，WT 實測不受影響（#20）
- `Bar` 加 `end_dt`，由產生 bar 的地方填（視窗終點、截在收盤）；引擎拿掉 `_closed_at`（#36）
- 彙總器多一個時間輸入（`advance` / `deadline`），引擎在下一筆資料之前收到期的 bar；m1 對 tick 交易全部對上（#36）
- 補 `end_dt` 與時鐘的測試 15 條，變異測試 17 / 17 全抓
- `MarketData.push` / `advance` 回傳 main 收掉的那根，取代 `main_advanced`；交易區間沒設時用 `datetime.min` / `max`（#36）

## 2026-10-15

- 同一根觸發多張單時，有 tick 就照真實走勢排先後，沒有就退回悲觀規則（#26）
- tick 與 bar 的讀取拆成 `TickArchive` / `BarArchive`，tick 檔依當天實際合約查找；`contract`、`period` 改成必填（#33）
- 引擎改走 `MarketHistory.stream()`，同一個迴圈能跑 bar 也能跑 tick；權益改成每分鐘取樣（#34）
- 彙總器把收盤那一刻併進前一分鐘，tick 合成的 m1 跟 CSV 一致（#20）
- 交易區間兩端都包含、看 bar 標籤；WT 起點改成 0844 對齊（#15）
- 發現：tick base 的決策時間會跟著觸發的那一筆走（待 `Bar.end_dt`）；07-10 颱風停市不在假日曆
- 假日曆改成自己維護的 `common/calendar.json`（假日＋臨時停市），WT 的格式由 `wt_config.py`（原 `wt_fees.py`）產生；補上 07-10（#35）
- WT `funds.csv` 會把假日前一晚的夜盤切成兩段，`compare.py` 改成跳過休市日、每天取最後一列；基準區間延到 09-30（#35）

## 2026-10-14

- 客戶端與交易所改成只靠請求／回報同步：新增 `messages.py`，交易所有自己的簿，OMS 只照回報更新（#31）
- 券商、交易所搬到 `core/sim/`，改名 `SimBroker` / `SimExchange`；`WorkingOrder` 改名 `ClientOrder`，狀態判斷改成屬性
- 盤外送達改成交易所拒單（原本是預約單）；新增重複單號拒單
- `MarketData` 改成 `add` / `seal`，main 必須明確標；引擎的 `broker` / `risk` 改成必填（#32）
- 新增 `test_sim.py` 等 8 條測試
- 同一根觸發多張單時採悲觀排序：成交價到收盤虧最多的先（[2.1] 步驟 3，規則版）

## 2026-10-13

- 決策時間改記 bar 收完的時刻；新增請求延遲 `latency`（#28）
- [L.3] 下單前檢查：部位上限、單筆口數上限、盤別失效（#29）
- 引擎拆成 `OrderManager` / `RiskManager` / 券商 / 交易所；新增 `model/`，core 分 `market/`、`execution/`（#30）

## 2026-10-02

- [2.1] 委託簿：宣告式 diff、order id、狀態機、客戶端／券商端分開、改單在同一張單上（#27）
- `Trade` 追溯得到開、平倉是哪張單

## 2026-10-01

- `VolumeAggregator` 接進 `MarketData`
- 新增 `dual_thrust_day`（日線算軌、m1 觸發）；刪除 `dual_thrust_stop`
- 決定一根 bar 內的撮合順序採悲觀假設（#26）；委託簿設計定案

## 2026-09-30

- 新增 `MarketData`（多週期、有界），策略介面改成 `on_bar(market, account)`（#23–#25）
- `Order` 加 `tag`；彙總器視窗加上根數上限（#24）

## 2026-09-23

- 新增 `TimeAggregator`（細 bar 合成粗 bar）（#21、#22）
- 修正 13:45 收盤那一刻的 bar：在 `bar_builder` 併進前一分鐘（#20）

## 2026-09-22

- 引擎改用 `Instrument` / `MarketHistory`，刪除 `config.py`（#19）

## 2026-09-18

- `Instrument` 與 `MarketHistory` 第一版：商品規格與價格資料分開（#19）

## 2026-09-17

- 新增滑價（整數跳）（#17）；確立「機制向 WT 對齊」原則（#18）

## 2026-09-16

- 交易稅改用 RAW 價計算；報表畫出手續費與稅

## 2026-09-15

- 手續費與交易稅分開記，`fees.json` 成為唯一來源（#16）；交易區間兩端語意測試

## 2026-09-12

- 委託價對齊到 HOT 復權後的網格（#14）
- 補完 `_try_fill` 與 `Account` 的測試

## 2026-09-11

- `data_updater` 改名 `marketdata`；`backtest_mini` 分成 `core/` 與 `analysis/`
- 匯出 `trades.csv`；修正報表

## 2026-09-10

- 新增報表（權益曲線圖）；開始寫 DESIGN / TODO

## 2026-09-09

- 修改 `Account` 的下單方式；`verify.py`（對帳）與 `run.py`（實驗）分開

## 2026-09-02

- 新增 `mini_backtest`：自己寫的回測引擎，用來跟 WonderTrader 對帳

## 2026-09-01

- 修正合約格式，資料更新加上保護
