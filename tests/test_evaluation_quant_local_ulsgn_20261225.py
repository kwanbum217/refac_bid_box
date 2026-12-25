"""울산·경남 청사관리 정량평가 배점표 회귀 시험.

기대값은 원문 배점표에서 손으로 옮겼습니다. 새 모듈은 시험 함수 안에서 import 해
기준 코드에서는 단언 실패로 떨어집니다.
"""

from __future__ import annotations

import importlib.util
from decimal import Decimal

import pytest

MODULE = "src.app.services.evaluation_quant_local_ulsgn"
ULSAN_GENERAL = "SERVC_LOCAL_ULSAN_20220810_ATTACH_01"
ULSAN_SIMPLE = "SERVC_LOCAL_ULSAN_20220810_SIMPLE_LABOR"
GN = "SERVC_LOCAL_GN_20230130_ATTACH_01"
BANDS = ("under_200m", "200m_500m", "500m_1b", "over_1b")


def _tables() -> dict:
    assert importlib.util.find_spec(MODULE) is not None
    from src.app.services.evaluation_quant_local_ulsgn import REGION_TABLES

    return REGION_TABLES


def _limits(rule_id: str, band_key: str) -> dict:
    band = next(band for band in _tables()[rule_id].bands if band.band_key == band_key)
    return {item.item_key: item for item in band.items}


def test_tables_match_registered_rules_and_total_100():
    tables = _tables()
    from src.app.services.evaluation_rules import quant_band_scored_limit_total
    from src.app.services.evaluation_rules_local import LOCAL_RULES

    assert set(tables) == {ULSAN_GENERAL, ULSAN_SIMPLE, GN}
    rules = {rule.rule_id: rule for rule in LOCAL_RULES}
    for rule_id, table in tables.items():
        assert table.source.startswith("data/sources/qualification/files/")
        assert tuple(band.band_key for band in table.bands) == BANDS
        for band in table.bands:
            assert quant_band_scored_limit_total(band) == Decimal("100"), (rule_id, band.band_key)
            limits = {item.item_key: item.limit for item in band.items}
            lower = {"under_200m": 0, "200m_500m": 2, "500m_1b": 5, "over_1b": 10}[band.band_key]
            price_band = next(
                row
                for row in rules[rule_id].price_bands
                if row.upper_bound is None or Decimal(lower * 100_000_000) < row.upper_bound
            )
            assert limits["price"] == price_band.max_price_score, (rule_id, band.band_key)


# 구간별 (이행실적, 경영상태, 지역, 신인도 가점 한도, 신인도 감점 한도, 근로조건, 가격)
@pytest.mark.parametrize(
    ("rule_id", "band_key", "expected"),
    [
        (ULSAN_GENERAL, "under_200m", (None, "10", None, "9.25", "-10", None, "90")),
        (ULSAN_GENERAL, "200m_500m", ("10", "15", "5", "7.25", "-10", None, "70")),
        (ULSAN_SIMPLE, "500m_1b", ("25", "20", "5", "7.25", "-10", None, "50")),
        (ULSAN_SIMPLE, "over_1b", ("35", "30", "5", "7.25", "-10", None, "30")),
        (GN, "under_200m", (None, "8", None, "4", "-2", "2", "90")),
        (GN, "200m_500m", ("15", "8", "5", "10.5", "-4", "2", "70")),
        (GN, "500m_1b", ("23", "20", "5", "10.5", "-4", "2", "50")),
        (GN, "over_1b", ("33", "30", "5", "10.5", "-4", "2", "30")),
    ],
)
def test_band_limits(rule_id, band_key, expected):
    limits = _limits(rule_id, band_key)
    keys = ("performance", "management", "regional_participation", "reputation")
    actual = [limits[key].limit if key in limits else None for key in keys]
    actual.insert(4, limits["reputation"].limit_min)
    actual += [limits[key].limit if key in limits else None for key in ("labor_plan", "price")]
    assert actual == [None if value is None else Decimal(value) for value in expected]


# 열은 2억 미만, 2억~5억, 5억~10억, 10억 이상 순서입니다.
@pytest.mark.parametrize(
    ("rule_id", "codes", "scores"),
    [
        (ULSAN_GENERAL, ("AAA", "A-", "BBB+", "BBB-"), ("10", "15", "20", "30")),
        (ULSAN_GENERAL, ("BB+", "BB0"), ("10", "15", "20", "29")),
        (ULSAN_SIMPLE, ("BB-",), ("9", "14", "19", "28")),
        (ULSAN_SIMPLE, ("B+", "B-"), ("8", "13", "18", "27")),
        (ULSAN_GENERAL, ("CCC+", "D", "없음"), ("6", "10", "15", "24")),
        (GN, ("AAA", "BBB-"), ("8", "8", "20", "30")),
        (GN, ("BB+", "BB0"), ("7.8", "7.8", "19", "29")),
        (GN, ("BB-",), ("7.6", "7.6", "18", "28")),
        (GN, ("B+", "B0", "B-"), ("7.4", "7.4", "17", "27")),
        (GN, ("CCC+", "C", "없음"), ("6", "6", "16", "26")),
    ],
)
def test_credit_grade_scores(rule_id, codes, scores):
    table = _tables()[rule_id]
    from src.app.services.evaluation_quant_local import find_local_credit_grade

    for code in codes:
        grade = find_local_credit_grade(table, code)
        assert grade is not None, code
        assert [grade.score_for(key) for key in BANDS] == [Decimal(s) for s in scores], code


def test_amount_boundaries_belong_to_upper_band():
    for table in _tables().values():
        for amount, expected in (
            (199_999_999, "under_200m"),
            (200_000_000, "200m_500m"),
            (500_000_000, "500m_1b"),
            (1_000_000_000, "over_1b"),
        ):
            band = next(
                band
                for band in table.bands
                if band.upper_bound is None or Decimal(amount) < band.upper_bound
            )
            assert band.band_key == expected


def test_region_auto_and_notes():
    tables = _tables()
    assert [tables[key].region_auto for key in (ULSAN_GENERAL, ULSAN_SIMPLE, GN)] == [
        True,
        True,
        False,
    ]
    assert not any(table.ability_includes_region for table in tables.values())
    assert "-6점" in _limits(ULSAN_SIMPLE, "200m_500m")["reputation"].note
    assert "-6점" not in _limits(ULSAN_GENERAL, "200m_500m")["reputation"].note
    assert "labor_plan" not in _limits(ULSAN_SIMPLE, "200m_500m")
    special = _limits(ULSAN_GENERAL, "under_200m")["reputation"].note
    assert "5년" in special
    assert "3년" in special
    assert "5점 또는 3점" in _limits(GN, "over_1b")["regional_participation"].note
