"""這個資料夾都不連網：伺服器是假的，檔案寫在暫存資料夾，今天是哪天由測試說。"""

from collections.abc import Callable
from datetime import date
from importlib.util import find_spec
from types import ModuleType

import pytest

# market_updater 要另外裝 wtpy 和 requests（`.[wt]`），沒裝就整個資料夾不跑
if not (find_spec("wtpy") and find_spec("requests")):
    collect_ignore_glob = ["*"]


@pytest.fixture
def set_today(monkeypatch) -> Callable[[ModuleType, date], None]:
    """把一個模組看到的今天換掉。"""

    def set_today(module: ModuleType, today: date) -> None:
        class FixedDate(date):
            @classmethod
            def today(cls) -> date:
                return today

        monkeypatch.setattr(module, "date", FixedDate)

    return set_today
