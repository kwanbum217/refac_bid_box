"""세종 생활폐기물처리용역(별표 4의2)의 40억원 경계와 배점표를 원문과 대조합니다.

근거: sejong/c56401ffa014 별표 4의2, 312733bfaf42 별표 6, 41f747eeda59 별표 7.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.app.api.v1.evaluations import _resolve_local_quant_inputs
from src.app.schemas.evaluations import QualificationInput
from src.app.services.evaluation_flat_zones import flat_zone_for
from src.app.services.evaluation_quant_local import LOCAL_QUANT_SCORE_TABLES
from src.app.services.evaluation_rules import get_rule_by_id, select_quant_band
from src.app.services.evaluation_rules_local import LOCAL_RULES

RULE_ID = "SERVC_LOCAL_SEJONG_20251201_ATTACH_4_2"
BOUNDARY = 4_000_000_000


def _table():
    assert RULE_ID in LOCAL_QUANT_SCORE_TABLES, f"{RULE_ID} 배점표가 없습니다."
    return LOCAL_QUANT_SCORE_TABLES[RULE_ID]


def _band(price: int):
    band, _ = select_quant_band(_table(), price, "적격심사 추정가격 5억원 이상")
    assert band is not None
    return band


def _resolve(price: int, grade: str | None = "AAA", **items: float):
    return _resolve_local_quant_inputs(
        QualificationInput(quant_items=items, management_grade=grade), _table(), _band(price)
    )


@pytest.mark.parametrize(
    ("price", "max_score"),
    [
        (499_999_999, "70"),
        (500_000_000, "70"),
        (3_600_000_000, "70"),
        (BOUNDARY - 1, "70"),
        (BOUNDARY, "60"),
    ],
)
def test_rule_price_score_boundary_is_4_billion(price: int, max_score: str) -> None:
    rule = get_rule_by_id(RULE_ID, LOCAL_RULES)
    band = next(b for b in rule.price_bands if b.upper_bound is None or price < b.upper_bound)
    assert band.max_price_score == Decimal(max_score)


def test_flat_zone_boundary_matches_rule() -> None:
    rule = get_rule_by_id(RULE_ID, LOCAL_RULES)
    bounds = [band.upper_bound for band in rule.price_bands]
    assert bounds == [Decimal(BOUNDARY), None]
    for upper, expected in zip(bounds, ("55", "45"), strict=True):
        zone = flat_zone_for(RULE_ID, upper)
        assert zone is not None
        assert str(zone.flat_score) == expected


@pytest.mark.parametrize(
    ("price", "expected"),
    [
        (
            3_600_000_000,
            {
                "performance": "10",
                "management": "12",
                "regional_participation": "3",
                "labor_plan": "5",
                "reputation": "5.25",
                "price": "70",
            },
        ),
        (
            BOUNDARY,
            {
                "performance": "17",
                "management": "15",
                "regional_participation": "3",
                "labor_plan": "5",
                "reputation": "5.25",
                "price": "60",
            },
        ),
    ],
)
def test_band_limits_match_source_and_total_100(price: int, expected: dict[str, str]) -> None:
    items = {item.item_key: item for item in _band(price).items}
    assert {key: str(item.limit) for key, item in items.items()} == expected
    assert items["reputation"].limit_min == Decimal("-5")
    assert sum(item.limit for key, item in items.items() if key != "reputation") == 100


@pytest.mark.parametrize(
    ("price", "group", "score"),
    [
        (600_000_000, "AAA~A-", "12"),
        (600_000_000, "BBB+", "11.9"),
        (600_000_000, "BB-", "11.5"),
        (600_000_000, "CCC+이하", "11"),
        (BOUNDARY, "AAA~A-", "15"),
        (BOUNDARY, "BBB0", "14.8"),
        (BOUNDARY, "B+~B-", "14.4"),
        (BOUNDARY, "없음(미제출)", "12"),
    ],
)
def test_credit_grade_scores_match_source(price: int, group: str, score: str) -> None:
    band = _band(price)
    grade = next(g for g in _table().grades if g.grade_group == group)
    assert grade.score_for(band.band_key) == Decimal(score)


@pytest.mark.parametrize(
    ("price", "items", "expected"),
    [
        (3_600_000_000, {"performance": 9, "regional_participation": 2}, "22.8"),
        (BOUNDARY, {"performance": 15, "regional_participation": 2}, "31.8"),
    ],
)
def test_non_price_score_from_item_points(
    price: int, items: dict[str, float], expected: str
) -> None:
    scores, violations, missing = _resolve(price, "BBB0", labor_plan=5, **items)
    assert (violations, missing) == ([], [])
    assert scores is not None
    assert scores.performance == Decimal(expected)
    assert scores.labor_plan == Decimal("5")


def test_full_marks_total_is_non_price_part_of_100() -> None:
    scores, violations, missing = _resolve(
        BOUNDARY, performance=17, regional_participation=3, labor_plan=5, reputation=5.25
    )
    assert (violations, missing) == ([], [])
    assert scores is not None
    assert scores.performance + scores.labor_plan == Decimal("40")
    # 수행능력 배점한도를 넘는 가점은 반영하지 않습니다.
    assert scores.reputation == Decimal("0")


def test_missing_items_are_named_not_assumed() -> None:
    scores, violations, missing = _resolve(BOUNDARY, grade=None)
    assert scores is None
    assert violations == []
    assert missing == [
        "이행실적",
        "경영상태(신용평가등급)",
        "지역업체 참여도",
        "근로조건 이행계획의 적정성",
    ]
