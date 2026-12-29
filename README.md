# taiwan_trader

**English summary.** A backtesting engine for Taiwan index futures (TAIFEX TX) and stocks, written from scratch:
the market data pipeline, order management, a simulated broker and exchange, a risk layer and the accounting.
Every execution assumption is decided explicitly and written down, and the engine is reconciled trade by trade
against [WonderTrader](https://github.com/wondertrader/wondertrader).

- **Layered execution**: strategy → declarative OMS → risk → simulated broker → simulated exchange, with latency,
  cancel/fill races and cancel-before-new.
- **Reconciled against WonderTrader**: 13,602 futures trades and 36 stock trades match on signals, fill prices,
  gross P&L per trade and daily realized/unrealized P&L; the reconciliation scripts exit non-zero on any mismatch.
- **Risk layer**: flat before close, margin, daily loss limit, halting.
- **One loop for ticks and bars**; back-adjusted (HOT) and real-price (RAW) continuous contracts; trading ranges by
  trading day, reading only the data the strategy needs to warm up.
- **Design documents for every decision**, including what the engine deliberately does not simulate.

The documentation below and in the code is in Traditional Chinese.

---

## 這是什麼

處理台指期（TAIFEX）與台股（TWSE / TPEX）的回測專案，三個部分：

- **`backtest/`：自己寫的回測引擎**。目的不是功能完整，而是把每一個成交假設自己決定一次、寫清楚理由與代價，
  再跟 WonderTrader 比對，找出套件替我們做了哪些原本不知道的決定。不再加功能，作為新引擎 `engine/` 的參考答案。
- **`market_updater/`：每日資料更新**。從證交所、櫃買中心、期交所抓參考資料與行情，建 1 分 K 與連續合約。
- **`backtest_wt/`：WonderTrader 那一側**。同樣的策略在 WT 上跑一次，當作對帳的基準。

## 引擎的特點

- **宣告式 OMS、照「誰做的」分層**：策略每根 bar 宣告現在想要的單，OMS 跟在外的單比對出新單、改單、撤單；
  風控只判斷、OMS 動手；券商扣著條件單與預約單；交易所撮合、套用盤別與滑價。延遲、撤單途中先成交的競態、
  先撤後送都模擬得到。
- **跟 WonderTrader 逐筆對帳**：期貨 13,602 筆、股票 36 筆，訊號、成交價、逐筆毛損益、逐日已實現與未實現損益四個階段
  全部一致；費用的口徑差異列出來並說明差在哪。任何一個階段有差，對帳腳本就以非零結束，可以當回歸檢查。
- **風控層**：收盤前平倉、保證金（風險指標低了只准減倉、再低就平倉）、單日虧損上限、停機。
- **tick 與 bar 走同一個迴圈**：決策時間由時鐘決定，不偷看還沒處理的資料；bar 模式有悲觀的撮合規則，
  tick 模式逐筆撮合。
- **連續合約兩種**：HOT（回頭復權，給長期策略）、RAW（每天用當天的合約、實際價格，給日內策略）。
- **交易區間用交易日**：夜盤屬於隔天的交易日、結算日提早收盤、颱風停市都照日曆；資料只從暖身需要的那天開始讀。
- **每個決定都有設計文件**：結論、為什麼、代價，包括「本引擎不模擬的事」。見 [backtest/Design/](backtest/Design/README.md)。

## 架構

```
market_updater ──> storage/（參考資料、1 分 K、tick）
                       │
                       ▼
               MarketHistory.stream()          bar 或 tick，照時間順序
                       │
         時鐘、MarketData（多週期彙總）──> Strategy.decide()    宣告想要的單
                                               │
                         OrderManager          比對在外的單；套用風控的限制與事前檢查
                                               │
                         SimBroker             條件單、預約單、延遲
                                               │
                         SimExchange           撮合、滑價、盤別
                                               │
                         Account               FIFO 記帳、手續費與稅
```

## 怎麼跑

### 環境

實測環境是 Linux、Python 3.12，裝在一個獨立的 venv（作者的叫 `wonder-env`）。

tick 存成 WonderTrader 的 `.dsb` 格式（壓縮的二進位檔），讀寫都要 WonderTrader 的 Python 版
[wtpy](https://github.com/wondertrader/wtpy)：`market_updater` 寫 tick、回測引擎讀 tick、`backtest_wt` 跑 WT 都用到它。
實測是從原始碼裝 0.9.10（commit `c386cc0`）；wtpy 的 repo 附了編好的 Linux 函式庫，WonderTrader 本體
（[C++](https://github.com/wondertrader/wondertrader)）不用另外編譯。

```
python3.12 -m venv ~/python-envs/wonder-env
source ~/python-envs/wonder-env/bin/activate

git clone https://github.com/wondertrader/wtpy.git
pip install -e wtpy                               # 讀寫 tick、market_updater、backtest_wt
pip install requests matplotlib numpy pytest hypothesis
pip install -e .                                  # 在這個專案的根目錄執行；新引擎 engine/ 才需要
```

只跑 1 分 K 的回測與測試可以不裝 wtpy：引擎要讀 tick 時才 import 它。

### 執行

- **測試**：`python -m pytest`。剛 clone 下來沒有行情資料時，需要資料的測試會略過（skipped），不算失敗。
- **抓資料**：`python market_updater/update_taiwan.py`，會建出 `storage/csv/`、`storage/bin/`。⚠️ 期交所只保留最近
  約 30 個交易日的 tick，所以新抓只拿得到最近這一段。
- **回測**：先跑過抓資料（沒跑過會報錯），再跑 `python backtest/run_futures.py`（期貨）、`backtest/run_stock.py`（股票）。商品、週期、交易日區間、
  執行假設、風控規則與策略都在檔案開頭設定；結果畫成一張摘要圖，交易明細寫成 csv。
- **對帳**：先跑 WT 那側 `python backtest_wt/bt_futures.py`，再跑 `python backtest/verify_futures.py`（股票是
  `bt_stock.py` / `verify_stock.py`）。重建 csv 之後，要先清掉 WT 的快取 `storage/his/` 再跑 WT。
  - ⚠️ **期貨的對帳區間寫死在兩個檔案裡，要改成自己資料有的日子**：新抓的 tick 只有最近約 30 個交易日，原本的
    2026-07-06 ~ 09-30 不會在裡面。兩邊要對到同一段：

    | 檔案 | 寫法 | 例：交易日 2026-07-06 ~ 09-30 |
    |---|---|---|
    | `backtest/verify_futures.py` | `START`、`END` 寫交易日 | `date(2026, 7, 6)`、`date(2026, 9, 30)` |
    | `backtest_wt/bt_futures.py` | `configBacktest(起點, 終點)`，寫成 `年月日時分` | `202607031500`、`202609301345` |

    WT 的起點是第一個交易日的夜盤開盤（前一個交易日 15:00）；終點是最後一天的 13:45。起點之前至少要留一個交易日的資料給兩邊暖身。股票的日線從 2021 年起都抓得到，不用改。

## 資料

`storage/reference/`（商品規格、交易時段、日曆、換月排程、標的名冊）進 git；行情資料與日曆核對到哪天不進：

| 位置 | 內容 | 不見了怎麼辦 |
|---|---|---|
| `storage/csv/` | 股票日線、期貨每個合約的 1 分 K、連續合約 HOT | 重抓股票、從 tick 重建 |
| `storage/bin/ticks/` | 期貨 tick | **只有這份重建不了**：另外備份在私人 repo `taiwan_trader_ticks` |
| `storage/his/` | WonderTrader 的快取 | 從 csv 重建 |
| `storage/reference/calendar_confirmed.json` | 日曆核對到哪天 | 跑抓資料會從 2021 年重新核對 |

資料管線的設計（參考資料不從行情反推、tick 缺的才抓、1 分 K 只建到日曆核對過的那天）見
[market_updater/README.md](market_updater/README.md)。

## 目錄結構

```
backtest/          自己寫的回測引擎
  core/            引擎、帳戶、商品、OMS 與風控（execution/）、市場資料（market/）、模擬券商與交易所（sim/）
  model/           策略與平台共用的型別：K 線、tick、委託
  strategies/      策略
  analysis/        績效指標、報表、交易明細、對帳比較
  Design/          設計文件
  run_*.py         回測進入點；verify_*.py 跟 WT 對帳
backtest_wt/       WonderTrader 那一側：進入點、設定產生器、策略
market_updater/    每日資料更新，進入點 update_taiwan.py
common/            參考資料的讀取與規則，三邊共用、只讀不寫
storage/           資料（只有 reference/ 進 git）
tests/             引擎與參考資料的測試
tools/             手動診斷用的小工具
```

## 策略

策略是用來檢驗引擎的，不是要證明能賺錢。

| 策略 | 用途 |
|---|---|
| `DualThrust` | 期貨對帳的基準，翻譯自 WT 版，不改行為 |
| `MaCross` | 股票對帳的基準（日線均線交叉、只做多） |
| `DualThrustDay` / `DualThrustDayOCA` | 軌用日線、觸發用 m1；比較兩種進場方式 |
| `RBreaker` / `RBreakerScaled` | 日內策略，經典版與參數版 |
| `MaCrossIntraday` / `MaCrossVolume` | 日內均線交叉，比較時間 K 與量 K |

## 文件

- [backtest/Design/](backtest/Design/README.md)：現在的設計。委託與撮合、時間與資料、策略介面、記帳、對帳各一份，
  加上決策索引與測試對照
- [market_updater/README.md](market_updater/README.md)：資料管線
- [TODO.md](TODO.md)：待辦與優先序
- [CHANGELOG.md](CHANGELOG.md)：改動紀錄
