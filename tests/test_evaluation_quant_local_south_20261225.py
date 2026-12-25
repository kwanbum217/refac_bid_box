"""경남·부산 시·도 일반용역 정량평가 배점표 회귀 시험.

기대값은 원문 배점표에서 손으로 옮겼습니다. 새 심볼은 시험 함수 안에서 import 해
기준 코드에서는 단언 실패로 떨어집니다.
"""

from __future__ import annotations

import importlib.util
from decimal import Decimal

import pytest

_MODULE = "src.app.services.evaluation_quant_local_south"
GN = "SERVC_LOCAL_GN_20230105_ATTACH_01"
BUSAN = "SERVC_LOCAL_BUSAN_20250626_ATTACH_01"
BUSAN_SIMPLE = "SERVC_LOCAL_BUSAN_20250626_SIMPLE_LABOR"
BAND_KEYS = ("under_200m", "200m_500m", "500m_1b", "over_1b")


def _tables():
    assert importlib.util.find_spec(_MODULE) is not None
    from src.app.services.evaluation_quant_local_south import REGION_TABLES

    return REGION_TABLES


def _limits(rule_id: str, band_key: str) -> dict:
    band = next(b for b in _tables()[rule_id].bands if b.band_key == band_key)
    return {item.item_key: (item.limit, item.limit_min) for item in band.items}


def _d(value: str) -> Decimal:
    return Decimal(value)


def test_registered_rule_ids():
    assert set(_tables()) == {GN, BUSAN, BUSAN_SIMPLE}


@pytest.mark.parametrize(
    ("rule_id", "band_key", "performance", "management", "region", "bonus", "penalty", "price"),
    [
        (GN, "under_200m", None, "10", None, "4", "-2", "90"),
        (GN, "200m_500m", "10", "15", "5", "10.5", "-4", "70"),
        (GN, "500m_1b", "25", "20", "5", "10.5", "-4", "50"),
        (GN, "over_1b", "35", "30", "5", "10.5", "-4", "30"),
        (BUSAN, "under_200m", None, "10", None, "16.5", "-5", "90"),
        (BUSAN, "200m_500m", "10", "15", "5", "14.5", "-5", "70"),
        (BUSAN, "over_1b", "35", "30", "5", "14.5", "-5", "30"),
        (BUSAN_SIMPLE, "500m_1b", "25", "20", "5", "14.5", "-5", "50"),
    ],
)
def test_band_limits(rule_id, band_key, performance, management, region, bonus, penalty, price):
    limits = _limits(rule_id, band_key)
    assert limits["management"][0] == _d(management)
    assert limits["reputation"] == (_d(bonus), _d(penalty))
    assert limits["price"][0] == _d(price)
    for key, expected in (("performance", performance), ("regional_participation", region)):
        if expected is None:
            assert key not in limits
        else:
            assert limits[key][0] == _d(expected)
    assert "labor_plan" not in limits


@pytest.mark.parametrize(
    ("rule_id", "grade", "scores"),
    [
        (GN, "AAA", "10 15 20 30"),
        (GN, "BBB-", "10 15 20 30"),
        (GN, "BB+", "9.8 14.7 19 29"),
        (GN, "BB0", "9.8 14.7 19 29"),
        (GN, "BB-", "9.6 14.4 18 28"),
        (GN, "B-", "9.4 14 17 27"),
        (GN, "CCC+", "7 13 16 26"),
        (GN, "D", "7 13 16 26"),
        (GN, "없음", "7 13 16 26"),
        (BUSAN, "A-", "10 15 20 30"),
        (BUSAN, "BBB0", "10 15 20 30"),
        (BUSAN, "BBB-", "10 15 20 29.5"),
        (BUSAN, "BB0", "10 14.5 19.5 29"),
        (BUSAN, "BB-", "9 14 19 28"),
        (BUSAN, "B+", "8 13 18 27"),
        (BUSAN, "CCC", "6 10 15 24"),
        (BUSAN, "없음", "6 10 15 24"),
        (BUSAN_SIMPLE, "BBB-", "10 15 20 29.5"),
    ],
)
def test_credit_grade_scores(rule_id, grade, scores):
    table = _tables()[rule_id]
    from src.app.services.evaluation_quant_local import find_local_credit_grade

    found = find_local_credit_grade(table, grade)
    assert found is not None
    assert [found.score_for(key) for key in BAND_KEYS] == [_d(s) for s in scores.split()]


def test_bands_total_100_boundaries_and_rule_price_limits():
    tables = _tables()
    from src.app.services.evaluation_rules import quant_band_scored_limit_total
    from src.app.services.evaluation_rules_local import LOCAL_RULES

    rules = {rule.rule_id: rule for rule in LOCAL_RULES}
    for rule_id, table in tables.items():
        assert [band.band_key for band in table.bands] == list(BAND_KEYS)
        assert [band.upper_bound for band in table.bands] == [
            _d("200000000"),
            _d("500000000"),
            _d("1000000000"),
            None,
        ]
        for band in table.bands:
            assert quant_band_scored_limit_total(band) == _d("100"), (rule_id, band.band_key)
            price = (band.upper_bound or _d("2000000000")) - 1
            price_band = next(
                row
                for row in rules[rule_id].price_bands
                if row.upper_bound is None or price < row.upper_bound
            )
            limits = {item.item_key: item.limit for item in band.items}
            assert limits["price"] == price_band.max_price_score, (rule_id, band.band_key)


def test_region_automation_and_cap_scope():
    tables = _tables()
    assert (tables[GN].region_auto, tables[GN].ability_includes_region) == (False, True)
    for rule_id in (BUSAN, BUSAN_SIMPLE):
        assert (tables[rule_id].region_auto, tables[rule_id].ability_includes_region) == (
            True,
            False,
        )


def test_every_table_carries_source_and_manual_input_notes():
    for rule_id, table in _tables().items():
        assert "data/sources/qualification/files/" in table.source
        for band in table.bands:
            notes = {item.item_key: item.note or "" for item in band.items}
            assert "총점을 직접 입력" in notes["management"]
            assert ("확약서" in notes["reputation"]) == (rule_id == BUSAN_SIMPLE)
