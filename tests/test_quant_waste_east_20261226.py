"""강원·전북·세종·대구·울산 폐기물처리용역 배점표를 원문 별표 값과 대조합니다.

근거: 강원 gwd/37662723039f 별표 2·3add1ab2e30f 별표 4, 전북 jeonbuk/0238c8e43939 별표 3,
세종 sejong/4e5dbb7cfbd2 별표 4·312733bfaf42 별표 6, 울산 ulsan/0a4c5d79ff9d 별표 2·3,
대구 daegu/7560ea7a13d3 별표 4·ed622ea10b74 별표 6.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.app.api.v1.evaluations import _resolve_local_quant_inputs
from src.app.schemas.evaluations import QualificationInput
from src.app.services.evaluation_quant_local import LOCAL_QUANT_SCORE_TABLES
from src.app.services.evaluation_rules import get_rule_by_id
from src.app.services.evaluation_rules_local import LOCAL_RULES

DAEGU_OLD = "SERVC_LOCAL_DAEGU_20220930_ATTACH_04"
DAEGU = "SERVC_LOCAL_DAEGU_20260511_ATTACH_04"
GANGWON = "SERVC_LOCAL_GANGWON_20230611_ATTACH_02"
JEONBUK = "SERVC_LOCAL_JEONBUK_20240118_ATTACH_03"
SEJONG = "SERVC_LOCAL_SEJONG_20251201_ATTACH_04"
ULSAN = "SERVC_LOCAL_ULSAN_20220810_ATTACH_02"
RULE_IDS = (DAEGU_OLD, DAEGU, GANGWON, JEONBUK, SEJONG, ULSAN)
BAND_PRICES = (100_000_000, 300_000_000, 700_000_000, 2_000_000_000, 4_000_000_000)


def _table(rule_id: str):
    assert rule_id in LOCAL_QUANT_SCORE_TABLES, f"{rule_id} 배점표가 없습니다."
    return LOCAL_QUANT_SCORE_TABLES[rule_id]


def _band(rule_id: str, price: int):
    return next(b for b in _table(rule_id).bands if b.upper_bound is None or price < b.upper_bound)


def _limits(rule_id: str, price: int) -> dict[str, str]:
    return {item.item_key: str(item.limit) for item in _band(rule_id, price).items}


def _resolve(rule_id: str, price: int, grade: str | None = "AAA", **items: float):
    return _resolve_local_quant_inputs(
        QualificationInput(quant_items=items, management_grade=grade),
        _table(rule_id),
        _band(rule_id, price),
    )


@pytest.mark.parametrize("rule_id", RULE_IDS)
def test_price_limit_matches_rule_and_items_total_100(rule_id: str) -> None:
    rule = get_rule_by_id(rule_id, LOCAL_RULES)
    for price in BAND_PRICES:
        limits = _limits(rule_id, price)
        expected = next(
            b.max_price_score
            for b in rule.price_bands
            if b.upper_bound is None or price < b.upper_bound
        )
        assert Decimal(limits["price"]) == expected, (rule_id, price)
        total = sum(Decimal(v) for k, v in limits.items() if k != "reputation")
        assert total == Decimal("100"), (rule_id, price)


@pytest.mark.parametrize(
    ("rule_id", "price", "expected"),
    [
        (DAEGU, 300_000_000, {"performance": "10", "regional_participation": "None"}),
        (DAEGU, 300_000_000, {"technical_capacity": "10", "price": "70", "reputation": "5.5"}),
        (DAEGU_OLD, 700_000_000, {"performance": "17", "regional_participation": "3"}),
        (GANGWON, 100_000_000, {"management": "10", "reputation": "6.5", "price": "90"}),
        (GANGWON, 300_000_000, {"performance": "10", "management": "15"}),
        (GANGWON, 700_000_000, {"performance": "25", "regional_participation": "5"}),
        (GANGWON, 2_000_000_000, {"performance": "35", "management": "30", "reputation": "4.5"}),
        (JEONBUK, 300_000_000, {"performance": "17", "regional_participation": "3"}),
        (JEONBUK, 700_000_000, {"performance": "26", "regional_participation": "4"}),
        (JEONBUK, 2_000_000_000, {"performance": "35", "regional_participation": "5"}),
        (JEONBUK, 2_000_000_000, {"reputation": "None"}),
        (SEJONG, 300_000_000, {"performance": "10", "technical_capacity": "10"}),
        (SEJONG, 300_000_000, {"regional_participation": "None", "price": "70"}),
        (SEJONG, 700_000_000, {"performance": "17", "regional_participation": "3"}),
        (ULSAN, 100_000_000, {"management": "10", "reputation": "9.25"}),
        (ULSAN, 300_000_000, {"performance": "15", "regional_participation": "5"}),
        (ULSAN, 2_000_000_000, {"performance": "45", "management": "20", "reputation": "7.25"}),
    ],
)
def test_band_limits_match_source(rule_id: str, price: int, expected: dict[str, str]) -> None:
    limits = _limits(rule_id, price)
    assert {key: limits.get(key, "None") for key in expected} == expected


@pytest.mark.parametrize(
    ("rule_id", "price", "group", "score"),
    [
        (DAEGU, 100_000_000, "BBB0", "9.6"),
        (DAEGU_OLD, 2_000_000_000, "CCC+이하", "7"),
        (GANGWON, 100_000_000, "BB-", "9"),
        (GANGWON, 700_000_000, "B+~B-", "18"),
        (GANGWON, 2_000_000_000, "BB+~BB0", "29"),
        (GANGWON, 2_000_000_000, "없음(미제출)", "24"),
        (JEONBUK, 300_000_000, "BB-", "9.6"),
        (JEONBUK, 700_000_000, "BB+~BB0", "19.4"),
        (JEONBUK, 2_000_000_000, "CCC+이하", "18"),
        (SEJONG, 100_000_000, "BBB+", "9.9"),
        (SEJONG, 2_000_000_000, "B+~B-", "9.4"),
        (SEJONG, 2_000_000_000, "CCC+이하", "7"),
        (ULSAN, 300_000_000, "BB-", "9"),
        (ULSAN, 700_000_000, "BB+~BB0", "20"),
        (ULSAN, 2_000_000_000, "BB+~BB0", "19"),
    ],
)
def test_credit_grade_scores_match_source(rule_id: str, price: int, group: str, score: str) -> None:
    band = _band(rule_id, price)
    grade = next(g for g in _table(rule_id).grades if g.grade_group == group)
    assert grade.score_for(band.band_key) == Decimal(score)


@pytest.mark.parametrize(
    ("rule_id", "price", "grade", "items", "expected"),
    [
        (GANGWON, 2_000_000_000, "BB-", {"performance": 31, "regional_participation": 4}, "63"),
        (JEONBUK, 700_000_000, "BBB0", {"performance": 20.8, "regional_participation": 3}, "43.8"),
        (
            SEJONG,
            700_000_000,
            "BBB-",
            {"performance": 15, "technical_capacity": 10, "regional_participation": 2},
            "36.7",
        ),
        (ULSAN, 300_000_000, "B0", {"performance": 12, "regional_participation": 5}, "25"),
    ],
)
def test_non_price_score_from_item_points(
    rule_id: str, price: int, grade: str, items: dict[str, float], expected: str
) -> None:
    scores, violations, missing = _resolve(rule_id, price, grade, **items)
    assert (violations, missing) == ([], [])
    assert scores is not None
    assert scores.performance == Decimal(expected)


def test_missing_items_are_named_and_over_limit_is_blocked() -> None:
    scores, violations, missing = _resolve(SEJONG, 700_000_000, grade=None)
    assert scores is None
    assert violations == []
    assert missing == [
        "이행실적",
        "기술능력(기술인력·기술보유)",
        "경영상태(신용평가등급)",
        "지역업체 참여도",
    ]

    _, violations, _ = _resolve(
        SEJONG, 700_000_000, performance=17, technical_capacity=11, regional_participation=3
    )
    assert [code for code, _ in violations] == ["QUANT_LIMIT_EXCEEDED"]


def test_reputation_bonus_stays_within_ability_limit() -> None:
    scores, violations, missing = _resolve(
        GANGWON, 2_000_000_000, performance=34, regional_participation=5, reputation=4.5
    )
    assert (violations, missing) == ([], [])
    assert scores is not None
    # 수행능력 한도 65(이행실적 35 + 경영상태 30) 중 64 를 채워 가점은 1 만 반영합니다.
    assert scores.reputation == Decimal("1")


def test_jeonbuk_has_no_reputation_item() -> None:
    scores, violations, _ = _resolve(
        JEONBUK, 2_000_000_000, performance=35, regional_participation=5, reputation=1
    )
    assert scores is None
    assert [code for code, _ in violations] == ["QUANT_ITEM_NOT_IN_TABLE"]


def test_sejong_household_waste_stays_unregistered() -> None:
    _table(SEJONG)
    assert "SERVC_LOCAL_SEJONG_20251201_ATTACH_4_2" not in LOCAL_QUANT_SCORE_TABLES


def test_daegu_region_is_inside_ability_limit_and_boundary_is_explained() -> None:
    scores, violations, missing = _resolve(
        DAEGU,
        700_000_000,
        performance=17,
        technical_capacity=10,
        regional_participation=1,
        reputation=5.5,
    )
    assert (violations, missing) == ([], [])
    assert scores is not None
    # 수행능력 한도 40(17+10+10+3) 중 38 을 채워 가점은 2 만 반영합니다.
    assert scores.reputation == Decimal("2")
    for item in _band(DAEGU, 300_000_000).items:
        if item.item_key != "price":
            assert "5억원으로 계산" in item.note, item.item_key
