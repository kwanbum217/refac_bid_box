"""배점표가 없던 시·도 규칙의 배점표를 원문 별표 값과 대조합니다.

근거: 경상북도 예규 제1568호 별표 1·2 와 제1559호 별표 5·6·7, 대전광역시 공고 제2024-2호 별표
1-1·1-4·2·3·7·8(공고 첨부 전문), 경기도 예규 제748호 별표 1-2·1-3·1-4·2.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.app.services.evaluation_quant_local import LOCAL_QUANT_SCORE_TABLES
from src.app.services.evaluation_rules import get_rule_by_id
from src.app.services.evaluation_rules_local import LOCAL_RULES

GB_GENERAL = "SERVC_LOCAL_GB_20241212_ATTACH_01"
GB_SIMPLE = "SERVC_LOCAL_GB_20241212_ATTACH_02"
DJ_GENERAL = "SERVC_LOCAL_DAEJEON_20240120_ATTACH_01"
DJ_SIMPLE = "SERVC_LOCAL_DAEJEON_20240120_SIMPLE_LABOR"
GG_SW = "SERVC_LOCAL_GG_20250808_ATTACH_1_2"
GG_WASTE = "SERVC_LOCAL_GG_20250808_ATTACH_1_3"
GG_LAND = "SERVC_LOCAL_GG_20250808_ATTACH_1_4"
RULE_IDS = (GB_GENERAL, GB_SIMPLE, DJ_GENERAL, DJ_SIMPLE, GG_SW, GG_WASTE, GG_LAND)
BAND_PRICES = (100_000_000, 300_000_000, 700_000_000, 2_000_000_000, 4_000_000_000)


def _band(rule_id: str, price: int):
    assert rule_id in LOCAL_QUANT_SCORE_TABLES, f"{rule_id} 배점표가 없습니다."
    bands = LOCAL_QUANT_SCORE_TABLES[rule_id].bands
    return next(b for b in bands if b.upper_bound is None or price < b.upper_bound)


def _limits(rule_id: str, price: int) -> dict[str, str]:
    return {item.item_key: str(item.limit) for item in _band(rule_id, price).items}


@pytest.mark.parametrize("rule_id", RULE_IDS)
def test_price_limit_matches_rule_price_bands(rule_id: str) -> None:
    rule = get_rule_by_id(rule_id, LOCAL_RULES)
    for price in BAND_PRICES:
        expected = next(
            b.max_price_score
            for b in rule.price_bands
            if b.upper_bound is None or price < b.upper_bound
        )
        assert Decimal(_limits(rule_id, price)["price"]) == expected, (rule_id, price)


@pytest.mark.parametrize(
    ("rule_id", "price", "expected"),
    [
        (GB_GENERAL, 100_000_000, {"performance": "11", "management": "15"}),
        (GB_GENERAL, 700_000_000, {"performance": "26", "management": "20"}),
        (GB_SIMPLE, 100_000_000, {"performance": "11", "management": "10", "labor_plan": "5"}),
        (GB_SIMPLE, 700_000_000, {"performance": "21", "management": "20", "labor_plan": "5"}),
        (DJ_SIMPLE, 100_000_000, {"management": "8", "labor_plan": "2", "reputation": "13"}),
        (DJ_SIMPLE, 2_000_000_000, {"performance": "32", "management": "30", "labor_plan": "3"}),
        (DJ_GENERAL, 300_000_000, {"performance": "15", "management": "10", "reputation": "12"}),
        (DJ_GENERAL, 2_000_000_000, {"performance": "35", "regional_participation": "5"}),
        (GG_SW, 300_000_000, {"performance": "27", "management": "20", "reputation": "4.5"}),
        (GG_WASTE, 100_000_000, {"performance": "12", "management": "15"}),
        (GG_WASTE, 300_000_000, {"performance": "17", "management": "20"}),
        (GG_LAND, 300_000_000, {"performance": "12", "management": "15"}),
        (GG_LAND, 2_000_000_000, {"performance": "37", "management": "30"}),
    ],
)
def test_band_limits_match_source(rule_id: str, price: int, expected: dict[str, str]) -> None:
    limits = _limits(rule_id, price)
    assert {key: limits.get(key) for key in expected} == expected


@pytest.mark.parametrize("rule_id", RULE_IDS)
def test_items_add_up_to_100_without_reputation(rule_id: str) -> None:
    for price in BAND_PRICES:
        limits = _limits(rule_id, price)
        total = sum(Decimal(v) for k, v in limits.items() if k != "reputation")
        assert total == Decimal("100"), (rule_id, price)


@pytest.mark.parametrize(
    ("rule_id", "price", "group", "score"),
    [
        (GB_GENERAL, 100_000_000, "BB+~BB0", "15"),
        (GB_GENERAL, 700_000_000, "B+~B-", "17"),
        (GB_SIMPLE, 100_000_000, "없음(미제출)", "8"),
        (GB_SIMPLE, 700_000_000, "BB-", "18"),
        (DJ_SIMPLE, 100_000_000, "BB-", "7"),
        (DJ_SIMPLE, 2_000_000_000, "CCC+이하", "24"),
        (DJ_GENERAL, 100_000_000, "B+~B-", "8"),
        (GG_SW, 100_000_000, "BB-", "9"),
        (GG_SW, 700_000_000, "BB+~BB0", "19.5"),
        (GG_WASTE, 100_000_000, "CCC+이하", "11"),
        (GG_WASTE, 2_000_000_000, "BBB-", "29.5"),
        (GG_LAND, 300_000_000, "BB+~BB0", "14.5"),
    ],
)
def test_credit_grade_scores_match_source(rule_id: str, price: int, group: str, score: str) -> None:
    band = _band(rule_id, price)
    grade = next(g for g in LOCAL_QUANT_SCORE_TABLES[rule_id].grades if g.grade_group == group)
    assert grade.score_for(band.band_key) == Decimal(score)


@pytest.mark.parametrize(
    ("rule_id", "annex_file"),
    [(GB_GENERAL, "gb/9e7f26893d12 별표 1"), (GB_SIMPLE, "gb/3d8bb6a586e4 별표 2")],
)
def test_gyeongbuk_source_points_to_1568_annex(rule_id: str, annex_file: str) -> None:
    assert rule_id in LOCAL_QUANT_SCORE_TABLES, f"{rule_id} 배점표가 없습니다."
    source = LOCAL_QUANT_SCORE_TABLES[rule_id].source
    assert f"{annex_file} (예규 1568호, 개정 2020-11-30)" in source
    assert "1571" not in source
