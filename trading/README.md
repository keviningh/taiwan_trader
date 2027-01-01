# trading

策略放這裡，回測也從這裡跑。

## 跑一次回測

第一次先在專案的根目錄安裝引擎，並用 `market_updater/` 抓好行情：

```bash
pip install -e .
```

改 [run_backtest.py](run_backtest.py) 裡的參數，然後執行：

```bash
python trading/run_backtest.py
```

| 參數 | 填什麼 |
|---|---|
| `SYMBOL` | `TAIFEX.TX` 是每個合約接著跑，`TAIFEX.TX.202611` 是一個合約，`TWSE.STK.2330` 是一檔股票 |
| `first_day`、`last_day` | 交易日，例如 `date(2026, 11, 2)`。`None` 是有資料的全部。超出資料的部分不會跑，會印一行提醒 |
| `strategy` | 策略的代稱，見 [registry.py](strategies/registry.py) |
| `params` | 只寫這次要改的，例如 `{"slow": 120}` |
| `risk_plan` | 風控的代稱，見 [risk_plans.py](risk_plans.py)。期貨用 `future`，股票用 `stock` |
| `risk_params` | 只寫這次要改的，例如 `{"MaxPosition": {"max_position": 2}}` |
| `initial_capital` | 初始資金，元 |
| `fee_plan` | 手續費方案，見 `storage/reference/fee_plans.json` |
| `data` | 成交從哪讀：`m1`、`d` 是 K 棒，`tick` 是逐筆。逐筆要另外裝 `pip install -e ".[wt]"` |
| `slippage_ticks` | 市價單滑幾跳 |
| `latency` | 送單、回報各要多久。只有 `tick` 可以給，K 棒一定是 0 |

想在網頁上填參數、看結果，用 [ui/](../ui/README.md)，跑的是同一套。

## 看結果

跑完會印出績效，檔案在 `outputs/<策略>_<代號>_<時間>/`。有哪些檔案、指標怎麼算，見 [docs/trading.md](../docs/trading.md)。

## 加一支策略

1. 在 `strategies/` 開一個檔，照 [ma_cross_intraday.py](strategies/ma_cross_intraday.py) 改。
2. 在 [registry.py](strategies/registry.py) 加一行，取一個代稱，參數要寫齊：

   ```python
   "MaCrossIntraday": StrategyEntry(MaCrossIntraday, {"fast": 20, "slow": 60, "qty": 1}),
   ```

3. 把 `strategy` 改成那個代稱，執行。

要換交易規則，寫一個子類別換掉 `rules`，再取一個代稱。

策略怎麼寫、什麼時候會被問、停損要注意什麼，見 [strategy.md](../docs/engine/strategy.md)。
