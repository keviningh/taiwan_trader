"""
engine 的入口：寫策略、跑回測要用的都從這裡 import，不用知道放在裡面哪個檔。

engine 不認得任何一支策略，也不知道資料放在哪；那些由使用的人給，例如 `trading/`。
"""

from common.calendar import TradingCalendar
from common.products import ProductCatalog
from engine.assembly import BacktestConfig, build_backtest
from engine.client.client import AccountConfig, StrategyConfig
from engine.client.market.bar import Bar
from engine.client.market.inputs import Indicator, TimeBars, VolumeBars
from engine.client.market.market_data import MarketData
from engine.client.order import (
    ConditionalOrder,
    Cross,
    Leg,
    LimitOrder,
    MarketOrder,
    Order,
    PriceTouch,
)
from engine.client.rules.risk_rules import DailyLossLimit, MarginRule, MaxPosition
from engine.client.rules.strategy_rules import FlatBeforeClose
from engine.client.strategy.strategy import Strategy
from engine.client.strategy.strategy_account import StrategyAccount
from engine.messages.exchange_order import Side
from engine.reference.fees import FeePlans
from engine.reference.instrument import Instrument
from engine.source.historical.trade_reader import HistoryBars, HistoryTicks

__all__ = [
    # 寫策略
    "Strategy",
    "TimeBars",
    "VolumeBars",
    "Indicator",
    "MarketData",
    "Bar",
    "StrategyAccount",
    "Order",
    "MarketOrder",
    "LimitOrder",
    "ConditionalOrder",
    "Leg",
    "PriceTouch",
    "Cross",
    "Side",
    # 交易規則、風控
    "FlatBeforeClose",
    "MaxPosition",
    "MarginRule",
    "DailyLossLimit",
    # 合約與費用
    "ProductCatalog",
    "TradingCalendar",
    "Instrument",
    "FeePlans",
    # 跑回測
    "AccountConfig",
    "StrategyConfig",
    "BacktestConfig",
    "HistoryTicks",
    "HistoryBars",
    "build_backtest",
]
