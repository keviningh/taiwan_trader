# taiwan_trader

以 [WonderTrader](https://github.com/wondertrader/wondertrader) 為交易/回測引擎，處理台股（TWSE/TPEX）與台指期貨（TAIFEX）行情資料的更新、回測與量化策略專案。

## 目錄結構

```
common/         參考資料的讀取與規則（商品設定、日曆、換月排程），market_updater、backtest、backtest_wt 共用；只讀不寫
market_updater/  每日資料更新：從證交所、櫃買中心、期交所抓參考資料與行情資料，寫進 storage/
  update_taiwan.py  唯一進入點：追蹤清單（要下載哪些行情）寫在這裡
  sources/        外部來源：連線、節流、解析（一個網站一個）
  reference/      參考資料的更新：日曆、換月排程、標的名冊；期貨合約規則（商品設定讀 common/）
  market/         行情資料：股票日線、期貨 tick；從 tick 建 1 分 K 與連續合約
  storage/        行情資料的讀寫：位置、檔名、格式（Storage、WtDsb）
storage/        資料落地位置：reference/（參考資料，進版控）、csv/（bar）、bin/ticks/（tick，另外備份）、his/（WT 的快取）
backtest_wt/    WonderTrader 側的回測：進入點、設定檔與 CTA 策略
  common/       wt_config.py 從 storage/reference/ 產生的 WT 設定（不進版控、不要手改）
  strategies/   CTA 策略實作（DualThrust、RBreaker）
tools/          手動診斷用的小工具
```

## market_updater — 每日資料更新

進入點是 `market_updater/update_taiwan.py`，照依賴順序跑：日曆 → 換月排程、標的名冊 → 股票日線、期貨 tick
→ 1 分 K → 連續合約。分層、格式與取捨見 [market_updater/README.md](market_updater/README.md)。

- **參考資料不從行情反推**：日曆比對證交所的實際交易日、換月照合約規則用結算價、期貨合約名冊由規則產生。
- **期貨 tick 缺的才抓**：最近 30 個交易日 × 規則決定的月份（近月與下個月），中間漏掉的下次跑會補上。
- **1 分 K 只建到日曆核對過的那天**：還沒確認的臨時停市（颱風）不會被當成缺資料。
- **手寫的只有兩份**：`storage/reference/products.json`（商品、交易時段、稅）與 `brokers.json`（券商的手續費）。

## storage/ 為什麼不進版控，以及 tick 的備份

`storage/` 只有 `reference/` 進這個 repo（手寫的設定與程式產生的參考資料，都很小）；其他是資料、會持續成長，
不進版控（見 `.gitignore`）。其中只有**期貨 tick**
重新產生不了：期交所只留最近約 30 個交易日，所以另外備份在 [taiwan_trader_ticks](https://github.com/keviningh/taiwan_trader_ticks)，
那是唯一的一份。股票日線可以重抓，RAW/HOT bar 與 WonderTrader 的 `.dsb` 快取可以從 tick 重建。

- 新的電腦還原：`git clone git@github.com:keviningh/taiwan_trader_ticks.git storage/bin/ticks`
- 每天更新完：在 `storage/bin/ticks/` 裡 `git add . && git commit -m "ticks $(date +%F)" && git push`

tick 備份是獨立的 repo，不是這個 repo 的 submodule：tick 只會一直往後增加，不需要「程式的某個版本對應到資料的
某個版本」，綁成 submodule 反而每天都要在這裡多一個更新指標的 commit。

## backtest / strategies

`backtest_wt/bt_futures.py` / `bt_stock.py` 是回測進入點（期貨 / 股票），讀取 `backtest_wt/configbt.yaml`，載入 `backtest_wt/strategies/` 底下的 CTA 策略（`DualThrust`、`RBreaker`、`MaCross`）對 `storage/` 裡的資料做回測，並輸出績效分析到 `backtest_wt/outputs_bt/`。

## tools

`tools/inspect_dsb.py`：手動把單一 `.dsb`（tick 或 bar）檔案轉存成 csv，方便肉眼檢查內容，不屬於每日更新 pipeline 的一部分。
