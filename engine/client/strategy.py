"""策略的基底。每支策略進來的、交出去的都一樣，外面不用分是哪一支；實際的策略放在 engine 外面，例如 `trading/strategies/`。"""

from abc import ABC, abstractmethod
from collections.abc import Sequence

from engine.account import Account
from engine.client.market_data import MarketData
from engine.client.rules.rule import Rule
from engine.client.shared.order_intent import OrderIntent
from engine.data_series.inputs import Input


class Strategy(ABC):
    """參數由每支策略自己的 `__init__` 收，並在裡面填好 `inputs` 和 `main`。"""

    inputs: dict[str, Input]  # 要哪些資料：名字 -> 宣告
    main: str  # 哪個名字的 K 收完要問它
    rules: Sequence[Rule] = ()  # 這支策略的交易規則，由 OMS 執行；不填就是沒有

    @abstractmethod
    def decide(self, market: MarketData, account: Account) -> list[OrderIntent]:
        """
        這一刻想要在外面的單，整份重講；沒講到的就撤掉（送出的市價單除外）。`market` 只用 `series`，兩個參數都只讀不改。
        """
