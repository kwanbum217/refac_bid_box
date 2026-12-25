"""전북 별표 1, 광주 별표 1-1 정량평가 배점표 시험.

기대값은 원문 배점표에서 손으로 옮겼습니다. 새 모듈은 시험 함수 안에서 import 해
기준 코드에서는 단언 실패로 떨어집니다.
"""

from __future__ import annotations

import importlib
import importlib.util
from decimal import Decimal

import pytest

from src.app.services.evaluation_rules_local import LOCAL_RULES

MODULE = "src.app.services.evaluation_quant_local_jbgj"
JB_GENERAL = "SERVC_LOCAL_JEONBUK_20240118_ATTACH_01"
JB_SIMPLE = "SERVC_LOCAL_JEONBUK_20240118_SIMPLE_LABOR"
GJ = "SERVC_LOCAL_GWANGJU_20221115_ATTACH_1_1"
RULE_IDS = (JB_GENERAL, JB_SIMPLE, GJ)
BAND_KEYS = ("under_200m", "200m_500m", "500m_1b", "over_1b")

PERF, MGMT, REGION = "performance", "management", "regional_participation"
LABOR, REP, PRICE = "labor_plan", "reputation", "price"

_JB_EXPECTED = {
    "under_200m": {MGMT: "10", REP: "5.5", PRICE: "90"},
    "200m_500m": {PERF: "7", MGMT: "20", REGION: "3", REP: "5.5", PRICE: "70"},
    "500m_1b": {PERF: "20", MGMT: "26", REGION: "4", REP: "5.5", PRICE: "50"},
    "over_1b": {PERF: "35", MGMT: "30", REGION: "5", REP: "5.5", PRICE: "30"},
}
_GJ_LARGE = {PERF: "16", MGMT: "28", REGION: "4", LABOR: "2", REP: "6.0", PRICE: "50"}
_GJ_EXPECTED = {
    "under_200m": {MGMT: "8", LABOR: "2", REP: "7.0", PRICE: "90"},
    "200m_500m": {PERF: "8", MGMT: "16", REGION: "4", LABOR: "2", REP: "6.0", PRICE: "70"},
    "500m_1b": _GJ_LARGE,
    "over_1b": _GJ_LARGE,
}
EXPECTED = {JB_GENERAL: _JB_EXPECTED, JB_SIMPLE: _JB_EXPECTED, GJ: _GJ_EXPECTED}

# 점수 열은 2억 미만, 2억~5억, 5억~10억, 10억 이상 순서입니다.
_JB_GRADES = {
    "BBB-": ("10", "20", "26", "30"),
    "BB+": ("9.8", "19.5", "25.2", "29.4"),
    "BB-": ("9.6", "19", "24.4", "28.8"),
    "B-": ("9.4", "18.5", "23.6", "28.2"),
    "CCC+": ("6", "18", "23", "24"),
}
_GJ_GRADES = {
    "BBB-": ("8", "16", "28", "28"),
    "BB+": ("8", "16", "27", "27"),
    "BB-": ("7", "15", "26", "26"),
    "B-": ("6", "14", "25", "25"),
    "CCC+": ("5", "11", "22", "22"),
}
GRADES = {JB_GENERAL: _JB_GRADES, JB_SIMPLE: _JB_GRADES, GJ: _GJ_GRADES}

_ALL_CODES = {
    "BBB-": ("AAA", "AA+", "AA0", "AA-", "A+", "A0", "A-", "BBB+", "BBB0", "BBB", "BBB-"),
    "BB+": ("BB+", "BB0", "BB"),
    "BB-": ("BB-",),
    "B-": ("B+", "B0", "B", "B-"),
    "CCC+": ("CCC+", "CCC", "CCC-", "CC", "C", "D"),
}


def _tables():
    assert importlib.util.find_spec(MODULE) is not None, "전북·광주 배점표 모듈이 없습니다."
    return importlib.import_module(MODULE).REGION_TABLES


def _items(table, band_key):
    band = next(band for band in table.bands if band.band_key == band_key)
    return {item.item_key: item for item in band.items}


def test_region_tables_cover_only_target_rules():
    assert set(_tables()) == set(RULE_IDS)


@pytest.mark.parametrize("rule_id", RULE_IDS)
def test_band_limits_match_source_and_sum_to_100(rule_id):
    table = _tables()[rule_id]
    assert tuple(band.band_key for band in table.bands) == BAND_KEYS
    assert tuple(band.upper_bound for band in table.bands) == (
        Decimal("200000000"),
        Decimal("500000000"),
        Decimal("1000000000"),
        None,
    )
    for band in table.bands:
        limits = {item.item_key: item.limit for item in band.items}
        expected = EXPECTED[rule_id][band.band_key]
        assert limits == {key: Decimal(value) for key, value in expected.items()}
        assert band.total_limit == Decimal("100")
        assert sum(value for key, value in limits.items() if key != REP) == Decimal("100")


@pytest.mark.parametrize("rule_id", RULE_IDS)
def test_price_points_match_registered_rule(rule_id):
    table = _tables()[rule_id]
    rule = next(rule for rule in LOCAL_RULES if rule.rule_id == rule_id)
    for amount, band_key in (
        ("199999999", "under_200m"),
        ("200000000", "200m_500m"),
        ("499999999", "200m_500m"),
        ("500000000", "500m_1b"),
        ("999999999", "500m_1b"),
        ("1000000000", "over_1b"),
    ):
        price_band = next(
            band
            for band in rule.price_bands
            if band.upper_bound is None or Decimal(amount) < band.upper_bound
        )
        assert _items(table, band_key)[PRICE].limit == price_band.max_price_score


@pytest.mark.parametrize("rule_id", RULE_IDS)
def test_every_credit_grade_scores(rule_id):
    from src.app.services.evaluation_quant_local import find_local_credit_grade

    table = _tables()[rule_id]
    for group, codes in _ALL_CODES.items():
        for code in codes:
            grade = find_local_credit_grade(table, code)
            assert grade is not None, code
            scores = tuple(grade.score_for(band_key) for band_key in BAND_KEYS)
            assert scores == tuple(Decimal(value) for value in GRADES[rule_id][group]), code
    # 두 지역 원문에는 등급이 없는 업체의 점수가 없어 점수를 가정하지 않습니다.
    assert find_local_credit_grade(table, "없음") is None


@pytest.mark.parametrize("rule_id", RULE_IDS)
def test_region_is_entered_by_user(rule_id):
    from src.app.services.evaluation_quant_local import apply_notice_facts

    table = _tables()[rule_id]
    assert table.region_auto is False
    assert table.is_institution is True
    raw = {"cmmnSpldmdMethdNm": "공동수급불허"}
    assert apply_notice_facts(table, raw) is table


@pytest.mark.parametrize(
    ("rule_id", "includes_region", "penalty"),
    [(JB_GENERAL, True, "-15"), (JB_SIMPLE, True, "-15"), (GJ, False, "-3")],
)
def test_reputation_range(rule_id, includes_region, penalty):
    table = _tables()[rule_id]
    assert table.ability_includes_region is includes_region
    for band_key in BAND_KEYS:
        assert _items(table, band_key)[REP].limit_min == Decimal(penalty)


@pytest.mark.parametrize(
    ("rule_id", "band_key", "ladder"),
    [
        (JB_GENERAL, "200m_500m", "7/6.5/6/5.5/5"),
        (JB_GENERAL, "500m_1b", "20/18/16/14/12"),
        (JB_GENERAL, "over_1b", "35/31/27/23/20"),
        (GJ, "200m_500m", "8/6.9/5.8/4.8"),
        (GJ, "over_1b", "16/13.9/11.8/9.6"),
    ],
)
def test_performance_ladder_and_sources(rule_id, band_key, ladder):
    table = _tables()[rule_id]
    item = _items(table, band_key)[PERF]
    assert ladder in item.note
    assert item.source == table.source
    assert "data/sources/qualification/files/" in table.source
