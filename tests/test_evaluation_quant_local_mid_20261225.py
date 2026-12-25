"""강원·충남·대전 시·도 정량평가 배점표 회귀 시험.

기대값은 원문 배점표에서 손으로 옮겼습니다. 새 모듈은 시험 함수 안에서 import 해
기준 코드에서는 단언 실패로 떨어집니다.
"""

from __future__ import annotations

import importlib
import importlib.util
from decimal import Decimal

import pytest

_MODULE = "src.app.services.evaluation_quant_local_mid"

_GANGWON = "SERVC_LOCAL_GANGWON_20230611_ATTACH_01"
_GANGWON_SIMPLE = "SERVC_LOCAL_GANGWON_20230611_SIMPLE_LABOR"
_CHUNGNAM_2019 = "SERVC_LOCAL_CHUNGNAM_20200201_ATTACH_01"
_CHUNGNAM_2021 = "SERVC_LOCAL_CHUNGNAM_20211201_ATTACH_01"
_CHUNGNAM_2026 = "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01"
_DAEJEON = "SERVC_LOCAL_DAEJEON_20260101_ATTACH_01"
_DAEJEON_SIMPLE = "SERVC_LOCAL_DAEJEON_20260101_SIMPLE_LABOR"
_RULE_IDS = (
    _GANGWON,
    _GANGWON_SIMPLE,
    _CHUNGNAM_2019,
    _CHUNGNAM_2021,
    _CHUNGNAM_2026,
    _DAEJEON,
    _DAEJEON_SIMPLE,
)


def _tables():
    assert importlib.util.find_spec(_MODULE) is not None, "강원·충남·대전 배점표가 없습니다"
    return importlib.import_module(_MODULE).REGION_TABLES


def _limits(rule_id: str, band_key: str) -> dict[str, str]:
    band = next(b for b in _tables()[rule_id].bands if b.band_key == band_key)
    return {item.item_key: str(item.limit) for item in band.items}


def _expected(performance, management, region, labor, reputation, price) -> dict[str, str]:
    values = {
        "performance": performance,
        "management": management,
        "regional_participation": region,
        "labor_plan": labor,
        "reputation": reputation,
        "price": price,
    }
    return {key: value for key, value in values.items() if value is not None}


@pytest.mark.parametrize(
    ("rule_id", "band_key", "expected"),
    [
        (_GANGWON, "under_200m", _expected(None, "10", None, None, "6.5", "90")),
        (_GANGWON, "over_1b", _expected("35", "30", "5", None, "4.5", "30")),
        (_GANGWON_SIMPLE, "200m_500m", _expected("10", "15", "3", "2", "4.5", "70")),
        (_GANGWON_SIMPLE, "500m_1b", _expected("25", "20", "3", "2", "4.5", "50")),
        (_CHUNGNAM_2019, "200m_500m", _expected(None, "25", None, "5", "4.25", "70")),
        (_CHUNGNAM_2019, "500m_1b", _expected("7", "25", "3", "5", "4.25", "60")),
        (_CHUNGNAM_2021, "under_200m", _expected(None, "25", None, "5", "4.25", "70")),
        (_CHUNGNAM_2021, "over_1b", _expected("7", "25", "3", "5", "4.25", "60")),
        (_CHUNGNAM_2026, "under_200m", _expected(None, "25", None, "5", "4.25", "70")),
        (_CHUNGNAM_2026, "over_1b", _expected("7", "25", "3", "5", "4.25", "60")),
        (_DAEJEON, "under_200m", _expected(None, "10", None, None, "11", "90")),
        (_DAEJEON, "500m_1b", _expected("25", "20", "5", None, "10", "50")),
        (_DAEJEON_SIMPLE, "under_200m", _expected(None, "8", None, "2", "11", "90")),
        (_DAEJEON_SIMPLE, "200m_500m", _expected("12", "10", "5", "3", "10", "70")),
        (_DAEJEON_SIMPLE, "over_1b", _expected("32", "30", "5", "3", "10", "30")),
    ],
)
def test_band_limits_match_source(rule_id, band_key, expected):
    assert _limits(rule_id, band_key) == expected


def test_every_band_totals_one_hundred_and_matches_registered_price_limit():
    tables = _tables()
    assert set(tables) == set(_RULE_IDS)

    from src.app.services.evaluation_rules_local import LOCAL_RULES

    rules = {rule.rule_id: rule for rule in LOCAL_RULES}
    for rule_id, table in tables.items():
        assert [b.band_key for b in table.bands] == [
            "under_200m",
            "200m_500m",
            "500m_1b",
            "over_1b",
        ]
        for band in table.bands:
            total = sum(item.limit for item in band.items if item.item_key != "reputation")
            assert total == Decimal("100"), f"{rule_id} {band.band_key}"
            price = next(item.limit for item in band.items if item.item_key == "price")
            # 구간 안의 대표 추정가격으로 등록 규칙의 가격 배점을 찾습니다.
            amount = {
                "under_200m": 100_000_000,
                "200m_500m": 300_000_000,
                "500m_1b": 700_000_000,
                "over_1b": 2_000_000_000,
            }[band.band_key]
            assert price == _registered_price_limit(rules[rule_id], amount), rule_id


def _registered_price_limit(rule, amount: int) -> Decimal:
    for band in rule.price_bands:
        if band.upper_bound is None or amount < band.upper_bound:
            return band.max_price_score
    raise AssertionError(f"{rule.rule_id} 에 {amount} 구간이 없습니다")


# 열 순서: 2억 미만, 2억~5억, 5억~10억, 10억 이상
_GANGWON_SCORES = {
    ("AAA", "BBB-"): ("10", "15", "20", "30"),
    ("BB+", "BB0"): ("10", "15", "20", "29"),
    ("BB-",): ("9", "14", "19", "28"),
    ("B+", "B0", "B-"): ("8", "13", "18", "27"),
    ("CCC+", "D", "없음"): ("6", "10", "15", "24"),
}
_CHUNGNAM_SCORES = {
    ("AAA", "A-"): ("25",) * 4,
    ("BBB+",): ("24.8",) * 4,
    ("BBB0",): ("24.7",) * 4,
    ("BBB-",): ("24.6",) * 4,
    ("BB+", "BB0"): ("24.5",) * 4,
    ("BB-",): ("24.3",) * 4,
    ("B+", "B-"): ("24",) * 4,
    ("CCC+", "D", "없음"): ("20",) * 4,
}
_DAEJEON_SCORES = {
    ("AAA", "BBB-", "BB0"): ("10", "10", "20", "30"),
    ("BB-",): ("9", "9", "19", "29"),
    ("B+", "B-"): ("8", "8", "18", "28"),
    ("CCC+", "없음"): ("6", "6", "15", "24"),
}
_DAEJEON_SIMPLE_SCORES = {
    ("AAA", "BBB-", "BB0"): ("8", "10", "20", "30"),
    ("BB-",): ("7", "9", "19", "29"),
    ("B+", "B-"): ("6", "8", "18", "28"),
    ("CCC+", "없음"): ("5", "6", "15", "24"),
}


@pytest.mark.parametrize(
    ("rule_id", "scores"),
    [
        (_GANGWON, _GANGWON_SCORES),
        (_GANGWON_SIMPLE, _GANGWON_SCORES),
        (_CHUNGNAM_2019, _CHUNGNAM_SCORES),
        (_CHUNGNAM_2021, _CHUNGNAM_SCORES),
        (_CHUNGNAM_2026, _CHUNGNAM_SCORES),
        (_DAEJEON, _DAEJEON_SCORES),
        (_DAEJEON_SIMPLE, _DAEJEON_SIMPLE_SCORES),
    ],
)
def test_credit_grade_scores_match_source(rule_id, scores):
    table = _tables()[rule_id]

    from src.app.services.evaluation_quant_local import find_local_credit_grade

    for codes, expected in scores.items():
        for code in codes:
            grade = find_local_credit_grade(table, code)
            assert grade is not None, f"{rule_id} {code}"
            assert [str(value) for value in grade.scores] == list(expected), f"{rule_id} {code}"


@pytest.mark.parametrize(
    ("rule_id", "region_auto", "ability_includes_region", "penalty"),
    [
        (_GANGWON, True, False, "-2"),
        (_GANGWON_SIMPLE, True, False, "-2"),
        (_CHUNGNAM_2019, True, True, "-5"),
        (_CHUNGNAM_2021, True, True, "-5"),
        (_CHUNGNAM_2026, True, False, "-5"),
        (_DAEJEON, False, False, "-3"),
        (_DAEJEON_SIMPLE, False, False, "-3"),
    ],
)
def test_region_flags_and_penalty_match_source(
    rule_id, region_auto, ability_includes_region, penalty
):
    table = _tables()[rule_id]

    assert table.region_auto is region_auto
    assert table.ability_includes_region is ability_includes_region
    for band in table.bands:
        item = next(i for i in band.items if i.item_key == "reputation")
        assert str(item.limit_min) == penalty
        assert table.source.startswith("data/sources/qualification/files/")


@pytest.mark.parametrize(
    ("price", "band_key"),
    [
        (199_999_999, "under_200m"),
        (200_000_000, "200m_500m"),
        (499_999_999, "200m_500m"),
        (500_000_000, "500m_1b"),
        (999_999_999, "500m_1b"),
        (1_000_000_000, "over_1b"),
    ],
)
def test_amount_boundaries(price, band_key):
    for rule_id, table in _tables().items():
        band = next(b for b in table.bands if b.upper_bound is None or price < int(b.upper_bound))
        assert band.band_key == band_key, rule_id
