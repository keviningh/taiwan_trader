"""
engine 的入口：寫策略、跑回測要用的都從這裡 import，不用知道放在裡面哪個檔。

engine 不認得任何一支策略，也不知道資料放在哪；那些由使用的人給，例如 `trading/`。
"""

from common.calendar import TradingCalendar
from common.products import ProductCatalog
from common.rollover import RolloverSchedule
from engine.account import Account
from engine.assembly.backtest import BacktestConfig, build_backtest
from engine.client.client import AccountConfig
from engine.client.market_data import MarketData
from engine.client.rules.before_close import FlatBeforeClose
from engine.client.rules.daily_loss import DailyLossLimit
from engine.client.rules.position import MarginRule, MaxLeverage, MaxPosition
from engine.client.shared.order_intent import (
    ConditionalOrder,
    Cross,
    Leg,
    LimitOrder,
    MarketOrder,
    OrderIntent,
    PriceTouch,
    ReservedOrder,
)
from engine.client.strategy import Strategy
from engine.data_series.indicators.kd import kd
from engine.data_series.indicators.macd import macd
from engine.data_series.indicators.rsi import rsi
from engine.data_series.inputs import Indicator, TimeBars, VolumeBars
from engine.messages.market import Bar
from engine.messages.order.order import Side
from engine.reference.fees import FeePlans
from engine.reference.instrument import Instrument
from engine.source.history_loader import HistoryLoader
from engine.source.replay.trade_reader import BarReader, TickReader

__all__ = [
    # 寫策略
    "Strategy",
    "TimeBars",
    "VolumeBars",
    "Indicator",
    "kd",
    "macd",
    "rsi",
    "MarketData",
    "Bar",
    "Account",
    "OrderIntent",
    "MarketOrder",
    "LimitOrder",
    "ConditionalOrder",
    "Leg",
    "PriceTouch",
    "ReservedOrder",
    "Cross",
    "Side",
    # 交易規則、風控
    "FlatBeforeClose",
    "MaxPosition",
    "MaxLeverage",
    "MarginRule",
    "DailyLossLimit",
    # 合約與費用
    "ProductCatalog",
    "TradingCalendar",
    "RolloverSchedule",
    "Instrument",
    "FeePlans",
    # 跑回測
    "AccountConfig",
    "BacktestConfig",
    "TickReader",
    "BarReader",
    "HistoryLoader",
    "build_backtest",
]
