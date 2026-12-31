"""
風控對照表：代稱 -> 用哪幾條規則和它們的數字。執行時用代稱選一組，換策略也一樣要守。

- 只想改這一次的數字，在執行時給，不用改這裡。
- 要多一條、少一條規則，就多取一個代稱。
- 策略自己的習慣（例如收盤前平倉）不放這裡，寫在策略的 `rules`。
"""

from typing import Any

from engine import MarginRule, MaxLeverage, MaxPosition

RISK_PLANS: dict[str, dict[type, dict[str, Any]]] = {
    "future": {
        MaxPosition: {"max_position": 1},  # 口
        MarginRule: {"no_new_ratio": 1.0, "flatten_ratio": 0.5},
    },
    "stock": {
        MaxPosition: {"max_position": 1000},  # 股
        MaxLeverage: {"max_leverage": 1.0},  # 不借錢
    },
}
