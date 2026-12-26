"""전남·광주·전남광주·충남 폐기물처리용역 배점표의 항목 입력 계산 시험입니다."""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.app.api.v1.evaluations import _resolve_local_quant_inputs
from src.app.schemas.evaluations import QualificationInput
from src.app.services.evaluation_quant_local import LOCAL_QUANT_SCORE_TABLES
from src.app.services.evaluation_rules import select_quant_band

_PREFIX = "SERVC_LOCAL_"
_RULE_IDS = (
    "JEONNAM_20230302_ATTACH_4_1_4",
    "GWANGJU_20221115_ATTACH_1_3",
    "GWANGJU_20221115_ATTACH_1_3_METRO_330",
    "GWANGJU_20221115_ATTACH_1_3_METRO_350",
    "JNGJ_20260716_ATTACH_03",
    "JNGJ_20260716_ATTACH_04",
    "CHUNGNAM_20260713_ATTACH_03",
)


def _resolve(rule_id: str, price: int, grade: str, items: dict[str, float]):
    table = LOCAL_QUANT_SCORE_TABLES.get(_PREFIX + rule_id)
    assert table is not None, rule_id
    band, note = select_quant_band(table, price)
    assert band is not None, note
    qualification = QualificationInput(management_grade=grade, quant_items=items)
    return _resolve_local_quant_inputs(qualification, table, band)


def _total(rule_id: str, price: int, grade: str, items: dict[str, float]) -> Decimal:
    scores, violations, missing = _resolve(rule_id, price, grade, items)
    assert scores is not None, (violations, missing)
    return scores.performance + scores.labor_plan + scores.reputation


@pytest.mark.parametrize(
    ("rule_id", "price", "grade", "items", "expected"),
    [
        # 전남 5억 이상: 34 + BB- 26 + 기술 4 + 지역 4
        (
            "JEONNAM_20230302_ATTACH_4_1_4",
            600_000_000,
            "BB-",
            {"performance": 34, "technical_capacity": 4, "regional_participation": 4},
            "68",
        ),
        # 전남 1억 미만: B0 8
        ("JEONNAM_20230302_ATTACH_4_1_4", 90_000_000, "B0", {}, "8"),
        # 광주 1억~5억: 6 + BB- 9 + 4
        (
            "GWANGJU_20221115_ATTACH_1_3",
            400_000_000,
            "BB-",
            {"performance": 6, "technical_capacity": 4},
            "19",
        ),
        # 광주 지역제한 3.3억 규칙: 4억은 금액 이상 구간(28점 열)
        (
            "GWANGJU_20221115_ATTACH_1_3_METRO_330",
            400_000_000,
            "BB-",
            {"performance": 34, "technical_capacity": 4, "regional_participation": 4},
            "68",
        ),
        (
            "GWANGJU_20221115_ATTACH_1_3_METRO_350",
            340_000_000,
            "AAA",
            {"performance": 6, "technical_capacity": 3},
            "19",
        ),
        # 전남광주 2억 미만: CCC 2 + 기술 4 + 신인도 10 은 수행능력 한도 10 의 남는 4
        (
            "JNGJ_20260716_ATTACH_03",
            150_000_000,
            "CCC",
            {"technical_capacity": 4, "reputation": 10},
            "10",
        ),
        # 전남광주 생활폐기물 30억 이상: 28 + 10 + 10 + BB- 19 + 이행계획 2
        (
            "JNGJ_20260716_ATTACH_04",
            3_000_000_000,
            "BB-",
            {"performance": 28, "equipment": 10, "technical_capacity": 10, "labor_plan": 2},
            "69",
        ),
        # 충남 5억 이상: 17 + BBB+ 9.9 + 10 + 3 - 8
        (
            "CHUNGNAM_20260713_ATTACH_03",
            700_000_000,
            "BBB+",
            {
                "performance": 17,
                "technical_capacity": 10,
                "regional_participation": 3,
                "reputation": -8,
            },
            "31.9",
        ),
    ],
)
def test_items_add_up_to_non_price_score(rule_id, price, grade, items, expected):
    assert _total(rule_id, price, grade, items) == Decimal(expected)


@pytest.mark.parametrize("rule_id", _RULE_IDS)
def test_missing_items_are_named_and_over_limit_is_blocked(rule_id):
    scores, violations, missing = _resolve(rule_id, 600_000_000, "BBB0", {})
    assert scores is None
    assert not violations
    assert "이행실적" in missing

    _, violations, _ = _resolve(rule_id, 600_000_000, "BBB0", {"performance": 99})
    assert violations


def test_household_performance_under_500m_is_the_full_score_only():
    items = {"performance": 9, "equipment": 4, "technical_capacity": 4, "labor_plan": 2}
    scores, violations, _ = _resolve("JNGJ_20260716_ATTACH_04", 400_000_000, "BBB0", items)

    assert scores is None
    assert violations


def test_gwangju_does_not_assume_a_grade_for_missing_certificate():
    scores, violations, _ = _resolve("GWANGJU_20221115_ATTACH_1_3", 90_000_000, "없음", {})

    assert scores is None
    assert violations


@pytest.mark.parametrize("price", [400_000_000, 700_000_000])
def test_chungnam_2026_performance_note_uses_five_year_period(price):
    table = LOCAL_QUANT_SCORE_TABLES.get(_PREFIX + "CHUNGNAM_20260713_ATTACH_03")
    assert table is not None
    band, note = select_quant_band(table, price)
    assert band is not None, note
    performance = next(item for item in band.items if item.item_key == "performance")

    assert "최근 5년" in performance.note
    assert "소상공인" in performance.note
    assert "최근 3년" not in performance.note
