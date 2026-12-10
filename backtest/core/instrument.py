"""
一個商品的**身分與規格**：契約參數、交易時段、假日曆、換月復權係數。

**不含價格資料** —— bar 與 tick 由 `core/market/history.py` 提供。這樣切是因為兩者的
命運不同：實盤時「商品是什麼」一個字都不用改，「價格從哪來」則整個換掉（券商推播、
沒有未來、不能隨機存取）。把不需要換的那一半隔離出來，比假裝兩者可互換務實。

**為什麼需要這一層**：這些東西互相有約束 —— 復權係數要對應到 bar 的商品、HOT 的 bar
才需要係數。原本它們是散落的 `load_*` 呼叫，用位置參數塞進引擎建構子，**沒有任何東西
在檢查**：傳錯商品的係數程式照跑，安靜地給你錯的答案。

products.json 的商品條目本身就是入口 —— 它指向 `session`、`tax`、`calendar` 的鍵，而
`rollovers.json` / `brokers.json` / `storage/` 都以 `EXCHG.PRODUCT` 為鍵。這裡只是把連結走完。

市場資料的型別（`Bar` / `Tick` / `Period`）不在這裡，在 `model/market.py` —— 那是策略
與平台共用的詞彙，這裡是參考資料。
"""

from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import NamedTuple

from common.calendar import TradingCalendar
from common.contracts import ContractRules
from common.products import ProductCatalog
from common.rollover import RolloverSchedule

# 自己管自己要的路徑 —— 路徑屬於「誰要讀它」，不屬於一個全域設定檔。
PROJECT_ROOT = Path(__file__).resolve().parents[2]
REFERENCE_DIR = PROJECT_ROOT / "storage" / "reference"

# 照換月排程逐日換約的連續合約：HOT 回頭復權（價格乘係數），RAW 不復權（就是當天那個合約的成交價）
CONTINUOUS = ("HOT", "RAW")


class Section(NamedTuple):
    """
    某一天的某一節（例如 07-06 日盤 08:45–13:45）。委託只在送達時所在的那一節有效
    （期交所的 ROD，決策 #29）—— 單記的是它屬於哪一節，收不收、還能不能成交都問這一節。

    收盤那一刻有兩條不同的規則：成交還在（收盤價就是那一刻撮出來的，決策 #20），但已經
    不收請求（新單、撤單、改單都一樣）。所以分成 `accepts` 與 `is_live`。
    """

    name: str  # products.json 的節名字，例如 day、night
    open: datetime
    close: datetime

    def accepts(self, dt: datetime) -> bool:
        """`dt` 送到的請求（新單、撤單、改單）收不收：`[開盤, 收盤)`，收盤那一刻已經不收。"""
        return self.open <= dt < self.close

    def is_live(self, dt: datetime) -> bool:
        """這一節的單在 `dt` 還能不能成交。收盤那一刻還能，所以收盤也算。"""
        return dt <= self.close


class Session(NamedTuple):
    """
    一個商品的交易時段。`sections` 是實際的開收盤時間；
    跨夜的那段 `end < start`（期貨夜盤 15:00 -> 隔天 05:00）。

    `day_boundary` 是交易日在幾點換到下一天，**因商品而異** —— 期貨日夜盤是 15:00（夜盤開盤之後算隔天），
    股票是 00:00（交易日就是日曆日）。集合競價還沒模擬，不放。
    """

    name: str  # products.json 的時段表名，例如 TW_FUTURES
    day_boundary: time
    sections: tuple[tuple[str, time, time], ...]  # (節名字, 開盤, 收盤)

    def section_at(self, dt: datetime) -> Section | None:
        """
        `dt` 在哪一節（照時鐘找，不用知道交易日），區間 `[開盤, 收盤]`：收盤那一刻也算這一節（還有成交，決策 #20）。收不收請求問
        `Section.accepts`（收盤那一刻不收），掛著的單還能不能成交問 `Section.is_live`。不在任何一節裡回 None。
        節與節之間有空檔（products.json 讀檔時檢查），所以收盤那一刻只屬於一節。
        """
        t, d = dt.time(), dt.date()
        one_day = timedelta(days=1)
        for name, start, end in self.sections:
            if start < end:
                if start <= t <= end:
                    return Section(
                        name, datetime.combine(d, start), datetime.combine(d, end)
                    )
            elif t >= start:  # 跨夜那段的前半
                return Section(
                    name, datetime.combine(d, start), datetime.combine(d + one_day, end)
                )
            elif t <= end:  # 跨夜那段的後半
                return Section(
                    name, datetime.combine(d - one_day, start), datetime.combine(d, end)
                )
        return None

    def day_start(self, trading_date: date, previous_trading_day: date) -> datetime:
        """
        這個交易日從幾點開始：第一節的開盤。交易日不是日曆日（`day_boundary` 不是 00:00）時，第一節（期貨夜盤 15:00）
        開在前一個交易日；否則開在當天（股票 09:00、一整天的一節 00:00）。
        """
        _, start, _ = self.sections[0]
        if self.day_boundary != time(0):
            return datetime.combine(previous_trading_day, start)
        return datetime.combine(trading_date, start)

    def day_end(self, trading_date: date) -> datetime:
        """
        這個交易日在幾點結束：最後一節的收盤，收在交易日當天（products.json 讀檔時檢查）；一整天的一節
        從 00:00 開始時收在隔天 00:00。日線收在這裡。
        """
        _, start, end = self.sections[-1]
        day = (
            trading_date + timedelta(days=1)
            if start == end == time(0)
            else trading_date
        )
        return datetime.combine(day, end)


class Instrument:
    """
    一個可回測的商品，例如 `Instrument("TAIFEX", "TX", contract="HOT")` 或
    `Instrument("TWSE", "STK", contract="2330")`。

    `contract` 是合約：期貨是 `HOT`（主力連續合約）或月份（`202608`），股票是個股代碼。**必填**。

    建構時把這個商品要用的參考資料一次讀好、組好，之後都是一般的欄位：
        spec       products.json 那一筆（名稱、乘數、日曆名……，common.products.Product）
        tax        交易稅（common.products.Tax）
        ticks      跳動表（common.products.TickTable）
        session    交易時段（回測執行面的規則：哪一節、收盤收不收單）
        calendar   日曆（common.calendar.TradingCalendar）
        rollovers  換月排程與復權係數（common.rollover.RolloverSchedule），係數算到日曆核對過的那天
    手續費是帳戶的（`core/account.Commission`），不在這裡。價格資料也不在這裡 —— 見 `core/market/history.py`。
    """

    def __init__(self, exchg: str, product: str, contract: str) -> None:
        catalog = ProductCatalog.load(REFERENCE_DIR)
        self.contract = contract
        self.spec = catalog.get(exchg, product)
        self.tax = catalog.tax_of(self.spec)
        self.ticks = catalog.ticks_of(self.spec)
        common_session = catalog.session_of(self.spec)
        self.session = Session(
            name=common_session.name,
            day_boundary=common_session.day_boundary,
            sections=tuple((s.name, s.open, s.close) for s in common_session.sections),
        )
        self.calendar = TradingCalendar.load(REFERENCE_DIR, self.spec.calendar)
        # 係數只算到日曆核對過的那天：1 分 K 也只建到那天，跟 HOT csv 最後一根一致
        self.rollovers = RolloverSchedule.load(
            REFERENCE_DIR, exchg, product, through=self.calendar.confirmed_through
        )
        # 連續合約沒有係數表，價格網格與計費基礎都會算錯（決策 #16 / #17）
        if self.is_continuous and not self.rollovers.factors:
            raise ValueError(f"{self.code} 是連續合約，但 rollovers.json 沒有換月排程")
        # 到期合約在最後交易日換掉的節（台指期日盤 13:30 收），與這個商品哪幾天交易的是到期合約的最後一天
        self._last_day_changes: dict[str, dict[str, time]] = {}
        self._last_trading_days: frozenset[date] = frozenset()
        if self.spec.expiry is not None:
            expiry = catalog.expiry_of(self.spec)
            self._last_day_changes = expiry.last_trading_day_sections
            self._last_trading_days = self._find_last_trading_days(
                ContractRules(self.spec, expiry, self.calendar)
            )

    def _find_last_trading_days(self, rules: ContractRules) -> frozenset[date]:
        """
        交易的是到期合約最後一天的那些交易日。特定月份就是它的到期日；連續合約是排程裡每個月的到期日，
        而且那天用的還是那個月（換月在到期之後才換時）。
        """
        if not self.is_continuous:
            return frozenset({rules.expiry_date(_month_of(self.contract))})

        # 換月排程裡出現過的每個合約月份（換出去的、換進來的），例如 TX202608 -> "202608"
        product = self.spec.product
        contracts = set()
        for r in self.rollovers.rollovers:
            contracts.add(r.from_symbol.removeprefix(product))  # 換出去的舊合約
            contracts.add(r.to_symbol.removeprefix(product))  # 換進來的新合約
        days = set()
        for contract in contracts:
            last_day = rules.expiry_date(_month_of(contract))
            # 到期之後才換月時，那天用的還是它；提前換月的話那天已經在用下個月，不算
            if self.contract_on(last_day) == contract:
                days.add(last_day)
        return frozenset(days)

    # ---------------------------------------------------------------- 身分

    @property
    def key(self) -> str:
        """`rollovers.json` / `brokers.json` / `storage/` 共用的鍵，例如 `TAIFEX.TX`。"""
        return self.spec.key

    @property
    def code(self) -> str:
        """完整合約代碼，例如 `TAIFEX.TX.HOT`。"""
        return f"{self.key}.{self.contract}"

    @property
    def is_continuous(self) -> bool:
        """是不是照換月排程逐日換約的連續合約（HOT、RAW）—— 要換月排程才知道每天是哪個合約。"""
        return self.contract in CONTINUOUS

    @property
    def is_adjusted(self) -> bool:
        """價格是不是回頭復權過（只有 HOT）—— 只有它需要換月係數，其他的價格就是真實價。"""
        return self.contract == "HOT"

    def __repr__(self) -> str:
        return f"Instrument({self.code})"

    # ---------------------------------------------------------------- 計算

    def trading_date(self, dt: datetime) -> date:
        """
        這個時間點屬於哪個交易日（common.calendar）：交易時段的 day_boundary 之後算隔天，再往後滾到交易日
        —— 週五 15:00 的夜盤屬於下週一。超出日曆涵蓋的範圍會報錯，不會把休市日當成交易日往後推。
        """
        return self.calendar.trading_date(dt, self.session.day_boundary)

    def section_at(self, dt: datetime) -> Section | None:
        """
        `dt` 在哪一節（`Session.section_at`），到期合約的最後交易日套上 `last_trading_day_sections`
        （台指期日盤 13:30 收，別的日子、別的節照舊）。收盤那一刻也算這一節（13:30 還是日盤），換掉之後
        `dt` 已經過了收盤（13:35）就是 None。
        """
        section = self.session.section_at(dt)
        if section is not None and self.trading_date(dt) in self._last_trading_days:
            if section.name in self._last_day_changes:
                changes = {
                    field: datetime.combine(getattr(section, field).date(), t)
                    for field, t in self._last_day_changes[section.name].items()
                }
                section = section._replace(**changes)
                if not section.open <= dt <= section.close:
                    return None
        return section

    def day_start(self, trading_date: date) -> datetime:
        """
        這個交易日從幾點開始（`Session.day_start`）：夜盤開在前一個**交易日**，週一的夜盤是上週五 15:00。
        `trading_date` 要是交易日。
        """
        if not self.calendar.is_trading_day(trading_date):
            raise ValueError(f"{trading_date} 不是交易日，沒有開盤")
        previous = self.calendar.previous_trading_day(trading_date)
        return self.session.day_start(trading_date, previous)

    def day_end(self, trading_date: date) -> datetime:
        """
        這個交易日在幾點結束（`Session.day_end`），到期合約的最後交易日套上 `last_trading_day_sections`
        （台指期 13:30）。日線收在這裡。`trading_date` 要是交易日 —— 停市的日子沒有日線，不該問。
        """
        if not self.calendar.is_trading_day(trading_date):
            raise ValueError(f"{trading_date} 不是交易日，沒有收盤")
        end = self.session.day_end(trading_date)
        last = self.session.sections[-1][0]
        if trading_date in self._last_trading_days:
            close = self._last_day_changes.get(last, {}).get("close")
            if close is not None:
                end = datetime.combine(end.date(), close)
        return end

    def factor_for(self, trading_date: date) -> float:
        """
        某個**交易日**的復權係數。只提供係數，**不做價格轉換**。

        用交易日而不是掛鐘日期是關鍵：夜盤 15:00 的 bar 掛鐘還在前一天，但它屬於隔天
        的交易日，換月點正好落在那裡。
        """
        # 換月排程是商品的（TX 只有一份），但只有 HOT 要復權：TX202611、RAW 的價格就是真實價格
        if not self.is_adjusted:
            raise ValueError(f"{self.code} 沒有復權，沒有復權係數")
        return self.rollovers.factor(trading_date)

    def snap(self, price: float, up: bool, trading_date: date) -> float:
        """
        把價格貼到這個交易日真的能成交的價位，`up` 往上取整、否則往下。

        合法價位是「RAW 網格 × 復權係數」：先除回 RAW 座標系、照跳動表對齊、再乘回來。HOT 的 tick=1
        換算過去是 1×factor ≈ 1.0029，而且整條偏移；沒有復權的（股票、特定月份、RAW）係數是 1，就是直接對齊。
        實盤沒有係數（價格就是 RAW），只剩對齊跳動這件事。分級跳動（股票）照價格所在那一級。
        """
        factor = self.factor_for(trading_date) if self.is_adjusted else 1.0
        return self.ticks.snap(price / factor, up) * factor

    def contract_on(self, trading_date: date) -> str | None:
        """
        某個交易日實際交易的合約：連續合約看 rollovers.json 的換月排程（例如 `202608`），
        第一次換月之前是它換出去的那個合約（更早的日子沒有資料，tick 檔找不到）；
        其他就是 `contract` 本身。
        """
        if not self.is_continuous:
            return self.contract
        symbol = self.rollovers.contract_on(trading_date)
        return (
            symbol.removeprefix(self.spec.product) if symbol else None
        )  # "TX202608" -> "202608"


def _month_of(contract: str) -> date:
    """合約月份 -> 該月 1 號，例如 "202608" -> 2026-08-01。"""
    return date(int(contract[:4]), int(contract[4:6]), 1)
