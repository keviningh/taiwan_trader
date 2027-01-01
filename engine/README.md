# engine

事件驅動的回測引擎，跑台灣的期貨和股票。它是一個套件：不認得任何一支策略，也不知道資料放在哪，都由使用的人給。

**只是要跑策略的話，用 [trading/](../trading/README.md) 就好**，那裡已經把合約、費用、風控、換月接好了。這份講的是直接用引擎。

## 安裝

在專案的根目錄：

```bash
pip install -e .
```

需要 Python 3.12 以上。跑 K 棒不用其他套件，要讀逐筆才裝 `pip install -e ".[wt]"`。裝好後在哪裡都能 import，改了程式馬上生效，不用重裝。

## 跑一次回測

收盤價在 60 分鐘均線上面就做多，跌到下面就平倉。在專案的根目錄執行：

```python
from datetime import date, timedelta
from pathlib import Path

from engine import (
    AccountConfig, BacktestConfig, BarReader, FeePlans, HistoryLoader, Instrument,
    MarketOrder, MaxPosition, ProductCatalog, Side, Strategy, TimeBars, TradingCalendar,
    build_backtest,
)


class AboveAverage(Strategy):
    def __init__(self):
        self.inputs = {"m1": TimeBars("m1", count=60)}  # 要哪些資料
        self.main = "m1"  # 哪一個收完時問策略

    def decide(self, market, account):
        closes = [bar.close for bar in market.series("m1")]
        above = closes[-1] > sum(closes) / len(closes)
        if above and account.position == 0:
            return [MarketOrder(Side.BUY, 1, tag="above")]
        if not above and account.position > 0:
            return [MarketOrder(Side.SELL, 1, tag="below")]
        return []


storage = Path("storage")
reference = storage / "reference"
spec = ProductCatalog.load(reference).get("TAIFEX", "TX")
calendar = TradingCalendar.load(reference, spec.calendar_name)

engine = build_backtest(
    instrument=Instrument("TAIFEX.TX.202611", spec, calendar),
    account=AccountConfig(
        initial_capital=2_000_000,
        fees=FeePlans.load(reference).fees("TW_RETAIL", spec),
    ),
    strategy=AboveAverage(),
    risk_rules=[MaxPosition(max_position=1)],
    backtest=BacktestConfig(
        reader=BarReader(storage / "csv", "m1"),
        history=HistoryLoader(storage),
        first_day=date(2026, 11, 2),
        last_day=date(2026, 11, 6),
        slippage_ticks=1,
        latency=timedelta(0),
    ),
    output=None,  # 給一個新的資料夾，就會寫成檔案
)
result = engine.run()

print(len(result.round_trips), "round trips, cash", result.account.cash)
```

行情檔不在 repo 裡，要先用 `market_updater/` 抓。期交所只提供最近約 30 個交易日，所以例子裡的合約和日期，要換成你抓得到的。

## 要改什麼，看哪一份

| 想做的事 | 從 `engine` import | 說明 |
|---|---|---|
| 寫策略 | `Strategy`、`TimeBars`、`VolumeBars`、`Indicator` | [strategy.md](../docs/engine/strategy.md)、[market-data.md](../docs/engine/market-data.md) |
| 下別種單 | `LimitOrder`、`ConditionalOrder`、`ReservedOrder` | [strategy.md](../docs/engine/strategy.md) |
| 加風控、收盤前平倉 | `MaxPosition`、`MarginRule`、`FlatBeforeClose` 等 | [rules.md](../docs/engine/rules.md) |
| 改用逐筆、加延遲 | `TickReader`、`BacktestConfig` | [source.md](../docs/engine/source.md)、[gateway.md](../docs/engine/gateway.md) |
| 看寫出來的檔案 | | [records.md](../docs/engine/records.md) |

**只從 `engine` 這個入口 import**，不要寫 `from engine.client...`。裡面的檔案搬家，你的程式才不用改。

## 想改引擎

先看 [引擎總覽](../docs/engine/README.md)：架構圖、每個元件的文件、回測不模擬哪些事。
