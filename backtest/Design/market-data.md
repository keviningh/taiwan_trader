# 時間與資料

資料從檔案到策略：`BarArchive`（CSV）/ `TickArchive`（dsb）讀原始資料 → `MarketHistory` 整理、照時間交出 →
引擎一筆一筆走訪 → `MarketData` 的彙總器合成策略要的週期、由時鐘收 bar → 策略決策。
總覽與決策索引見 [README.md](README.md)。

## #10 交易日

夜盤屬於隔天的交易日：`Instrument.trading_date(dt)`（交給 `common/calendar.py` 的 `TradingCalendar.trading_date`）——
交易時段的 `day_boundary`（含）之後算隔天、其他算當天，再往後滾過不開市的星期（`weekdays`）與休市日（國定假日 + 臨時停市，
#35）。週五 15:00 的夜盤算到週六、週六凌晨的後半段也是週六，都滾到下週一。**`day_boundary` 因商品而異**，不能寫死：由
`products.json` 的交易時段推：`sections` 照交易日裡的順序排，有跨過午夜時是第一節的開盤（期貨 15:00），沒有就是 00:00（股票，
交易日就是日曆日）。永遠是一個時刻，沒有「沒有分界」這種值。

- **節的順序是規則**：`products.json` 讀檔時沿著時間軸檢查 —— 下一節在上一節收盤之後才開，**中間要有空檔**（相連的話
  收盤那一刻同時屬於兩節），整天最多跨午夜一次、不超過一天，最後一節不跨午夜（夜盤排到日盤後面就是排反了）。
- **7×24 是一整天的一節**（`open == close`，例如 00:00 → 00:00、外匯 17:00 → 17:00）：它的「收盤」只是交易日的分界，
  那一刻屬於下一個交易日。分界、找節、交易日結束、收盤併分鐘都照同一套規則；日曆用 `weekdays` 七天。還沒有這種商品。

- **直接比時間，不用偏移量**：「加幾小時再取日期」要選一個落在空檔裡的分界，剛好從開盤那刻算會壓在 24:00 上。
  比時間就沒有這個邊界。WT 只吃 offset，所以只有 `wt_config.to_wt_sessions` 換算，而且分界要比開盤早一小時：剛好從
  開盤那刻算（9 小時）時，WT 把 15:00 + 9 小時 = 24:00 整算進前一天，逐日權益整條錯開。前提是收盤到下一段開盤的空檔
  比一小時長（台指期 13:45 → 15:00）。

## #11 連續合約：HOT 回頭復權、RAW 不復權

換月的假損益在資料層（market_updater）就解掉了：最新合約的 RAW 與 HOT 逐點相同，歷史被縮放去接它。**係數是分段的、
方向可能相反**，而一次回測常橫跨換月點 —— 同一次回測裡有兩個價格座標系（對齊網格見 [#14](execution.md)）。

- `Instrument.factor_for(交易日)` 給那一天的係數；**用交易日查，不用掛鐘日期**。
- 係數規則只有一份（`common/rollover.py` 的 `RolloverSchedule`：換月前一天的結算價 `new_settle / old_settle` 往回累乘，
  只算到建構時給的 `through` 那天，新合約還沒有資料的換月不算；之後用 `factor(交易日)` 問）。HOT csv 用 1 分 K 的最後一天，
  回測用日曆的 `confirmed_through`：market_updater 只把 1 分 K 建到核對過的那天，所以兩者一樣，不用等讀完 bar 才算。
- **要不要復權是 `Instrument` 決定的**：換月排程是商品的（TX 只有一份）。`is_continuous` 是照排程逐日換約（HOT、RAW），
  `is_adjusted` 是價格乘係數（只有 HOT）；`TX202611`、RAW 的價格就是真實價格，`factor_for` 直接報錯。
  `test_factor_table_matches_the_hot_file` 逐根驗「每個合約的 1 分 K 照換月排程接起來 × 係數 = HOT」，HOT csv 沒跟著更新時會變紅燈。
- **座標系在 API 上是明確的**：bar 是 HOT、`ticks_in` 回的是 RAW、`stream()` 交出的 tick 換成了 HOT（#34）。
  資料層只提供係數，價格轉換跟成交、計費綁在一起（成交價留 HOT、費用按真實金額課，見 [accounting.md](accounting.md)）。
- **RAW：每天用當天的合約、價格不復權，只從 tick 讀。** tick 封存本來就照排程找當天的合約（`TickArchive.path`），
  RAW 只是不乘係數。RAW 沒有 bar 檔（market_updater 只存每個合約的 1 分 K 與 HOT），`MarketHistory(RAW, m1)` 直接報錯。
  - 給日內用：每天都空手，部位不跨換月，就不需要復權，成交價、交易明細都是真的。HOT 是乘法復權，點數跟著放大 ——
    2026-07-14 係數 1.017，同一筆交易 HOT 比實際多賠約 1.7%。
  - **每天都要空手**：不復權的部位跨過換月，會拿舊合約的成本去比新合約的價格。引擎建構時檢查收盤前平倉涵蓋每一節，
    沒有就報錯。
  - ⚠️ 換月那天，策略看到的「前一天」是舊合約合出來的 K 線，跟新合約差一個月份價差 —— 用前幾天資料算價位的策略
    （R-Breaker、DualThrustDay）那天的價位會偏。目前接受（一年約 12 天）。
- **HOT 當成一個不會到期的商品**：到期合約在最後交易日 13:30 用最後結算價現金結算，這裡不模擬，部位直接延續到下一個
  月（換月成本沒算，見 [execution.md](execution.md) 的「本引擎不模擬的事」）。
- **到期合約的最後交易日，日盤 13:30 收**：換月在到期之後的第一個交易日，所以到期日當天 HOT 還是那個月，資料只到 13:29。
  `Instrument` 建構時算出哪幾個交易日交易的是到期合約的最後一天（HOT 是排程裡每個月的到期日、而且那天還在用那個月；
  特定月份就是它的到期日），`section_at` / `day_end` 那幾天套用 `products.json` `expiry_rules` 的 `last_trading_day_sections`。
  到期規則（第 n 個星期幾、遇休市順延）在 `common/contracts.py`。

## #19、#33 資料層分兩層：參考資料與歷史資料

**判準是「實盤時哪一半不用改」。**

| | 內容 | 實盤 |
|---|---|---|
| `core/instrument.py` | 身分（`key` / `code` / `is_continuous` / `is_adjusted`）、`spec`、`session`、`holidays`、`trading_date()`、`factor_for()`、`contract_on()`、`snap()` | **不用改** |
| `core/market/` | 歷史資料：`BarArchive` / `TickArchive` 讀原始資料，`MarketHistory` 整理 | **整個換掉** |

- 實盤那一側會是另一個類別，**不假裝跟 `MarketHistory` 同介面**：離線可以一次拿完整序列、隨機存取、二分定位；
  實盤是推播、沒有未來、不能 seek。硬湊共同介面只會得到兩者的交集。所以這個拆分的價值不是「讓資料來源可
  互換」，而是「把不需要換的那一半隔離出來」。
- **型別放在 `model/market.py`**（`Bar` / `Tick` / `Period` / `VolumeSpec`）：型別是共用詞彙，來源才是會換的東西。
  放在所有來源都相依的那一層，來源之間才不會互相相依。
- **建構時把交叉約束走一遍**，錯誤出現在建立物件的地方，而不是幾萬根 bar 之後：`Instrument` 檢查商品存在、
  contract 合法、fees / sessions / 日曆的鍵都在、連續合約必須有換月排程；`BarArchive` 檢查檔案與 csv 表頭
  （只讀一行，逐列解析維持 lazy），載入時檢查日曆涵蓋與週期相符（相鄰間隔的眾數）。
- **`Bar` 帶 `trading_date`**，產生時就算好 —— 引擎因此完全不需要日曆。
- **路徑由各自的模組管**，不放全域設定檔：路徑屬於「誰要讀它」。
- **`Instrument` 的 `contract`、`MarketHistory` 的 `period` 必填**：預設 HOT 只對期貨有意義，股票忘了給會安靜地
  去找 `TWSE.STK.HOT`。

**兩種原始資料的性質完全不同**，所以分開讀：

| | bar（`BarArchive`） | tick（`TickArchive`） |
|---|---|---|
| 來源 | 我們自己產生的 CSV，純文字、零依賴 | WonderTrader 的 dsb，要 `wtpy`（延遲 import，沒有 wtpy 照樣跑 bar） |
| 讀法 | 一次載入 | 一天約 18 MB，一次一天、只快取最近那天 |
| 缺天 | 不缺 | 有缺天，那不是錯 |

archive 只忠實交出原始資料；換座標系是整理，放在 `MarketHistory`。

| `period` | 必要的來源 | 找不到 |
|---|---|---|
| 分鐘線、日線 | bar 檔 | 建構時報錯 |
| `tick` | tick 封存 | 建構時報錯（例如股票沒有封存） |

- 分鐘線、日線的 tick 是**輔助**（只給 `ticks_in` 判斷 bar 內順序，[#26](execution.md)），用到才讀，沒有就回 `None`。
  **`None` 與空 list 是兩件事**：`None` 是「這天沒有封存」，空 list 代表 bar 與封存不同源。
- **tick 檔依當天實際合約精確查找**（`TAIFEX.TX.202608_tick_20260803.dsb`）：`Instrument.contract_on(交易日)` 對連續
  合約查換月排程，特定月份就是它自己。不用萬用字元 —— 回測特定月份時可能拿到別的月份而不報錯。
- **讀 dsb 直接呼叫 wtpy**（`WtDataHelper.read_dsb_ticks`），不經過 market_updater —— 那要 `market_updater/` 在
  `sys.path` 上，`python run_*.py` 沒有。
- **`ticks_in(bar)` 是 `[bar.dt, bar.end_dt)`**，該節最後一根右端閉（#20），用 `bisect` 定位。
- **測試的資料替身**：`tests/backtest/helpers.py` 的 `FakeHistory` 只有 `instrument` / `period` / `stream()` ——
  因為引擎實際只用到這些，它本身就是「引擎對資料層的相依有多少」的文件。

## #20 Bar 的時間語意：檔案標收完的時刻，記憶體裡起點與終點都有；收盤那一刻屬於該節最後一根

**CSV 的時間是收完的時刻，涵蓋 `[標籤 − 長度, 標籤)`**：`10:01` 這根是 `[10:00:00, 10:01:00)`，剛好 10:01:00 的成交算
下一根。標籤就是看得到這根的時刻，跟 WT 對 csv 的讀法一致（日盤 08:46 ~ 13:45），也跟即時合出來的 K 同一套。
**不做「開盤 / 收盤標籤」開關**：標籤是生產者與每個消費者之間的契約，做成開關後 CSV 自己看不出是哪個模式產生的。

**`Bar` 同時帶起點 `dt` 與終點 `end_dt`**（#36），`BarArchive` 讀檔時從標籤換出來：分鐘線的終點是標籤，起點是標籤所在視窗
照時鐘對齊的開頭；日線是交易日的 `day_start` / `day_end`。撮合看起點、決策看終點，都不看標籤。成交記在那根的起點，WT 記在
標籤，所以 `verify_*.py` 比對前把 WT 的時間換成起點。

**兩端都含的交易時段必有一端多一個瞬間**：台指日盤 `08:45:00`–`13:45:00` 兩端都含，任何等長半開分桶都鋪不滿，
特例只能選長在哪一端。放在安靜的收盤端（收盤那一刻偶爾 1~4 口；開盤那一刻是集合競價，每天幾百口）。

- **收盤那一刻的成交併進該節最後一根，標收盤**：13:45:00 屬於標 13:45 那根、05:00:00 屬於標 05:00 那根。產生資料的兩條
  路徑都這樣做 —— market_updater 的 `ticks_to_bars`（CSV，用 `common/sessions.py` 那個合約當天的每一節；不在任何一節裡的成交報錯），與引擎內的
  `TimeAggregator`（問 `section_at`：那一刻是那一節的收盤才併）。兩條路徑產生的 m1 一致，結算日的 13:30:00 也一樣。7×24 的分界不是收盤，不併。
- **`ticks_in` 對該節最後一根右端是閉的**：否則那根的 OHLC 含了 13:45:00 的成交，`ticks_in` 卻取不到。
- **粗週期的標籤最多到那一節收盤**：m60 日盤最後一根標 13:45，結算日標 13:30。
- **日線標當天最後一節的收盤**：股票 `13:30`；台指期 `13:45`（結算日 `13:30`），日期就是交易日。
- **所有 CSV 同一種欄位，最後一欄是 `trading_date`**（HOT、各月份、股票，每個週期都一樣）：夜盤屬於下一個交易日，檔案直接寫明，
  讀的人不用先知道拿到哪一種檔。代價是日線的這一欄永遠等於 `date`。WT 照欄名讀，多的欄位會忽略。
- **第一根的標籤要對得上，不然報錯**（`BarArchive._check_label`）：標起點的舊檔讀進來每根都會早一分鐘，不會壞、只會算錯。
  代價是只驗第一根，同一個檔裡混了兩種標籤抓不到。

## #21 前視的判準：交付時刻，不是內容的包含關係

**一根 bar 的交付時刻早於它的視窗結束時刻，才是前視。**「粗 bar 含有細 bar」不是 —— 那就是彙總的定義。
會混淆的是起點：從 `13:40` 開始的 m5 看起來比從 `13:44` 開始的 m1 舊，但兩者的視窗終點都是 13:45:00、也都在那一刻交付。
所以用交付時刻（`end_dt`，#36）思考，不用起點。

真正的前視長這樣：13:42 就把一根從 `13:40` 開始、高低點卻涵蓋到 13:45 的 m5 交出去 —— 影響大多數時點，而且不會報錯。

## #22 `Period` 分三類；量別彙總只吃 tick、不切單

- **`Period.kind` = `tick` / `minute` / `day`，是獨立欄位**：tick 與日線的 `minutes` 都是 `None`，一個可空整數編不出
  三種類別；tick 也不能用 `minutes=0`（分桶的 `%`、`//` 會炸，而且是假話）。`kind` 只服務 `can_aggregate_to`；需要
  時鐘算術的地方問的是「有沒有固定長度」，直接看 `minutes is None`。
- **日線不是「1440 分鐘」**：台指期一個交易日是 15:00–05:00 加 08:45–13:45，共 19 小時而且跨日曆日。
- **彙總只能往粗走**，分鐘級之間要是整數倍（`m5 -> m7` 切不出完整的塊）；沒有東西彙總得出 tick。
- **量別取樣（`VolumeSpec`）是 `Period` 的姊妹型別**，不能合成一種：成交量門檻沒有長度、不能排序、也不能比整數倍。
- **`VolumeAggregator` 硬性只吃 `Tick`**：餵比 tick 粗的底料會退化 —— 跨過門檻的那一根切不開（m1 做 200 口的量別
  bar，最大會到門檻的 19 倍），而型別表達不了「合法但沒用」，所以寧可大聲失敗（`tick_as_bar` 只吃 Tick）。
- **不切單**：累積到跨過門檻就收，`volume` 只會 ≥ 門檻。切的話等於捏造沒發生過的成交（一筆變兩筆、下一根的
  `open` 變成被拆單的價格），而「有人一次吃了一大筆」正是量別取樣想捕捉的。每個交易日至多一根低於門檻的
  （換交易日強制收）。

## #24 `Tick` 帶交易日；彙總視窗有界；委託帶 `tag`

- **`Tick` 帶 `trading_date`**：tick 自己就是一條序列（彙總的底料、實盤的 feed），手上沒有 bar 可以查。
- **彙總視窗有界**：`Subscription(spec, count)` 的 `count` **沒有預設值** —— 「無界」不該是忘記傳參數的後果
  （m1 無界跑 10 年是數百 MB）。`count` 同時就是暖身門檻。⚠️ `count` 必須 ≥ 策略自己切的量：`dual_thrust`
  宣告 30、用 `[-30:-1]` = 29 根；宣告 29 卻切 `[-30:-1]` 會拿到 28 根而不報錯。
- **`MarketData.bars(name)` 回傳內部 list 本身，唯讀是約定而非結構**：指標運算幾乎都會 `np.array(...)`，numpy 對
  list 有快速路徑；`tuple` 每次多付一次複製；自製 `Sequence` 包裝讓 `np.array` 慢 3 倍。真需要防寫時改成
  `tuple(...)` 是一行、對讀取端相容 —— 可逆就先選簡單的。代價寫在 docstring：就地修改會改到彙總器狀態，症狀離
  原因很遠。不用 `deque`：不支援切片。
- **委託帶 `tag`**（`Order.tag` -> `Lot` -> `Trade.entry_tag` / `exit_tag`）：WT 的 `trades.csv` 每次成交帶一個 tag，
  一趟來回對應兩個。部分平倉時剩下的批次保留原 tag；反手時新批次的開倉標籤就是那張單的 tag；不傳是空字串。
  ⚠️ `dual_thrust.py` 沒填 tag —— 對帳階段一只比 `(entry_dt, exit_dt, qty)`，規則不同但時間口數恰好相同時照樣是綠的。

## #15 交易區間：用交易日、兩端都包含、看 bar 的起點

`set_trading_range(first, last)` 給交易日（`date`），不給時間 —— 一天就是一個交易日，不用想夜盤從前一天 15:00 開始、
週一要推回上週五：

    first  起點 = 區間裡第一個交易日的 `Instrument.day_start`（台指期是前一個交易日 15:00 的夜盤）；決策依據的那根
           main bar 從起點（含）之後開始才下單，權益從起點那一分鐘開始記
    last   終點 = 區間裡最後一個交易日的 `day_end` 前一分鐘：這一筆所屬的分鐘 > 終點就結束（收盤那一刻算該節最後一分鐘）
    沒設   整份資料，從頭讀

**寫到非交易日就往內找**（`calendar.trading_days(first, last)` 的頭尾）：起點往後、終點往前，結果不會超出寫的範圍；
一天交易日都沒有（只寫了週末、起點比終點晚）就報錯。不往外找 —— 寫 `2024-01-01` 不該跑到去年，往外找也得訂一個
「找幾天就放棄」的數字，春節這種長假很難訂。

**資料從第一天往前推暖身需要的天數開始讀**（`MarketHistory.stream(since=)`，tick 更早的檔不打開）：天數照策略的訂閱算
（`_warmup_days`）—— 日線一根一天；分鐘線照一天的交易分鐘數換算、無條件進位（台指期 1140、股票 270）；tick 與量別
沒有長度，當一天；取最多的再多留一天。跑一天 R-Breaker（RAW tick）從頭讀 76 秒，只讀暖身 3 秒。
⚠️ 資料不夠早（或暖身期間剛好缺 tick）時，策略暖好才開始交易 —— 不報錯、也不提醒，起點等於往後挪。

**看 bar 的起點、不看觸發決策的那一筆的時間**：tick base 的決策可能被下一分鐘的第一筆觸發（那筆已經跨過邊界）；main
比 base 粗時，從 09:00 開始的 m5 是在 09:04 開始的那根 m1 收。START 要限制的是「策略在看哪一根」，不是「哪一筆觸發了決策」。
終點同理：用 `item.dt > end`，tick base 會在 10:00:01 就結束，從 09:59 開始的那根收不起來。

**跟 WT 對齊靠設定**：WT 的起點是「標籤 > start」，所以 `bt_futures.py` 設 `202607031500`、`verify_futures.py` 設交易日
07-06，兩邊都從 07-03 15:00 開始（標 15:01）的那根開始決策。只改一邊的話，第一筆的損益會一直留在累計
已實現裡，逐日權益全部不同。

## #34 引擎走訪行情串流：同一個迴圈跑 bar 或 tick

    for item in history.stream():          # Bar 或 Tick，照時間順序
        時鐘收到期的 bar（#36）→ 決策
        broker.step(item)                  # 交易所把 tick 當退化 bar 撮
        market.push(item)                  # 彙總器把 tick 合成 m1
        權益取樣

- **`stream()` 是 generator**：base 是 bar 時照順序交出；base 是 tick 時一天一天讀，記憶體裡只有一天。照交易日的
  順序接起來時間就是對的（交易日 D 從前一天 15:00 開始）。
- **tick 在 `stream()` 換成 HOT**，算法跟產生 CSV 時一樣（`round(RAW × 當天係數, 2)`），迴圈與策略只看到 HOT。
- **撮合把 tick 當成 OHLC 都相同的退化 bar**（`tick_as_bar`，`end_dt = dt`），撮合規則代進去剛好都對。bar 與 tick
  唯一的差別是有沒有長度（[#38](execution.md)）。
- **權益每分鐘一筆**，取那一分鐘最後的狀態（收盤那一刻算進前一分鐘）。m1 / 日線本來就每根一筆；tick base 自動
  壓縮。每天的數字由 `compare.py` / `report.py` 從分鐘彙總。
- **m1 與 tick 的差異只剩成交價**：m1 base 用下一根的開盤，等於假設單搶在下一分鐘第一筆之前（1 秒解析度分不出先後，
  略為樂觀）；tick base 在那一筆之後決策、下一筆成交。DualThrust 一週的交易數與時間全部相同，進場價平均差 −0.02 點。
  tick 一週約 20 秒（大多在讀 dsb），m1 不到 1 秒。

## #35 交易日曆：正本由 market_updater 產生，WT 的格式用產生的

    storage/reference/calendar.json  ──wt_config.to_wt_holidays()──>  backtest_wt/common/holidays.json
      （market_updater 寫）               （bt_*.py 啟動時跑）           （configbt.yaml 讀這個）

格式與 `TradingCalendar` 在 `common/calendar.py`（market_updater、backtest、`wt_config` 共用）：一份日曆一筆（`TAIWAN`），有 `weekdays`、`holidays`（證交所休市日表）、
`closures`（臨時停市，比對證交所的實際交易日找出來）、`scheduled_through`（休市日表涵蓋到哪天）。商品用哪份日曆看
`products.json` 的 `calendar`。實際交易日核對到哪天（`confirmed_through`）在 `calendar_confirmed.json`，不進 git；沒有它 `Instrument` 直接報錯，
要先跑 market_updater。

- `Instrument.calendar` 是那份 `TradingCalendar`；休市日（`closed_days`，平日卻不開市的日子）是 `holidays` 與 `closures` 的聯集，`weekdays` 決定哪幾天固定開市。
- **超出涵蓋範圍就報錯**：日期在 `start` 之前或 `scheduled_through` 之後時 `is_trading_day` 直接報錯，所以 `trading_date`
  不會把休市日表以外的日子當成交易日往後推（不報錯只算錯）。讀 bar 時每個交易日都會經過它。
- **跟費用同一個模式**：WT 吃的格式每次跑都重新產生，不手動維護第二份（`wt_config.py`）。
- WT `funds.csv` 在假日附近的讀法見 [reconciliation.md](reconciliation.md)。

**日曆與交易所交叉檢查**：回測與 WT 用同一份日曆，日曆漏記停市日時兩邊錯得一樣、對帳抓不到。但交易所自己分了
交易日 —— tick 檔名就是交易日，跨假日的夜盤放在假日後第一個交易日的檔裡；日曆少一天或多一天，`trading_date`
就會停在別天。

- **讀 tick 時**（`TickArchive.day`）：頭尾兩筆用日曆算的交易日要等於檔名，否則報錯。日曆少了休市日只有頭一筆
  （夜盤）會錯；多標休市日整天都錯。驗兩筆是因為某一盤可能缺資料。
- **讀 CSV 時**（`BarArchive.bars`）：每一根的 `trading_date` 欄（建 bar 時從 tick 檔名帶過來的）要等於日曆算的，否則報錯。
  股票的這一欄就是 `date`，擋得住日曆多標休市日，抓不到漏標。
- **測試**（`test_calendar_agrees_with_the_exchanges_trading_dates`）：回測只讀 HOT，所以另外逐根比每個合約的 1 分 K。
- **不檢查**日曆說是交易日、卻沒有 tick 檔：封存本來就有缺天。

## #36 `Bar` 帶 `end_dt`；彙總器由時鐘收 bar

**`end_dt` = 收完、看得到它的時刻，由產生 bar 的地方填。** 收盤要的知識（週期、交易時段、最後一筆）只有產生者有；
由消費者依週期推算，等於把產生者的知識搬過去重做，而且推不出量別 bar。前例：LEAN 的 `BaseData` 同時有
`Time` / `EndTime`。

| 產生者 | `end_dt` |
|---|---|
| `BarArchive`（CSV） | csv 的標籤（m60 日盤最後一根 13:45）；日線 = `Instrument.day_end(交易日)` |
| `TimeAggregator` | **視窗終點，截在收盤**：第一根 bar 所在那一節的收盤（m60 的 13:00 那根 → 13:45，結算日 → 13:30）；日線 = `day_end` |
| `tick_as_bar` | `= dt` |
| `VolumeAggregator` | 最後一筆的時間 |

- **時間彙總取視窗終點**，不取「最後一根組成它的 `end_dt`」：缺資料時兩者不同（m5 缺了 10:04）。`end_dt` 是決策
  時間，而實盤看時鐘、到 10:05 才收。
- 引擎的委託時間 = main 剛收掉那根的 `end_dt`（[#28](execution.md)）；`ticks_in` 取 `[dt, end_dt)`。
- **收盤照那一天實際的時段，不用每天固定的收盤時刻**：彙總器收兩個函式 —— `section_at(dt)`（在哪一節，收盤那一刻也算）
  與 `day_end(交易日)`（最後一節的收盤，結算日 13:30、7×24 是交易日的分界）—— 引擎給 `Instrument` 的。彙總器本身跟商品
  無關，測試傳合成的時段（`tests/backtest/helpers.py` 的 `TW_FUTURES`）。截在第一根 bar 所在的節，不用視窗起點：
  起點可能還沒開盤（m60 的 08:00）。
- **只問最後一節**：`day_end` 只要交易日加上最後一節的收盤（最後一節一定收在交易日當天，讀檔時檢查）。要問「某一天
  所有的節」就得知道夜盤開在前一個交易日（台指期：週五晚上）還是前一個日曆日（CME、外匯：週日晚上），那條規則現在
  沒有 —— `section_at` 照時鐘找，不需要它。

**時鐘：彙總器有兩個輸入 —— 資料與時間。** 只靠資料的話，tick base 要等下一筆才知道上一根收了（13:44 那根要到
15:00 的第一筆）。

    push(item)     資料進來：累積；剛好填滿就當場收
    advance(now)   時間到了：進行中那根 end_dt <= now 就收
    deadline       進行中那根的終點（MarketData.next_deadline 取最早的）

- **觸發在外面、判斷在裡面**：「時間過了」由時鐘告訴它，「我收了沒」只有它知道。回測沒有真的時鐘，由引擎模擬 ——
  每筆資料之前，先把 `deadline < item.dt` 的收掉、在那個時刻決策。**嚴格小於**：剛好落在終點的那一筆可能是收盤
  那一刻（13:45:00），要先併進去。前例：LEAN consolidator 的 `Scan(time)`、Nautilus 在時鐘上掛 timer。實盤還要一段
  寬限（遲到的成交），回測不需要。
- **`push` 裡的收 bar 不能拿掉**：收的條件只有一個（這根的終點到了），只是有兩種方式知道。全部交給時鐘的話，bar base
  會整個晚一根（10:04 那根 m1 進來時 m5 已經完整，但下一筆 10:05 不嚴格大於終點）；剛好落在終點的一筆 tick 只能靠
  `push` 收；`MarketData` 也不一定有引擎在旁邊（測試、實盤 feed 只呼叫 `push`）。
- **收了什麼由回傳值交出**：`MarketData.push` / `advance` 回傳 main 剛收掉的那根（沒收是 `None`），引擎交給
  `_decide(bar)` —— 交易區間看它的起點、委託時間用它的終點。同一根不會決策兩次；同一個 item 可能叫兩次 `_decide`，
  那是兩根不同的 bar（時鐘收上一根、`push` 填滿下一根）。
- ⚠️ main 是日線時，決策在 13:45（收盤）—— 盤別規則開著時會盤外拒單，跟日線 base 是同一個問題（[#29](execution.md)）。
