"""전남광주통합특별시 시설분야 정량평가 배점표 회귀 시험.

기대값은 원문 별표 1·7 에서 손으로 계산했습니다. 새 심볼은 시험 함수 안에서 import 해
기준 코드에서는 단언 실패로 떨어집니다.
"""

from __future__ import annotations

import importlib.util
from decimal import Decimal

import pytest

RULE_ID = "SERVC_LOCAL_JNGJ_20260716_ATTACH_01"
MODULE = "src.app.services.evaluation_quant_local_jnjngj"


def _table():
    assert importlib.util.find_spec(MODULE) is not None, "전남광주 배점표 모듈이 없습니다."
    from src.app.services.evaluation_quant_local_jnjngj import REGION_TABLES

    assert set(REGION_TABLES) == {RULE_ID}
    return REGION_TABLES[RULE_ID]


@pytest.mark.parametrize(
    ("band_key", "expected"),
    [
        # (이행실적, 경영상태, 지역, 근로조건, 신인도, 가격)
        ("under_200m", (None, "6", "2", "2", "10", "90")),
        ("200m_500m", ("8", "16", "4", "2", "9", "70")),
        ("500m_1b", ("16", "28", "4", "2", "9", "50")),
        ("over_1b", ("16", "28", "4", "2", "9", "50")),
    ],
)
def test_band_limits_match_source(band_key: str, expected: tuple[str | None, ...]) -> None:
    table = _table()
    band = next(band for band in table.bands if band.band_key == band_key)
    items = {item.item_key: item for item in band.items}
    keys = (
        "performance",
        "management",
        "regional_participation",
        "labor_plan",
        "reputation",
        "price",
    )
    actual = tuple(str(items[key].limit) if key in items else None for key in keys)
    assert actual == expected
    assert items["reputation"].limit_min == Decimal("-6.5")
    assert items["labor_plan"].limit_kind == "score"
    total = sum(item.limit for item in band.items if item.item_key != "reputation")
    assert total == band.total_limit == Decimal("100")


def test_price_limits_match_registered_rule() -> None:
    table = _table()
    from src.app.services.evaluation_rules import (
        LOCAL_RULES,
        resolve_score_params,
        select_quant_band,
    )

    rule = next(rule for rule in LOCAL_RULES if rule.rule_id == RULE_ID)
    for price, band_key in (
        ("199999999", "under_200m"),
        ("200000000", "200m_500m"),
        ("499999999", "200m_500m"),
        ("500000000", "500m_1b"),
        ("1000000000", "over_1b"),
    ):
        band, _ = select_quant_band(table, price)
        assert band.band_key == band_key, price
        price_item = next(item for item in band.items if item.item_key == "price")
        assert (
            price_item.limit
            == resolve_score_params(rule, Decimal(price), None, None).max_price_score
        ), price


@pytest.mark.parametrize(
    ("grade", "expected"),
    [
        ("AAA", ("6", "16", "28", "28")),
        ("A-", ("6", "16", "28", "28")),
        ("BBB-", ("6", "16", "28", "28")),
        ("BB+", ("6", "16", "27", "27")),
        ("BB0", ("6", "16", "27", "27")),
        ("BB-", ("5", "15", "26", "26")),
        ("B+", ("4", "14", "25", "25")),
        ("B-", ("4", "14", "25", "25")),
        ("CCC+", ("2", "11", "22", "22")),
        ("D", ("2", "11", "22", "22")),
        ("없음", ("2", "11", "22", "22")),
    ],
)
def test_credit_grades_match_source(grade: str, expected: tuple[str, ...]) -> None:
    table = _table()
    from src.app.services.evaluation_quant_local import find_local_credit_grade

    row = find_local_credit_grade(table, grade)
    assert row is not None
    assert tuple(str(score) for score in row.scores) == expected


def test_region_points_and_conditions_are_documented() -> None:
    table = _table()
    assert table.region_auto is True
    assert table.ability_includes_region is True
    notes = {
        band.band_key: {item.item_key: item.note or "" for item in band.items}
        for band in table.bands
    }
    assert "2점" in notes["under_200m"]["regional_participation"]
    assert "기초금액" in notes["under_200m"]["reputation"]
    assert "직접 입력" in notes["500m_1b"]["management"]
