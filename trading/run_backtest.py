"""
跑回測：要跑什麼都在這裡填。直接執行這個檔就好；第一次要先在專案根目錄裝 engine：

    pip install -e .
"""

from datetime import timedelta

from runners.backtest import run_backtest

# TAIFEX.TX 每個合約接著跑；TAIFEX.TX.202611 只跑這個合約；TWSE.STK.2330 一檔股票
SYMBOL = "TAIFEX.TX"

if __name__ == "__main__":
    run_backtest(
        SYMBOL,
        first_day=None,  # 交易日，例如 date(2026, 11, 2)；None 是有資料的全部
        last_day=None,
        strategy="MaCrossIntraday",  # strategies/registry.py 裡的代稱
        params={},  # 只寫要改的，例如 {"slow": 120}；其他用 registry 裡的
        risk_plan="future",  # risk_plans.py 裡的代稱，股票用 "stock"
        risk_params={},  # 只寫要改的，例如 {"MaxPosition": {"max_position": 2}}
        initial_capital=2_000_000,
        fee_plan="TW_RETAIL",
        data="m1",  # 成交從哪讀：m1、d 是 K 棒，tick 是逐筆
        slippage_ticks=1,
        # 跟 Gateway 往來的單程延遲。K 棒一定是 0，tick 才可以給，例如 timedelta(milliseconds=300)
        latency=timedelta(0),
    )
