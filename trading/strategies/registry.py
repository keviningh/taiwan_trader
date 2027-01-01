"""
策略對照表：代稱 -> 策略和它的參數。執行時用代稱選，參數可以只改那一次。

同一支策略要留好幾組參數，就多取幾個代稱。這裡的策略會一起載入，還沒寫好的先不要放。
"""

from typing import Any, NamedTuple

from strategies.ma_cross import MaCross
from strategies.ma_cross_intraday import MaCrossIntraday

from engine import Strategy


class StrategyEntry(NamedTuple):
    strategy: type[Strategy]
    params: dict[str, Any]  # 建構時的參數，要寫齊


STRATEGIES = {
    "MaCross": StrategyEntry(MaCross, {"fast": 5, "slow": 20, "qty": 1000}),
    "MaCrossIntraday": StrategyEntry(
        MaCrossIntraday, {"fast": 20, "slow": 60, "qty": 1}
    ),
}
