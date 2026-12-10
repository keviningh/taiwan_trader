"""
把細週期的 bar 逐根累積成粗週期的 bar。

**為什麼是「逐根餵」而不是「一次算完再過濾」**：前者讓前視在**結構上不可能** ——
這個物件從來沒見過未來的資料，所以也漏不出去。後者的防線是「交付時記得濾掉未完成
的那根」，而那是每次都要做對的動作；實測「提前拿到當日日線」會在 82.6% 的時點洩漏
未來高低點，中位數 497 點（約 99,376 元/口），而且**不會報錯**。

同一個理由讓它在實盤可以原封不動用：算的時機跟資料到達的時機一致，離線只是資料到
得比較快而已。

**只對外給收完的 bar。** 進行中那根是內部狀態，沒有存取管道。

---

**bar 的時間戳是那一段的「起點」**，不是終點：`10:00` 這根涵蓋
`[10:00:00, 10:01:00)`。已用 tick 驗證（2026-07-09 10:00 那根，404 筆的首/尾/高/低
全部吻合；終點慣例對不上）。所以 m1 -> m5 的視窗是 `[10:00, 10:05)`，含
`10:00 10:01 10:02 10:03 10:04` 五根，而 `10:05` 是**下一根 m5** 的第一根。

---

兩個彙總器刻意**不做共用協定**，只共用 `_Accumulator`。因為四個變異點裡有一個是
時間專屬的：

| | `TimeAggregator` | `VolumeAggregator` |
|---|---|---|
| 何時收 | 時鐘到視窗終點 | 累積量 >= 門檻 |
| 時間戳怎麼定 | 視窗起點（從時鐘算；日線是第一根所在的分鐘） | 第一根的時間 |
| **缺口偵測** | **有**（來了屬於別的桶的，代表前一個少收資料） | **沒有這個概念** |
| 輸入 | `Bar` | `Tick` + 呼叫端給的交易日 |

任何共用協定裡的 `bucket()`，量別版本都只能回 `None` —— 那是退化實作，通常代表抽象
切錯了。兩個類別各自持有 `_Accumulator` 沒有這個問題。

兩者共有的只有一條：**粗 bar 不可跨交易日**（決策 #10）。時間版把交易日放進桶鍵，
量別版在交易日換掉時強制收。

⚠️ **成交量門檻不是「週期」**，所以它是 `VolumeAggregator` 的參數而不是 `Period` 的
第四類 —— 見 `Period` 的 docstring。`Period` 的 `tick` 是另一回事：那是顆粒度序列上
的真實一點（tick -> m1 -> m5 -> d），用來判斷彙總方向合不合法。
"""

from collections.abc import Callable
from datetime import date, datetime, time, timedelta

from core.instrument import Section
from model.market import Bar, Period, Tick, tick_as_bar


class _Accumulator:
    """
    OHLCV 的累積。兩種彙總器共用的那一小塊 —— 差異全在「何時收」與「時間戳怎麼定」，
    併法本身是一樣的。
    """

    def __init__(self) -> None:
        self.active = False
        self.dt: datetime | None = None  # 由呼叫端決定（視窗起點 or 第一根的時間）
        self.end_dt: datetime | None = None  # 同上（視窗終點 or 最後一筆的時間）
        self.trading_date = None
        self.open = self.high = self.low = self.close = 0.0
        self.volume = 0.0
        self.count = 0  # 併進來幾根 —— 量別彙總的門檻之一

    def begin(self, bar: Bar, dt: datetime, end_dt: datetime) -> None:
        self.active = True
        self.dt = dt
        self.end_dt = end_dt
        self.trading_date = bar.trading_date
        self.open = bar.open
        self.high = bar.high
        self.low = bar.low
        self.close = bar.close
        self.volume = bar.volume
        self.count = 1

    def add(self, bar: Bar) -> None:
        self.high = max(self.high, bar.high)
        self.low = min(self.low, bar.low)
        self.close = bar.close
        self.volume += bar.volume
        self.count += 1

    def take(self) -> Bar:
        """收成一根 Bar 並清空。"""
        bar = Bar(
            trading_date=self.trading_date,
            dt=self.dt,
            end_dt=self.end_dt,
            open=self.open,
            high=self.high,
            low=self.low,
            close=self.close,
            volume=self.volume,
        )
        self.active = False
        return bar


class TimeAggregator:
    """
    把 `base` 週期的 bar 累積成 `target` 週期（兩者都是時間週期）。
    餵進來的 bar 必須**時間遞增**。

    ⚠️ 採用**時鐘對齊**，理由有二：
      1. 實盤的 feed 是按時鐘發 bar 的，對齊之後離線與實盤才是同一件事
      2. `ticks_in(bar)` 用 `[bar.dt, bar.dt + period)` 取 tick，只有時鐘對齊才對得上

    交易時段由呼叫端給兩個函式（`Instrument.section_at` / `day_end`），彙總器本身跟商品無關：
    - `section_at(dt)`：`dt` 在哪一節（收盤那一刻也算）。收盤那一刻的資料算進該節最後一分鐘，跟上游
      `bar_builder` 的合併一樣（決策 #20）—— 否則從 tick 合成時會多出一根只有收盤那幾口的假 bar，跟 CSV
      的 m1 對不上（CSV 的 bar 已經合併過，對它是空操作）；視窗也截在那一節的收盤。
    - `day_end(交易日)`：那個交易日在幾點結束，日線收在這裡。
    兩個都照那一天實際的時段回答（結算日日盤 13:30 收），不是每天固定的收盤時刻。
    """

    def __init__(
        self,
        base: Period,
        target: Period,
        count: int,
        *,
        section_at: Callable[[datetime], Section | None],
        day_end: Callable[[date], datetime],
    ) -> None:
        if not base.can_aggregate_to(target):
            raise ValueError(f"{base.label} 彙總不出 {target.label}（彙總只能往粗走）")
        if count <= 0:
            raise ValueError(f"count 要是正數，收到 {count}")
        self.base = base
        self.target = target
        self.count = count
        self._section_at = section_at
        self._day_end = day_end
        self._acc = _Accumulator()
        self._key = None  # 進行中那根的桶鍵；None 代表沒有進行中的
        self._bars: list[Bar] = []

    @property
    def completed(self) -> list[Bar]:
        """
        已經收完的粗 bar，時間遞增、最多 `count` 根。進行中那根不在裡面。
        ⚠️ 回傳的是內部 list 本身，**約定唯讀** —— 就地改會弄壞彙總器且不報錯（決策 #24）。
        """
        return self._bars

    @property
    def full(self) -> bool:
        """視窗滿了沒，也就是暖身門檻。「我滿了沒」是自己的知識，消費端不該重算。"""
        return len(self._bars) == self.count

    @property
    def deadline(self) -> datetime | None:
        """進行中那根的終點；沒有進行中的是 None。時間過了它，`advance` 就收。"""
        return self._acc.end_dt if self._key is not None else None

    def advance(self, now: datetime) -> bool:
        """
        時間走到 `now`、沒有新資料：進行中那根到了終點就收 —— 跟實盤的彙總器看時鐘一樣，
        不必等下一筆。回傳有沒有收。
        """
        if self._key is None or self._acc.end_dt > now:
            return False
        self._flush()
        self._key = None
        return True

    def push(self, item: Bar | Tick) -> bool:
        """
        餵一根 base 週期的 bar。收掉一根粗 bar 有**三條路**，都不需要未來資訊：
          1. **當場收**：這根的結束時間剛好等於視窗結束 —— 視窗填滿了。
          2. **時間到**：`advance`，由外面的時鐘觸發（tick base、缺資料、日線）。
          3. **退路**：來了一根屬於新桶的 —— 沒有人呼叫 `advance` 時的保險。

        回傳「這次有沒有收掉至少一根」。
        """
        bar = _as_bar(item)
        section = self._section_at(bar.dt)
        if (
            section is not None and bar.dt == section.close
        ):  # 收盤那一刻併進該節最後一分鐘
            bar = bar._replace(dt=bar.dt - timedelta(minutes=1), end_dt=bar.dt)

        closed = False
        key = self._bucket(bar)
        if key != self._key:
            if self._key is not None:
                self._flush()
                closed = True
            start = self._window_start(bar)
            self._acc.begin(bar, start, self._window_end(bar, start))
            self._key = key
        else:
            self._acc.add(bar)

        if self._window_is_full(bar):
            self._flush()
            self._key = None
            closed = True
        return closed

    # ---------------------------------------------------------------- 內部

    def _bucket(self, bar: Bar):
        """
        這根屬於哪個粗週期。**交易日一定在鍵裡面** —— 粗 bar 不可以跨交易日
        """
        if self.target.minutes is None:
            return (bar.trading_date,)
        return (bar.trading_date, _minutes(bar.dt) // self.target.minutes)

    def _window_is_full(self, bar: Bar) -> bool:
        """
        這根有沒有把視窗填滿 —— 也就是它的**結束時間**是不是視窗的結束時間。
        **日線一律回 False**
        """
        # `minutes is None` 而不是「是不是日線」—— 它連 tick 底料一起涵蓋，
        # 那同樣沒有長度、同樣只能走退路。
        if self.target.minutes is None or self.base.minutes is None:
            return False
        return bar.end_dt == self._acc.end_dt

    def _window_start(self, bar: Bar) -> datetime:
        """
        粗 bar 的時間戳用**視窗起點**而不是第一根的時間。有缺口時兩者不同（視窗是
        10:00-10:05 但第一根可能是 10:02），而 `ticks_in` 靠 `bar.dt` 取區間。

        日線是**第一根所在的那一分鐘**，跟 market_updater 的 `aggregate` 一樣 ——
        台指期是前一個營業日 15:00 的夜盤，不是交易日當天。
        """
        if self.target.minutes is None:
            return bar.dt.replace(second=0, microsecond=0)
        floored = _minutes(bar.dt) // self.target.minutes
        return datetime.combine(bar.dt.date(), time()) + timedelta(
            minutes=floored * self.target.minutes
        )

    def _window_end(self, bar: Bar, start: datetime) -> datetime:
        """
        視窗終點，但**截在收盤**：時鐘對齊的視窗可能跨過收盤（m60 的 13:00 那根），
        資料在 13:45 就完整了。截在視窗第一根 bar 所在那一節的收盤 —— 用 bar 不用視窗起點，起點可能
        還沒開盤（m60 的 08:00）。日線收在交易日結束的時刻（`day_end`）。
        """
        if self.target.minutes is None:
            return self._day_end(bar.trading_date)

        end = start + timedelta(minutes=self.target.minutes)
        section = self._section_at(bar.dt)
        return min(end, section.close) if section is not None else end

    def _flush(self) -> None:
        self._bars.append(self._acc.take())
        if len(self._bars) > self.count:
            del self._bars[0]


def _as_bar(item: Bar | Tick) -> Bar:
    """時間彙總的輸入正規化 —— Bar 原樣回傳，Tick 轉成退化的 Bar。"""
    return item if isinstance(item, Bar) else tick_as_bar(item)


def _minutes(dt: datetime) -> int:
    """這個時間點距離當天午夜幾分鐘。分桶與視窗計算都以它為單位。"""
    return dt.hour * 60 + dt.minute


class VolumeAggregator:
    """
    每累積 `threshold` 口收一根。**吃 tick**，餵進來的必須時間遞增。

    `trading_date` 由呼叫端給 —— `Tick` 不帶它，而這裡需要它才守得住「粗 bar 不可跨
    交易日」。算法在 `Instrument.trading_date`。

    ⚠️ 聚出來的是 **RAW 價**（`Tick` 未復權），跟 `MarketHistory.bars` 的 HOT 價不可
    混用，要先乘 `Instrument.factor_for(trading_date)`。
    """

    def __init__(self, threshold: float, count: int) -> None:
        if threshold <= 0:
            raise ValueError(f"門檻要是正數，收到 {threshold}")
        if count <= 0:
            raise ValueError(f"count 要是正數，收到 {count}")
        self.threshold = threshold
        self.count = count
        self._acc = _Accumulator()
        self._bars: list[Bar] = []

    @property
    def completed(self) -> list[Bar]:
        """
        已經收完的量別 bar，時間遞增、最多 `count` 根。進行中那根不在裡面。

        ⚠️ 回傳的是內部 list 本身，**約定唯讀** —— 就地改會弄壞彙總器且不報錯（決策 #24）。
        """
        return self._bars

    @property
    def full(self) -> bool:
        """視窗滿了沒，也就是暖身門檻。「我滿了沒」是自己的知識，消費端不該重算。"""
        return len(self._bars) == self.count

    @property
    def deadline(self) -> None:
        """量別 bar 沒有時間終點，時鐘收不了它。"""
        return None

    def advance(self, now: datetime) -> bool:
        return False

    def push(self, tick: Tick) -> bool:
        """
        收掉一根有**兩條路**，都不需要未來資訊：
          1. **到量**：累積量 >= 門檻。**不切單** —— 跨過門檻的那一筆整筆算進去，所以
             `volume` 只會 >= 門檻。切的話等於捏造沒發生過的成交，`count` 也不再是
             真實筆數。
          2. **換交易日**：強制收（決策 #10）。所以每個交易日至多一根低於門檻的。

        回傳值同 `TimeAggregator.push`。
        """
        bar = tick_as_bar(tick)
        closed = False
        if self._acc.active and tick.trading_date != self._acc.trading_date:
            self._flush()
            closed = True

        if self._acc.active:
            self._acc.add(bar)
            self._acc.end_dt = bar.end_dt  # 終點跟著最後一筆走
        else:
            self._acc.begin(
                bar, bar.dt, bar.end_dt
            )  # 時間戳是第一筆的時間，沒有時鐘可以對齊

        if self._acc.volume >= self.threshold:
            self._flush()
            closed = True
        return closed

    def _flush(self) -> None:
        self._bars.append(self._acc.take())
        if len(self._bars) > self.count:
            del self._bars[0]
