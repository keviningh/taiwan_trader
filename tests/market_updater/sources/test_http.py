"""CSV 文字拆成表頭和資料列。"""

import pytest
from sources.http import parse_csv


def test_cells_are_stripped_and_blank_lines_dropped():
    header, rows = parse_csv('日期 , 價格\n20260707,"1,234" \n\n20260708, 5\n')
    assert header == ["日期", "價格"]
    assert rows == [["20260707", "1,234"], ["20260708", "5"]]


@pytest.mark.parametrize("text", ["", "日期,價格\n"])
def test_no_data_rows(text):
    assert parse_csv(text) == (None, None)
