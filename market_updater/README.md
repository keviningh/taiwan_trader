# market_updater

從證交所、櫃買中心、期交所抓資料，放進根目錄的 `storage/`。回測要的行情都從這裡來。

## 跑

第一次先在專案的根目錄安裝：

```bash
pip install -e ".[wt]"
```

```bash
python market_updater/update_taiwan.py
```

只補缺的，隨時可以重跑。第一次要從 2021 年抓起，會比較久。

**至少一個月跑一次。** 期交所只留最近約 30 個交易日的逐筆，超過就抓不到了。逐筆也沒有別的地方可以重建，`storage/bin/ticks/` 要自己備份。

## 要抓什麼

改 [update_taiwan.py](update_taiwan.py) 最上面的清單：

| 參數 | 填什麼 |
|---|---|
| `STOCKS` | 股票、ETF，例如 `"TWSE.2330"`、`"TPEX.3374"`、`"TWSE.0050"`。上市是 `TWSE`，上櫃是 `TPEX` |
| `FUTURES` | 期貨商品，例如 `"TX"`。`products.json` 裡已經有 `TX`、`MTX`、`TMF` |
| `TICK_MONTHS` | 每天存幾個月份的期貨，`2` 是近月和下個月 |

其他的不用改。要加 `products.json` 沒有的期貨，先在那裡寫好規格，並在 `fee_plans.json` 加上手續費。

## 抓到什麼

| 資料 | 從哪天開始 | 回測時的代號 |
|---|---|---|
| 股票日線 | 2021 年 | `TWSE.STK.2330`，ETF 是 `TWSE.ETF.0050` |
| 期貨逐筆、1 分 K | 第一次跑的前 30 個交易日左右 | `TAIFEX.TX.202611` |

也會更新日曆、換月表和股票名冊，在 `storage/reference/`，這些有進 git。

結束時看一下有沒有 `ERROR`。大多是網站暫時連不上，重跑就會補上。

每種資料怎麼抓、檔案的格式、手寫的設定、現在抓不到什麼，見 [docs/market_updater.md](../docs/market_updater.md)。
