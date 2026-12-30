"""
跑回測：要跑什麼都在這裡填。直接執行這個檔就好；第一次要先在專案根目錄裝 engine：

    pip install -e .
"""

from datetime import timedelta

from runners.backtest import find_spec, run_backtest

from engine import MarginRule, MaxPosition

# TAIFEX.TX 每個合約接著跑；TAIFEX.TX.202611 只跑這個合約；TWSE.STK.2330 一檔股票
SYMBOL = "TAIFEX.TX"

if __name__ == "__main__":
    run_backtest(
        SYMBOL,
        first_day=None,  # 交易日，例如 date(2026, 11, 2)；None 是有資料的全部
        last_day=None,
        strategy="MaCrossIntraday",  # strategies/registry.py 裡的代稱
        params={},  # 只寫要改的，例如 {"slow": 120}；其他用 registry 裡的
        # 風控：換策略也一樣要守
        risk_rules=[
            MaxPosition(max_position=1),
            MarginRule(
                per_contract=find_spec(SYMBOL).initial_margin,
                no_new_below=1.0,
                flatten_below=0.5,
            ),
        ],
        initial_capital=2_000_000,
        fee_plan="TW_RETAIL",
        data="m1",  # 成交從哪讀：m1、d 是 K 棒，tick 是逐筆
        slippage_ticks=1,
        latency=timedelta(milliseconds=300),
    )
