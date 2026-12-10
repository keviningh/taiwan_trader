# backtest 設計

> 這裡寫的是**現在的設計**：系統怎麼分、資料怎麼流、每一個成交假設為什麼這樣選。每一個執行假設
> 都是有意識選過的，不是套件替我們選的 —— 改引擎行為時這裡一起改。待辦看 [TODO.md](../../TODO.md)。

| 文件 | 內容 |
|---|---|
| 這份 | 目的、資料流、檔案分工、怎麼跑、相依方向、決策索引 |
| [execution.md](execution.md) | 委託與撮合：單的家族、OMS、券商、交易所、延遲、盤別、撮合規則、滑價、不模擬的事 |
| [market-data.md](market-data.md) | 時間與資料：交易日、bar 的時間語意、彙總、時鐘、資料層、tick |
| [strategy.md](strategy.md) | 策略介面：`decide`、`MarketData`、引擎定位 |
| [accounting.md](accounting.md) | 記帳與費用：FIFO、手續費與稅 |
| [reconciliation.md](reconciliation.md) | 跟 WT 對帳：四階段、精度、費用口徑、基準參數 |
| 這份最後 | 測試怎麼守：每一塊由哪支測試守、`verify_*.py` 守不到什麼 |

## 目的

`backtest/` 是手寫的最小回測引擎。目的**不是**功能完整，而是把每一個成交假設自己決定一次、
寫清楚，再跟 WonderTrader（WT）比對，找出 WT 替我們做了哪些原本不知道的決定。

## 資料流

```
MarketHistory.stream()           一筆一筆交出 bar 或 tick（依時間）
  └─ 引擎迴圈（每一筆）
       ├─ 時鐘：到期的 bar 收掉 → decide           （決策 #36）
       ├─ SimBroker.step(item)                    券商：收請求、失效、觸發條件單
       │    └─ SimExchange.step(item)             交易所：收請求、失效、撮合
       │         └─ 回報 → OrderManager.on_report、成交 → Account.apply_fill
       ├─ MarketData.push(item)：main 收了 → decide
       └─ 權益每分鐘取樣

decide(market, account) -> [Order]               策略：宣告現在想要的單（決策 #23、#27）
  └─ OrderManager.reconcile -> [Request]         客戶端：diff、對齊網格、事前檢查
       └─ SimBroker.submit(requests)              （決策 #30、#31）
```

## 檔案分工

| 檔案 | 職責 |
|---|---|
| `model/market.py` | 市場資料的詞彙：`Bar` / `Tick` / `Period` / `VolumeSpec`，風控看的價格 `PriceRange`。策略與平台共用，**只有型別**（決策 #30） |
| `model/order.py` | 委託的詞彙：統稱 `Order`，`MarketOrder` / `LimitOrder` / `TouchOrder`（觸價，停損是其中一種）/ `OCAOrder`（一組觸價），`OrderSide`、`Cross`。策略與平台共用 |
| `core/engine.py` | `BacktestEngine`：推進時鐘、餵資料、呼叫策略、套用成交、記權益。**不撮合、不 diff、只跟券商說話**（決策 #30） |
| `core/instrument.py` | 一個可回測的商品：`Instrument` 建構時把 `spec` / `tax` / `ticks` / `session` / `calendar` / `rollovers` / `factors` 一次組好（`contract` 必填；`trading_date`、`section_at`、`day_end`（套用結算日）、`factor_for`、`snap`、`contract_on`）/ `Session`。商品設定、日曆、換月排程透過 `common/` 讀。**不含價格資料**（決策 #19、#33） |
| `core/account.py` | `Lot` / `Trade`、`Account`（FIFO 批次記帳）、`Commission`。乘數與稅率由呼叫端給（`Instrument.spec.multiplier`、`Instrument.tax`） |
| `core/market/history.py` | 歷史資料的整理層：`MarketHistory(instrument, period=)`，`stream()` 依時間交出 Bar 或 Tick（tick 換成 HOT），`ticks_in(bar)`（決策 #33、#34） |
| `core/market/bars.py` | bar 檔：`BarArchive` —— 找 CSV、驗欄位、讀取、檢查週期 |
| `core/market/ticks.py` | tick 封存：`TickArchive` —— 依當天實際合約找 dsb、用 wtpy 讀、快取一天、依時間查、對日曆 |
| `core/market/aggregator.py` | 細資料合成粗 bar：`TimeAggregator` / `VolumeAggregator` |
| `core/market/data.py` | 策略看到的市場資料視圖（多週期、有界）：`Subscription` / `MarketData`。引擎驅動、策略唯讀 |
| `core/execution/client_order.py` | 客戶端那份委託：`OrderStatus`、轉換表、`ClientOrder`、`Blocked`。只有 `OrderManager` 改它（決策 #27、#31） |
| `core/execution/messages.py` | 客戶端與券商之間的協定：`Request` / `Report`（決策 #31） |
| `core/execution/order_manager.py` | 客戶端：宣告 -> 照風控的限制改寫 -> diff -> 事前檢查 -> 請求；`on_clock` 每一筆資料讓限制生效；`on_report` 照回報更新自己的單 |
| `core/execution/risk_manager.py` | 風控：`RiskManager` 只做判斷 —— `restriction`（收盤前只准減倉、平倉，`FlatBeforeClose`；保證金的風險指標與停機，`MarginRule`；單日虧損，`DailyLossLimit`）、`check`（部位上限、保證金預扣）；執行在 OMS（決策 #29） |
| `core/sim/broker.py` | 模擬券商：`submit` / `step` -> 回報。扣著條件單（觸價），其他轉送；引擎唯一的執行端窗口（決策 #38）。上實盤換成券商 adapter |
| `core/sim/exchange.py` | 模擬交易所：接單規則、盤別、撮合、滑價；只收市價與限價。只發回報，不碰帳戶與客戶端的單。上實盤消失 |
| `core/sim/book.py` | `SimBook`：上簿、撤改、盤別失效、移出 —— 交易所的簿與券商扣著的條件單共用 |
| `analysis/metrics.py` | 純函式績效指標（`Summary`）。**只算不呈現**，零第三方依賴 |
| `analysis/report.py` | 呈現：`print_summary`（終端機）與 `draw_summary`（單張 PNG）。**不做統計**，只吃 `BacktestResult` |
| `analysis/export.py` | 落地成 csv 給機器讀。零第三方依賴，寫原始值不四捨五入 |
| `analysis/compare.py` | 與 WT 的四階段對帳。**不讀檔** —— 兩邊的 `ComparableRun` 由 `verify_*.py` 備好傳進來 |
| `run_futures.py` / `run_stock.py` | 實驗進入點，期貨 / 股票各一個（隨便改參數，**不做 WT 比對**） |
| `verify_futures.py` / `verify_stock.py` | 回歸測試進入點，期貨 / 股票各一個（基準設定，跟 WT 比對） |
| `strategies/dual_thrust.py` | 基準策略，翻譯自 WT 版，**禁止更動行為** |
| `strategies/dual_thrust_day.py` | 多週期變體：**軌用日線、觸發用 m1**。`DualThrustDay`：空手時這根碰到軌就下一根市價進場；持倉時掛反向觸價停損（口數 = 部位，出場後回到空手）。跟基準差兩個軸，不是受控對照。`DualThrustDayOCA` 繼承它、只換空手時的進場：上下軌各掛一腳觸價（OCA），碰到哪一軌就在那一刻進場 |
| `strategies/ma_cross.py` | 日線均線交叉，只做多。用來檢查日線 base 的機制，不是要評估策略 |
| `strategies/ma_cross_intraday.py` | m1 日內均線交叉，多空都做、交叉就反手；收盤前平倉交給風控 |
| `strategies/r_breaker.py` | 日內策略：前一天的高低收算六個價位，空手順勢突破、持倉碰過觀察價後回到反轉價就反手，收盤前平倉交給風控。`RBreaker` 經典版，`RBreakerScaled` 繼承它、只換價位算法（係數 a、b、c） |
| `backtest_wt/bt_futures.py` / `bt_stock.py` + `backtest_wt/configbt.yaml` | WT 那側的回測進入點 |
| `backtest_wt/outputs_bt/{futures,stock}/{closes,funds,trades}.csv` | WT 輸出，對帳來源 |

## 怎麼跑

```bash
python3 backtest/run_futures.py   # 做實驗（期貨），不做 WT 比對，圖畫到 backtest/outputs/
python3 backtest/run_stock.py     # 做實驗（股票）
python3 backtest/verify_futures.py  # 跟 WT 逐項對帳（期貨）
python3 backtest/verify_stock.py    # 跟 WT 逐項對帳（股票）
python3 -m pytest                 # 測試（設定在根目錄 pyproject.toml）
```

**平坦模組**：`backtest` 不是 Python 套件（`from core.account import ...`），進入點直接執行。
腳本模式會把**腳本所在的目錄**放進 `sys.path[0]`，從哪個目錄下指令、或用編輯器的執行按鈕都一樣。
代價是只能被執行、不能被 import —— pytest 靠 `pyproject.toml` 的 `pythonpath = ["backtest", "."]`。
參考資料透過根目錄的 `common/` 讀，所以進入點（`run_*.py`、`verify_*.py`）會把專案根目錄加到 `sys.path` 最後面。
`core/`、`analysis/` 沒有 `__init__.py`（namespace package）。`strategies` 這個名字在 repo 裡有兩個
（`backtest/` 與 `backtest_wt/`），由 `tests/backtest/test_module_layout.py` 釘住選到哪一個。

```
backtest/
├── run_*.py / verify_*.py  執行層：做實驗 / 跟 WT 對帳（期貨 / 股票各一支）
├── model/               策略與平台共用的詞彙（只有型別）：market.py、order.py
├── core/                模擬本體
│    ├── engine.py          時鐘 + 協調（只跟券商說話）
│    ├── instrument.py      商品身分、規格、日曆、復權係數、網格
│    ├── account.py         FIFO 記帳
│    ├── market/            history.py / bars.py / ticks.py / aggregator.py / data.py
│    ├── execution/         上實盤也留：client_order.py / messages.py / order_manager.py / risk_manager.py
│    └── sim/               只有回測才有：broker.py / exchange.py / book.py
├── analysis/            吃跑完的 BacktestResult：metrics.py / compare.py / report.py / export.py
└── strategies/
```

相依方向單向、沒有循環：

```
model.*              ← 不依賴任何模組
core.execution.*     → model, core.account（OMS 讀部位）, core.instrument（對齊網格）
core.sim.*           → core.execution.messages, model, core.instrument
core.market.*        → model, core.instrument
core.engine          → core.execution, core.sim, core.market, core.account, model
analysis.*           → core.engine, core.account, analysis.metrics
strategies.*         → model, core.market.data（只拿 Subscription）
```

- **策略不准 import `core.engine`、`core.execution`、`core.sim`**（決策 #30）。
- **`analysis/` 不碰設定、不讀檔**：`compare()` 收兩個轉好的 `ComparableRun`，WT 輸出在哪是
  `verify_*.py` 的事 —— `compare()` 因此是純函式，可以餵手刻的資料測，不必準備真的 WT csv。

## 決策索引

決策編號全域唯一、不重編 —— 程式註解寫的「決策 #N」用這張表找。

| # | 決策 | 在哪 |
|---|---|---|
| #1 | 對帳四階段，順序不可換 | [reconciliation.md](reconciliation.md) |
| #2 | 對帳目標是 `closes.csv` | [reconciliation.md](reconciliation.md) |
| #3 | 價格精度 | [reconciliation.md](reconciliation.md) |
| #4 | 費用口徑差異 | [reconciliation.md](reconciliation.md) |
| #5 | `Account` 三條不變式 | [accounting.md](accounting.md) |
| #6 | `Account` 不認識 Bar | [accounting.md](accounting.md) |
| #7 | 委託模型是宣告式 | [strategy.md](strategy.md) |
| #8 | 記帳用 FIFO | [accounting.md](accounting.md) |
| #9 | 契約規格不寫死 | [accounting.md](accounting.md) |
| #10 | 交易日定義 | [market-data.md](market-data.md) |
| #11 | 連續合約：HOT 回頭復權、RAW 不復權 | [market-data.md](market-data.md) |
| #12 | 資料更新後重跑 WT 基準 | [reconciliation.md](reconciliation.md) |
| #13 | 撮合假設的評價原則 | [execution.md](execution.md) |
| #14 | 成交價對齊到可交易的網格 | [execution.md](execution.md) |
| #15 | 交易區間：用交易日、兩端都包含、看 bar 標籤、只讀暖身需要的資料 | [market-data.md](market-data.md) |
| #16 | 手續費與交易稅分開記；費用怎麼餵給 WT | [accounting.md](accounting.md)、[reconciliation.md](reconciliation.md) |
| #17 | 滑價模型 | [execution.md](execution.md) |
| #18 | 引擎機制向 WT 對齊 | [reconciliation.md](reconciliation.md) |
| #19 | 資料層的分工 | [market-data.md](market-data.md) |
| #20 | Bar 的時間語意 | [market-data.md](market-data.md) |
| #21 | 前視的判準：交付時刻 | [market-data.md](market-data.md) |
| #22 | `Period` 分三類、量別彙總 | [market-data.md](market-data.md) |
| #23 | 策略介面：推送事件 + 拉取資料 | [strategy.md](strategy.md) |
| #24 | Tick 帶交易日、彙總視窗有界、委託帶 tag | [market-data.md](market-data.md) |
| #25 | `MarketData` 與 `(market, account)` | [strategy.md](strategy.md) |
| #26 | 一根 bar 內的撮合順序 | [execution.md](execution.md) |
| #27 | 單的家族、宣告式 diff、委託生命週期 | [execution.md](execution.md) |
| #28 | 延遲用時間表達 | [execution.md](execution.md) |
| #29 | 事前檢查、風控的限制（收盤前平倉）、拒單、盤別失效 | [execution.md](execution.md) |
| #30 | 三層各成一個物件 | [execution.md](execution.md) |
| #31 | 客戶端與交易所只靠訊息往來 | [execution.md](execution.md) |
| #32 | 市場資料與引擎的接線 | [strategy.md](strategy.md) |
| #33 | 歷史資料分兩層 | [market-data.md](market-data.md) |
| #34 | 引擎走訪行情串流 | [market-data.md](market-data.md) |
| #35 | 交易日曆正本；`funds.csv` 在休市日附近的讀法 | [market-data.md](market-data.md)、[reconciliation.md](reconciliation.md) |
| #36 | `Bar.end_dt` 與時鐘收 bar | [market-data.md](market-data.md) |
| #37 | 引擎是 CTA 型 | [strategy.md](strategy.md) |
| #38 | 停損由券商扣著 | [execution.md](execution.md) |

## 測試怎麼守

| 守備範圍 | 由誰守 |
|---|---|
| 真實資料的端到端一致性 | `verify_futures.py`、`verify_stock.py`（[reconciliation.md](reconciliation.md)） |
| 單的詞彙：不能直接建 `Order`、口數為正、觸價的方向與口數來自裡面那張、槽位、相等比較、`release`、`may_send`、`capped` | `test_order.py` |
| 撮合：市價 / 限價 / 停損 × 買賣 × 觸價 / 未觸價 / 跳空 / 邊界；滑價；成交價不優於 bar 的不變式 | `test_try_fill.py` |
| 對齊網格：取整方向（照單別與觸價方向）、落在網格上、換月前後、OMS 比對前對齊；tag 的流向 | `test_grid_alignment.py` |
| 簿（`SimBook`）：上簿、重複單號、撤改、收盤那一刻的兩條規則、失效、移出、到達價 | `test_book.py` |
| 委託生命週期：狀態轉換、diff、改單、延遲與競態、盤別失效、盤外拒單、事前檢查（最壞部位分方向算）、照回報更新 | `test_order_book.py` |
| 先撤、後送：反手等撤單、扣著期間有成交就作廢、還沒被接單的單、新決策清掉、改單不等 | `test_cancel_before_new.py` |
| 收盤前平倉：風控的限制、只准減倉（反手只平倉、口數加總、OCA 取最大腳）、先撤後平、不等決策就平倉、建構時檢查 | `test_flat_before_close.py` |
| 保證金：風險指標的兩個門檻、多單看低空單看高、空手不夠一口就停機、限制的嚴格順序、送出前預扣在外的單（用最新價）、建構時檢查、接上引擎用的是上一根 | `test_margin.py` |
| 停機：撤掉在外的單、不送新單、期間的紀錄與自動解除、引擎不叫策略但權益照記 | `test_halt.py` |
| 單日虧損：超過就平倉、多單看低空單看高、超過一次記到換日、換日重設基準、建構時檢查、接上引擎隔天恢復 | `test_daily_loss.py` |
| 券商與交易所：請求 -> 回報、送達時間、兩段延遲、同一根多張的順序（悲觀規則、tick 走勢與退路）、條件單由券商扣著（觸發、撤改、收盤那一刻、tick 下一筆、晚到的子單）、停損限價 | `test_sim.py` |
| 記帳：加碼、部分平倉、完全平倉、反手、多批 FIFO、費用攤分、計費基礎價 | `test_account.py`、`test_contract_spec.py` |
| 彙總：交付時機、視窗起點、不跨交易日、不切單、有界視窗、tick 輸入、收盤那一刻、`end_dt`、時鐘、照那一天的時段收（結算日、7×24） | `test_aggregator.py` |
| `MarketData` 與引擎的接縫：訂閱驗證、main、暖身、名稱鍵、時鐘、只有 main 收才叫策略 | `test_market_data.py` |
| 引擎跑 tick：決策時間、權益取樣、交易日的起點與終點、時鐘在收盤決策 | `test_tick_base.py` |
| 交易區間：第一天從夜盤開始、最後一天到收盤、寫到非交易日往內找、沒有交易日報錯、暖身天數照訂閱推算、從暖身起點讀、資料不夠早只是晚點交易 | `test_trading_range.py` |
| 歷史資料（真實資料）：串流（含從某個交易日開始）、tick 換成 HOT、依合約找 tick 檔、日曆與交易所的交易日一致、`Session`、`day_start` / `end_dt`、`ticks_in`、結算日提早收盤、一整天的一節 | `test_market_history.py`、`test_instrument.py` |
| RAW（真實資料）：跟 HOT 同一份換月排程、沒有係數、只從 tick 讀、價格是那個月份的成交價、引擎要求每節收盤前平倉 | `test_raw.py` |
| 模組配置：平坦模組 import、`strategies` 選到哪一個 | `test_module_layout.py` |

策略不寫測試：基準策略（`DualThrust`、`MaCross`）由 `verify_*.py` 跟 WT 逐筆比對，實驗策略會一直改、不測。引擎的測試用寫死的腳本當策略。

測試都在 `tests/backtest/`；參考資料的讀法（商品與交易時段的檢查、日曆、到期規則、換月排程）在 `tests/common/`。

**`verify_futures.py` 守不到的**：基準策略 DualThrust 只用市價單、只做 1 口，帳上同時最多一批。所以限價、觸價的撮合分支，
以及多批時的 FIFO 與費用攤分，`verify_futures.py` 完全照不到 —— 改壞了它照樣回報「完全一致」。單元測試補的不是重複覆蓋，
是真實對帳照不到的盲區。

⚠️ bar 與 tick 的一致性（用 `ticks_in` 重算每根 m1 的 OHLCV、比對 CSV）只做過一次性的全量實測（0 根不一致），
回歸測試只驗少數幾根。
