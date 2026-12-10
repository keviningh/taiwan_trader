"""
backtest 的測試。

這裡是 `import engine` 而不是 `import backtest.engine`：backtest 刻意維持
平坦模組（進入點 run_*.py / verify_*.py 就住在裡面，可以直接用編輯器的執行按鈕跑），
靠 pyproject.toml 的 `pythonpath = ["backtest"]` 把那個目錄推進 sys.path。
"""
