# taiwan_trader

A backtesting engine for Taiwan index futures and stocks, written from scratch. It collects the market data, runs a strategy through its own order management, risk rules and simulated exchange, and shows the result in a local web page. Trades are checked one by one against [WonderTrader](https://github.com/wondertrader/wondertrader). The documentation is in Traditional Chinese.

---

台灣期貨和股票的回測。從抓資料、跑策略到看結果都在這裡，引擎是自己寫的。

策略、下單、風控跟「行情從哪來、單送去哪」是分開的，以後要接沙盤、實盤，同一支策略不用改。現在做好的是回測。

![回測結果的網頁：指標、權益和回撤](docs/images/ui-overview.png)

## 特點

- **不偷看未來**。看到一筆成交後做的決定，最快成交在下一筆。
- **成交的假設都寫出來**。哪些沒有模擬、會讓結果比實際好看多少，列在[不模擬的事](docs/engine/README.md#不模擬的事)。
- **跟 WonderTrader 逐筆對帳**。同一支策略兩邊各跑一次，22,523 趟來回裡 22,002 趟完全一樣，其他的都是已知的不同，沒有對不上的。見 [docs/reconcile.md](docs/reconcile.md)。
- **風控跟策略分開**。收盤前平倉、部位上限、保證金、單日虧損都是一條一條的規則，換策略不用重寫。
- **K 棒和逐筆跑同一套程式**，只差行情從哪個檔讀。

## 架構

![行情來源、Gateway、策略端怎麼接](docs/images/architecture.svg)

行情來源、Gateway、策略端彼此不認得，只透過匯流排傳訊息，所以可以單獨換掉。回測用歷史檔和模擬的 Gateway，實盤換成券商的。

每一塊怎麼運作，從 [docs/engine/README.md](docs/engine/README.md) 開始看。

## 安裝

需要 Python 3.12 以上，在 Linux 上測過。

```bash
git clone https://github.com/keviningh/taiwan_trader.git
cd taiwan_trader
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[wt,ui]"
```

這樣抓資料、回測、網頁都能用。只要其中一部分的話：

| 安裝 | 可以做什麼 |
|---|---|
| `pip install -e .` | 用 K 棒跑回測 |
| `pip install -e ".[wt]"` | 加上抓資料、逐筆回測、跟 WonderTrader 對帳 |
| `pip install -e ".[ui]"` | 加上網頁 |
| `pip install -e ".[dev]"` | 加上測試 |

## 使用

**1. 抓資料**

```bash
python market_updater/update_taiwan.py
```

會抓台指期，還有兩檔股票當例子（2330、3374），要抓什麼可以改，見 [market_updater/README.md](market_updater/README.md)。股票日線從 2021 年開始。**期貨只有最近約 30 個交易日**，因為期交所只留這麼久，要更長就得定期抓、自己累積。

**2. 跑回測**

```bash
python ui/run_backtest_ui.py
```

瀏覽器會自己打開，選策略、填參數，按「執行」。不想用網頁的話，改 [trading/run_backtest.py](trading/run_backtest.py) 裡的參數直接執行：

```bash
python trading/run_backtest.py
```

**3. 看結果**

網頁上看得到指標、K 線、每一趟交易，也能把好幾次放在一起比。檔案都在 `trading/outputs/`。

要寫自己的策略，見 [trading/README.md](trading/README.md)。

## 資料夾

| 資料夾 | 做什麼 | 怎麼用 | 怎麼設計 |
|---|---|---|---|
| `market_updater/` | 抓資料 | [README](market_updater/README.md) | [docs/market_updater.md](docs/market_updater.md) |
| `engine/` | 回測引擎 | [README](engine/README.md) | [docs/engine/](docs/engine/README.md) |
| `trading/` | 策略，和跑回測的入口 | [README](trading/README.md) | [docs/trading.md](docs/trading.md) |
| `ui/` | 回測的網頁 | [README](ui/README.md) | [docs/ui.md](docs/ui.md) |
| `reconcile/` | 跟 WonderTrader 對帳 | [README](reconcile/README.md) | [docs/reconcile.md](docs/reconcile.md) |
| `common/` | 日曆、商品規格、代號，大家共用 | | |
| `storage/` | 資料。只有 `reference/` 進 git | | [裡面有什麼](docs/market_updater.md#storage-裡有什麼) |
| `tests/` | 測試，資料夾跟程式的一樣。不用行情資料，也不連網 | | |
| `tools/` | `inspect_dsb.py`：把一個逐筆檔轉成 CSV 來看 | | |
| `backtest/`、`backtest_wt/` | 舊的回測引擎，**已退役**，接下來會刪掉 | | |

## 改程式之後

| 改了什麼 | 跑什麼 |
|---|---|
| 任何程式 | `python -m pytest`，大約 5 秒 |
| 撮合、委託、帳戶、結算 | 再跑 `python reconcile/run_reconcile.py`，大約 20 秒，最後要是 `PASSED` |

## 現在的狀態

回測做好了，沙盤和實盤還沒做。接下來要做什麼見 [TODO.md](TODO.md)。
