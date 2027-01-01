from pathlib import Path

import pytest


@pytest.fixture
def storage(tmp_path: Path) -> Path:
    """空的資料夾：沒有開始之前的 K。"""
    (tmp_path / "csv").mkdir()
    return tmp_path
