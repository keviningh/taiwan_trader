"""
引擎測試共用的小工具。

整合之後 `BacktestEngine` 收的是 `MarketHistory` 而不是 bar 清單（決策 #19），所以
拿合成資料測撮合需要一個替身。好消息是**引擎實際只用到兩個屬性**：`instrument`
與 `bars` —— 所以替身很薄，而且它本身就是「引擎對資料層的相依有多少」的文件。
"""

from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest

from core.account import Account, Commission
from core.engine import BacktestEngine
from core.execution.order_manager import OrderManager
from core.execution.risk_manager import RiskManager
from core.instrument import Instrument, Section, Session
from core.market.data import Subscription
from core.sim.broker import SimBroker
from core.sim.exchange import SimExchange
from model.market import Bar, Period, PriceRange
from model.order import Cross, MarketOrder, OrderSide, TouchOrder

# 行情資料（1 分 K 與 tick）不進 git，跑 market_updater/update_taiwan.py 才有。剛 clone 下來沒有，用到的測試略過而不是失敗
_STORAGE = Path(__file__).resolve().parents[2] / "storage"
needs_market_data = pytest.mark.skipif(
    not (_STORAGE / "csv" / "TAIFEX.TX.HOT_m1.csv").exists() or not any((_STORAGE / "bin" / "ticks").glob("*/*.dsb")),
    reason="需要本機的行情資料（先跑 market_updater/update_taiwan.py）",
)

# 沒有任何風控規則。沒開單日虧損就沒有狀態，共用一個沒關係；呼叫端寫 risk=NO_LIMITS 就看得出這次不限制
NO_LIMITS = RiskManager(max_position=None, flat_before_close=None, margin=None, daily_loss=None)

# 給 OMS / 風控的價格，用在不看價格的測試：寫 prices=FLAT 就看得出這次價格不重要
FLAT = PriceRange(100.0, 100.0, 100.0)

# 給風控的交易日，用在不看交易日的測試（單日虧損以外的規則都不看）
TRADING_DAY = date(2026, 7, 6)

# 合成資料用的交易時段：TimeAggregator / MarketData 要 `section_at` 與 `day_end` 兩個函式（真的商品用
# Instrument 的）。台指期日夜盤，沒有結算日
TW_FUTURES = Session(
    name="TW_FUTURES",
    day_boundary=time(15, 0),
    sections=(("night", time(15, 0), time(5, 0)), ("day", time(8, 45), time(13, 45))),
)


def no_section(dt: datetime) -> Section | None:
    """不在任何一節：收盤那一刻不併、視窗不截在收盤 —— 只想驗分桶與併法時用。"""
    return None


class FakeHistory:
    """
    `MarketHistory` 的替身：引擎只要 `.instrument` / `.period` / `.stream()`。

    `period` 是整合 `MarketData` 之後才加的 —— 引擎要用它當彙總的基礎週期。
    這個替身有多薄，就是「引擎對資料層的相依有多少」的文件。
    """

    def __init__(
        self, instrument: Instrument, bars: list[Bar], period: str = "m1"
    ) -> None:
        self.instrument = instrument
        self.bars = bars
        self.period = Period.parse(period)

    def stream(self, since=None):
        return iter(b for b in self.bars if since is None or b.trading_date >= since)


def make_bar(
    dt: datetime,
    *,
    open: float,
    high: float,
    low: float,
    close: float,
    volume: float = 1.0,
    trading_date: date | None = None,
    end_dt: datetime | None = None,
) -> Bar:
    """
    合成一根 bar。`trading_date` 預設用掛鐘日期 —— 夜盤歸屬那件事由
    `Instrument.trading_date` 負責，撮合測試不需要它，明講比靜默推導清楚。
    `end_dt` 預設是一根 m1（`dt + 1 分鐘`），別的週期要明給。
    """
    return Bar(
        dt=dt,
        end_dt=end_dt or dt + timedelta(minutes=1),
        open=open,
        high=high,
        low=low,
        close=close,
        volume=volume,
        trading_date=trading_date or dt.date(),
    )


# ---------------------------------------------------------------- 跑一段（引擎）或停在請求之間（Desk）


def stop(side, price, qty=1):
    return TouchOrder(
        trigger=price,
        cross=Cross.UP if side == OrderSide.BUY else Cross.DOWN,
        order=MarketOrder(side=side, qty=qty),
    )


class Script:
    """照劇本每根回傳指定的委託（劇本用完就回傳空 list）。"""

    subscriptions = [Subscription(Period.parse("m1"), 1, main=True)]

    def __init__(self, script):
        self.script = list(script)

    def decide(self, market, account):
        return self.script.pop(0) if self.script else []


def run(tx, script, bars, *, risk, account=None, latency=timedelta(0), **exchange_kw):
    eng = BacktestEngine(
        FakeHistory(tx, bars),
        account or Account(500_000.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key)),
        broker=SimBroker(SimExchange(tx, **exchange_kw), latency=latency),
        risk=risk,
    )
    # 區間是 bar 所在的交易日：第一天從它的開盤（夜盤）開始，第 0 根的宣告也算
    eng.set_trading_range(tx.trading_date(bars[0].dt), tx.trading_date(bars[-1].dt))
    eng.set_strategy(Script(script))
    eng.run()
    return eng


class Desk:
    """客戶端 + 券商 + 交易所，不經過引擎的迴圈 —— 才看得到請求在路上的狀態。"""

    def __init__(self, tx, *, risk, account=None, latency=timedelta(0), **exchange_kw):
        self.exchange = SimExchange(tx, **exchange_kw)
        self.broker = SimBroker(self.exchange, latency=latency)
        self.oms = OrderManager(account or Account(0.0, multiplier=tx.spec.multiplier, tax=tx.tax, commission=Commission.load("TW_RETAIL", tx.key)), instrument=tx, risk=risk)

    def declare(self, orders, dt):
        """客戶端送出宣告，回傳簿。"""
        self.broker.submit(self.oms.reconcile(orders, dt, prices=FLAT))
        return self.oms.open_orders

    def deliver(self, now):
        """請求送達券商（停損由券商接）與交易所，回報帶回客戶端 —— 不撮合。"""
        for report in self.broker._deliver(now) + self.exchange.deliver(now):
            self.oms.on_report(report)
