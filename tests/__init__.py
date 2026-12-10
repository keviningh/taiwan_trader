"""
測試按「被測的元件」分目錄（例如 tests/backtest/，之後的 tests/market_updater/）。

為什麼每個測試目錄都要有 __init__.py（包含這一個）：pytest 預設的 prepend 匯入模式
是用「檔名」當模組名，所以 tests/backtest/test_config.py 與
tests/market_updater/test_config.py 會撞成同一個模組名，收集時直接報
`import file mismatch`。加上 __init__.py 之後模組名變成完整路徑
（tests.backtest.test_config），才不會撞。

這不是風格問題，是拿掉就會壞的東西——實測過 importmode = importlib 也擋不住。
"""
