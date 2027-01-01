"""換月表：某天用哪個合約、檔案的格式。"""

import json
from datetime import date

import pytest

from common.rollover import Rollover, RolloverSchedule, dump_rollovers, parse_rollovers
from common.symbol import Symbol

TX07, TX08, TX09 = (Symbol("TAIFEX", "TX", m) for m in ("202607", "202608", "202609"))

JUL = Rollover(date(2026, 7, 16), from_symbol=TX07, to_symbol=TX08)
AUG = Rollover(date(2026, 8, 20), from_symbol=TX08, to_symbol=TX09)


@pytest.mark.parametrize(
    "day, expected",
    [
        (date(2026, 7, 1), TX07),  # 第一次換月之前：換出去的那個合約
        (date(2026, 7, 16), TX08),  # 換月日當天已經是新合約
        (date(2026, 8, 19), TX08),
        (date(2026, 8, 20), TX09),
    ],
)
def test_contract_on(day, expected):
    schedule = RolloverSchedule([AUG, JUL])  # 給的順序不重要
    assert schedule.contract_on(day) == expected


def test_empty_schedule_has_no_contract():
    assert RolloverSchedule([]).contract_on(date(2026, 7, 1)) is None


def test_parse_and_dump_round_trip():
    raw = dump_rollovers([AUG, JUL])
    assert list(raw) == ["20260716", "20260820"]  # 照換月日排
    assert raw["20260716"] == {"from": "TX202607", "to": "TX202608"}
    assert parse_rollovers("TAIFEX.TX", raw) == [JUL, AUG]


def test_load_missing_product_is_an_empty_schedule(tmp_path):
    (tmp_path / "rollovers.json").write_text(
        json.dumps({"TAIFEX.TX": dump_rollovers([JUL])}), encoding="utf-8"
    )
    assert RolloverSchedule.load(tmp_path, "TAIFEX", "TX").rollovers == [JUL]
    assert RolloverSchedule.load(tmp_path, "TAIFEX", "MTX").rollovers == []
