"""
換月排程：係數往回累乘、只算到資料有的那天、分段的邊界、某天用哪個合約。
"""

import json
from datetime import date

import pytest
from common.rollover import Rollover, RolloverSchedule, dump_rollovers, parse_rollovers
from common.symbol import Symbol

TX = "TAIFEX.TX"
TX07, TX08, TX09 = (Symbol("TAIFEX", "TX", m) for m in ("202607", "202608", "202609"))

JUL = Rollover(date(2026, 7, 16), TX07, TX08, date(2026, 7, 15), 100.0, 110.0)  # × 1.1
AUG = Rollover(date(2026, 8, 20), TX08, TX09, date(2026, 8, 19), 200.0, 180.0)  # × 0.9
ROLLOVERS = [AUG, JUL]  # 給的順序不重要
SCHEDULE = RolloverSchedule(ROLLOVERS, through=date(2026, 9, 30))  # 兩次換月都有資料


# ---------------------------------------------------------------- 係數


def test_factors_multiply_backwards_from_the_last_rollover():
    """換月日之前的交易日乘它之後所有換月的乘積；最後一次換月之後是真實價格。"""
    assert [d for d, _ in SCHEDULE.factors] == [date(2026, 7, 16), date(2026, 8, 20)]
    assert [f for _, f in SCHEDULE.factors] == pytest.approx([1.1 * 0.9, 0.9])


def test_rollovers_after_through_are_left_out():
    """新合約還沒有資料的換月不算：否則整條會多乘一次，最後一段也不是真實價格。"""

    def factors(through):
        return RolloverSchedule(ROLLOVERS, through).factors

    [(switch, factor)] = factors(date(2026, 8, 19))
    assert switch == date(2026, 7, 16)
    assert factor == pytest.approx(1.1)
    assert factors(date(2026, 8, 20))[-1][0] == date(2026, 8, 20)  # 當天就算
    assert factors(date(2026, 7, 15)) == []
    assert RolloverSchedule(ROLLOVERS, date(2026, 8, 19)).factor(
        date(2026, 7, 15)
    ) == pytest.approx(1.1)


@pytest.mark.parametrize(
    "day, expected",
    [
        (date(2026, 7, 15), 1.1 * 0.9),  # 第一次換月之前
        (date(2026, 7, 16), 0.9),  # 換月日當天已經是下一段
        (date(2026, 8, 19), 0.9),
        (date(2026, 8, 20), 1.0),  # 最後一次換月之後是真實價格
        (date(2026, 9, 30), 1.0),
    ],
)
def test_factor_picks_the_segment(day, expected):
    assert SCHEDULE.factor(day) == pytest.approx(expected)


def test_empty_schedule_factor_is_one():
    assert (
        RolloverSchedule([], through=date(2026, 9, 30)).factor(date(2026, 7, 1)) == 1.0
    )


# ---------------------------------------------------------------- 某天用哪個合約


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
    assert SCHEDULE.contract_on(day) == expected


def test_empty_schedule_has_no_contract():
    assert (
        RolloverSchedule([], through=date(2026, 9, 30)).contract_on(date(2026, 7, 1))
        is None
    )


# ---------------------------------------------------------------- 格式


def test_parse_and_dump_round_trip():
    raw = dump_rollovers([AUG, JUL])
    assert list(raw) == ["20260716", "20260820"]  # 照換月日排
    assert raw["20260716"] == {
        "from": "TX202607",
        "to": "TX202608",
        "price_date": "20260715",
        "old_settle": 100.0,
        "new_settle": 110.0,
    }
    assert parse_rollovers(TX, raw) == [JUL, AUG]


def test_load_missing_product_is_an_empty_schedule(tmp_path):
    (tmp_path / "rollovers.json").write_text(
        json.dumps({"TAIFEX.TX": dump_rollovers([JUL])}), encoding="utf-8"
    )
    through = date(2026, 9, 30)
    assert RolloverSchedule.load(tmp_path, "TAIFEX", "TX", through).rollovers == [JUL]
    assert RolloverSchedule.load(tmp_path, "TAIFEX", "MTX", through).rollovers == []
