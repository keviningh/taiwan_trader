"""
一個商品的**歷史價格資料**：依 `period` 決定從哪裡讀 —— 分鐘線／日線讀 bar 檔
（`bars.py`），tick 讀封存（`ticks.py`）。這一層負責「整理」，兩個 archive 只負責讀原始資料。

跟 `core/instrument.py` 分開是因為兩者命運不同 —— 實盤時「商品是什麼」一個字都不用改，
「價格從哪來」則整個換掉（券商推播、沒有未來、不能隨機存取）。所以實盤那一側會是另一個
類別（`LiveFeed` 之類），**不假裝跟這裡同介面**；共用的是 `Instrument` 與 `Bar`/`Tick`
的型別，不是資料來源本身。

**邊界**：只讀不寫、不做彙總。彙總是純函式（`list[Bar]` × 目標 Period -> `list[Bar]`，
不需要檔案也不需要 Instrument，因為 `Bar.trading_date` 已經帶在身上），之後獨立一個模組
—— 離線與實盤共用，而「何時可以交給策略」（無前視）是引擎的事。見 TODO [2.3] 階段二。

`Bar` / `Tick` / `Period` 定義在 `model/market.py`：**型別是共用詞彙，來源才是會換的
東西**。放在所有來源都相依的那一層，來源之間才不會互相相依（否則 `LiveFeed` 得 import
這個歷史模組才拿得到 `Tick`，方向就反了）。
"""

from collections.abc import Iterator
from datetime import date

from core.instrument import Instrument
from core.market.bars import BarArchive
from core.market.ticks import TickArchive
from model.market import Bar, Period, Tick


class MarketHistory:
    """
    一個商品在某個週期下的歷史資料，例如
    `MarketHistory(Instrument("TAIFEX", "TX", contract="HOT"), period="m1")`。

    | `period` | 必要的來源 | 找不到 |
    |---|---|---|
    | 分鐘線／日線 | bar 檔 | 建構時報錯 |
    | `tick` | tick 封存 | 建構時報錯 |

    分鐘線／日線也能查 tick（`ticks_in`），但那是**輔助**：用到才讀，沒有就回 None ——
    股票沒有 tick 封存、期貨也有缺天，那都不是錯。
    """

    def __init__(self, instrument: Instrument, *, period: str) -> None:
        self._instrument = instrument
        self.period = Period.parse(period)
        self._ticks = TickArchive(instrument)
        if (
            instrument.is_continuous
            and not instrument.is_adjusted
            and self.period.kind != "tick"
        ):
            raise ValueError(
                f"{instrument.code} 只從 tick 讀：RAW 的 bar 檔是 market_updater 為了算 HOT 留的中間產物"
            )
        if self.period.kind == "tick":
            if not self._ticks.has_any():
                raise FileNotFoundError(f"{instrument.code} 沒有任何 tick 封存")
            self._bars = None
        else:
            self._bars = BarArchive(instrument, self.period)

    @property
    def instrument(self) -> Instrument:
        return self._instrument

    def __repr__(self) -> str:
        return f"MarketHistory({self._instrument.code} {self.period.label})"

    # ---------------------------------------------------------------- 串流

    def stream(self, since: date | None = None) -> Iterator[Bar | Tick]:
        """
        依時間順序交出基礎週期的資料 —— 引擎只走訪這個，不管底下是 bar 檔還是 tick 封存。`since` 是從哪個
        交易日開始交（引擎的暖身起點）：tick 更早的日子連檔都不打開；None 是從頭。

        HOT 的 tick 在這裡乘上當天係數（`round(RAW × 係數, 2)`，跟 bar 檔的算法一樣），迴圈只看到
        一種座標系；RAW 不乘，就是當天那個合約的成交價。一次讀一個交易日，記憶體裡只有一天；照交易日的順序接起來時間就是對的
        （交易日 D 從前一天 15:00 的夜盤開始）。
        """
        if self._bars is not None:
            for bar in self._bars.bars:
                if since is None or bar.trading_date >= since:
                    yield bar
            return

        inst = self._instrument
        for td in self._ticks.trading_dates():
            if since is not None and td < since:
                continue
            factor = inst.factor_for(td) if inst.is_adjusted else 1.0
            for t in self._ticks.day(td):
                yield t._replace(price=round(t.price * factor, 2))

    # ---------------------------------------------------------------- tick

    def ticks_in(self, bar: Bar) -> list[Tick] | None:
        """
        一根 bar 涵蓋的成交，價格是 **RAW**。**沒有那天的封存就回 `None`。**
        區間是 **[bar.dt, bar.end_dt)**，但**該節最後一根的右端是閉的** —— 見下方。
        `None` 與空 list 是兩件事：
        前者是「這個交易日沒有封存」，後者是真的收到空 list 代表 bar 與封存不同源。
        """
        # 收盤那一刻屬於該節最後一根（`bar_builder` 就是這樣併的），所以右端要閉 ——
        # 否則那根的 OHLC 含了 13:45:00 的成交，這裡卻取不到，bar 跟自己的 tick 對不起來。
        section = self._instrument.section_at(bar.end_dt)
        return self._ticks.between(
            bar.trading_date,
            bar.dt,
            bar.end_dt,
            include_end=section is not None and bar.end_dt == section.close,
        )
