"""
商品規格與手續費是從 json 讀出來的，不是寫死在程式裡（見 Design 決策 #9）。
這支確認那條「不要寫死」的決定仍然成立，順便把 TX 的實際數值釘住——稅率或券商費率
改了，這裡會失敗並告訴你回測的成本假設變了。

乘數、跳動、稅來自 products.json（`Instrument.spec` / `ticks` / `tax`，決策 #19），手續費來自 fee_plans.json（`Commission.load`）。
"""

from core.account import Commission
from core.instrument import Instrument


def test_taifex_tx_spec():
    tx = Instrument("TAIFEX", "TX", contract="HOT")
    assert tx.spec.multiplier == 200
    assert [lv.tick for lv in tx.ticks.levels] == [1]
    assert Commission.load("TW_RETAIL", "TAIFEX.TX") == Commission(40, by_volume=True)
    assert tx.tax.buy == 0.00002
    assert tx.tax.sell == 0.00002


def test_rate_based_products_are_supported_now():
    """
    股票的手續費是「成交金額的比率」。以前 `config.py` 對這種情況直接丟
    NotImplementedError，現在 Commission 表達得了，所以建得起來。

    TWSE 的跳動是按價格分段的（0.01/0.05/0.1/0.5/1/5），對齊與滑價看 `Instrument.ticks`。
    ⚠️ 建得起來**不代表股票能跑回測** —— 股票只有日 K，見 [P.7]。
    """
    stk = Instrument("TWSE", "STK", contract="2330")
    assert [lv.tick for lv in stk.ticks.levels] == [0.01, 0.05, 0.1, 0.5, 1, 5]
    commission = Commission.load("TW_RETAIL", "TWSE.STK")
    assert commission.by_volume is False
    assert commission.amount == 0.001425  # 0.1425%
    assert stk.tax.buy == 0.0  # 台股買進不課證交稅
    assert stk.tax.sell == 0.003  # 0.3%
    assert stk.tax.sell_daytrade == 0.0015  # 當沖減半
