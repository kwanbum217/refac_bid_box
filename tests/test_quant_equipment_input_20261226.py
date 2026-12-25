"""수집·운반차량 확보와 기술능력을 입력받는 시·도 배점표를 원문 별표 값과 대조합니다.

근거: 경상남도 공고 제2023-2207호 별표 1(gn_household/bd9be9f67975), 울산광역시 일반용역
세부기준 별표 1-1·3·5(ulsan/0e673b450ec3), 충청남도 별표 3·6(chungnam/82677fa16f68),
대전광역시 공고 제2025-9528호 별표 1-3·2·3·4(daejeon/6cfe2e0ddf33).
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.app.api.v1.evaluations import _resolve_local_quant_inputs
from src.app.schemas.evaluations import QualificationInput
from src.app.services.evaluation_quant_local import LOCAL_QUANT_SCORE_TABLES
from src.app.services.evaluation_rules import get_rule_by_id
from src.app.services.evaluation_rules_local import GN_HOUSEHOLD_SIMPLE_RULES, LOCAL_RULES

GN = "SERVC_LOCAL_GN_20240101_HOUSEHOLD"
GN_SIMPLE = "SERVC_LOCAL_GN_20240101_HOUSEHOLD_SIMPLE"
ULSAN = "SERVC_LOCAL_ULSAN_20220810_ATTACH_1_1"
CHUNGNAM = "SERVC_LOCAL_CHUNGNAM_20200201_ATTACH_03"
DAEJEON = "SERVC_LOCAL_DAEJEON_20260101_ATTACH_1_3"
RULE_IDS = (GN, GN_SIMPLE, ULSAN, CHUNGNAM, DAEJEON)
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
def test_price_limit_matches_rule_price_bands(rule_id: str) -> None:
    rule = get_rule_by_id(rule_id, LOCAL_RULES + GN_HOUSEHOLD_SIMPLE_RULES)
    for price in BAND_PRICES:
        expected = next(
            b.max_price_score
            for b in rule.price_bands
            if b.upper_bound is None or price < b.upper_bound
        )
        assert Decimal(_limits(rule_id, price)["price"]) == expected, (rule_id, price)


@pytest.mark.parametrize("rule_id", RULE_IDS)
def test_items_add_up_to_100_without_reputation(rule_id: str) -> None:
    for price in BAND_PRICES:
        limits = _limits(rule_id, price)
        total = sum(Decimal(v) for k, v in limits.items() if k != "reputation")
        assert total == Decimal("100"), (rule_id, price)


@pytest.mark.parametrize(
    ("rule_id", "price", "expected"),
    [
        (GN, 100_000_000, {"performance": "8", "equipment": "12", "management": "10"}),
        (GN, 300_000_000, {"performance": "12", "equipment": "18", "management": "10"}),
        (GN, 700_000_000, {"performance": "15", "equipment": "20", "management": "15"}),
        (GN, 2_000_000_000, {"performance": "20", "equipment": "30", "management": "20"}),
        (GN_SIMPLE, 2_000_000_000, {"equipment": "30", "price": "30"}),
        (ULSAN, 100_000_000, {"performance": "10", "equipment": "5", "management": "10"}),
        (ULSAN, 700_000_000, {"performance": "20", "equipment": "10", "management": "15"}),
        (ULSAN, 2_000_000_000, {"performance": "30", "equipment": "15", "management": "20"}),
        (CHUNGNAM, 300_000_000, {"performance": "10", "technical_capacity": "10"}),
        (CHUNGNAM, 700_000_000, {"performance": "17", "regional_participation": "3"}),
        (DAEJEON, 100_000_000, {"management": "10", "technical_capacity": "None"}),
        (DAEJEON, 300_000_000, {"performance": "11", "technical_capacity": "4"}),
        (DAEJEON, 2_000_000_000, {"performance": "31", "technical_capacity": "4"}),
    ],
)
def test_band_limits_match_source(rule_id: str, price: int, expected: dict[str, str]) -> None:
    limits = _limits(rule_id, price)
    assert {key: limits.get(key, "None") for key in expected} == expected


@pytest.mark.parametrize(
    ("rule_id", "price", "group", "score"),
    [
        (GN, 100_000_000, "BBB+", "9.8"),
        (GN, 700_000_000, "CCC+이하", "11"),
        (GN, 2_000_000_000, "BB+~BB0", "19.2"),
        (ULSAN, 100_000_000, "BB-", "9.5"),
        (ULSAN, 700_000_000, "B+~B-", "13"),
        (ULSAN, 2_000_000_000, "없음(미제출)", "16"),
        (CHUNGNAM, 700_000_000, "BBB0", "9.8"),
        (CHUNGNAM, 100_000_000, "CCC+이하", "7"),
        (DAEJEON, 2_000_000_000, "BB-", "29"),
    ],
)
def test_credit_grade_scores_match_source(rule_id: str, price: int, group: str, score: str) -> None:
    band = _band(rule_id, price)
    grade = next(g for g in _table(rule_id).grades if g.grade_group == group)
    assert grade.score_for(band.band_key) == Decimal(score)


def test_gyeongnam_household_non_price_score_from_source_points() -> None:
    scores, violations, missing = _resolve(GN, 2_000_000_000, performance=18.7, equipment=28)
    assert (violations, missing) == ([], [])
    assert scores is not None
    assert scores.performance == Decimal("66.7")
    assert scores.management == Decimal("20")


def test_ulsan_non_price_score_includes_vehicle_and_region() -> None:
    scores, violations, missing = _resolve(
        ULSAN, 2_000_000_000, performance=28.5, equipment=13.5, regional_participation=5
    )
    assert (violations, missing) == ([], [])
    assert scores is not None
    assert scores.performance == Decimal("67.0")


@pytest.mark.parametrize(
    ("rule_id", "price", "items", "total"),
    [
        (
            CHUNGNAM,
            700_000_000,
            {"performance": 15, "technical_capacity": 10, "regional_participation": 3},
            "38",
        ),
        (
            DAEJEON,
            700_000_000,
            {"performance": 19, "technical_capacity": 3, "regional_participation": 5},
            "47",
        ),
    ],
)
def test_technical_capacity_is_added(
    rule_id: str, price: int, items: dict[str, float], total: str
) -> None:
    scores, violations, missing = _resolve(rule_id, price, **items)
    assert (violations, missing) == ([], [])
    assert scores is not None
    assert scores.performance == Decimal(total)


@pytest.mark.parametrize(
    ("rule_id", "item_key", "name"),
    [
        (GN, "equipment", "수집·운반차량 확보"),
        (ULSAN, "equipment", "수집·운반차량 확보"),
        (CHUNGNAM, "technical_capacity", "기술능력(기술인력·기술보유)"),
    ],
)
def test_missing_new_item_is_requested_by_name(rule_id: str, item_key: str, name: str) -> None:
    others = {"performance": 1, "regional_participation": 1}
    others = {k: v for k, v in others.items() if k in _limits(rule_id, 700_000_000)}
    scores, violations, missing = _resolve(rule_id, 700_000_000, **others)
    assert scores is None
    assert violations == []
    assert missing == [name]


@pytest.mark.parametrize(
    ("rule_id", "item_key", "value"),
    [(GN, "equipment", 30.1), (ULSAN, "equipment", 11), (CHUNGNAM, "technical_capacity", 11)],
)
def test_new_item_over_limit_is_blocked(rule_id: str, item_key: str, value: float) -> None:
    price = 2_000_000_000 if rule_id == GN else 700_000_000
    items = {"performance": 1, item_key: value}
    scores, violations, _ = _resolve(rule_id, price, **items)
    assert scores is None
    assert [code for code, _ in violations] == ["QUANT_LIMIT_EXCEEDED"]


def test_reputation_bonus_cap_counts_new_item_limit_and_score() -> None:
    scores, _, _ = _resolve(GN, 700_000_000, performance=15, equipment=19, reputation=3)
    assert scores is not None
    assert scores.reputation == Decimal("1")
    scores, _, _ = _resolve(GN, 700_000_000, performance=15, equipment=16, reputation=3)
    assert scores is not None
    assert scores.reputation == Decimal("3")


def test_new_item_is_blocked_on_table_without_it() -> None:
    for item_key in ("equipment", "technical_capacity"):
        scores, violations, _ = _resolve(
            "SERVC_LOCAL_ULSAN_20220810_ATTACH_01", 700_000_000, **{item_key: 1.0}
        )
        assert scores is None
        assert "QUANT_ITEM_NOT_IN_TABLE" in [code for code, _ in violations]
    daejeon_low = _resolve(DAEJEON, 100_000_000, technical_capacity=1)
    assert daejeon_low[0] is None
    assert "QUANT_ITEM_NOT_IN_TABLE" in [code for code, _ in daejeon_low[1]]
