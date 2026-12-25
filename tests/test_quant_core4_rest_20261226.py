"""전남 2023-03-02 판, 대구교통공사, 안산도시개발 정량평가 배점표 시험.

기대값은 원문 배점표의 표 셀에서 손으로 계산했습니다. 조회와 합산은 기존 공개 함수를 써
기준 코드에서는 단언 실패로 떨어집니다.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.app.api.v1.evaluations import _resolve_local_quant_inputs
from src.app.schemas.evaluations import QualificationInput
from src.app.services.evaluation_rules import (
    local_quant_score_table_for_rule,
    quant_band_scored_limit_total,
    select_quant_band,
)
from src.app.services.evaluation_rules_institution import INSTITUTION_RULES
from src.app.services.evaluation_rules_local import LOCAL_RULES

JEONNAM = "SERVC_LOCAL_JEONNAM_20230302_ATTACH_1_1_4"
DTC = "SERVC_INST_DTC_20241025_GENERAL"
ANSAN = "SERVC_INST_ANSAN_20240206_GENERAL"

_RULES = {rule.rule_id: rule for rule in (*LOCAL_RULES, *INSTITUTION_RULES)}


def find_rule_by_id(rule_id: str):
    return _RULES[rule_id]


_U200, _U500, _O500, _O1B = 100_000_000, 300_000_000, 700_000_000, 2_000_000_000


def _table(rule_id: str):
    table = local_quant_score_table_for_rule(find_rule_by_id(rule_id))
    assert table is not None, f"{rule_id} 배점표가 없습니다."
    return table


def _resolve(rule_id: str, price: int, grade: str | None, items: dict[str, float]):
    table = _table(rule_id)
    band, _ = select_quant_band(table, price)
    qualification = QualificationInput(management_grade=grade, quant_items=items)
    return _resolve_local_quant_inputs(qualification, table, band)


def _total(scores) -> Decimal:
    return scores.performance + scores.labor_plan + scores.reputation


@pytest.mark.parametrize("rule_id", [JEONNAM, DTC, ANSAN])
def test_price_points_match_rule_and_each_band_totals_100(rule_id):
    table = _table(rule_id)
    rule = find_rule_by_id(rule_id)
    for band in table.bands:
        price = (band.upper_bound or Decimal("4000000000")) - 1
        row = next(r for r in rule.price_bands if r.upper_bound is None or price < r.upper_bound)
        limits = {item.item_key: item.limit for item in band.items}
        assert limits["price"] == row.max_price_score, band.band_key
        assert quant_band_scored_limit_total(band) == Decimal("100"), band.band_key


_JN_SMALL = {"technical_capacity": 4.3, "regional_participation": 3, "labor_plan": 2}
_JN_LARGE = {"performance": 11.3, **_JN_SMALL}
_DTC_SMALL = {"labor_plan": 5}
_DTC_LARGE = {"performance": 6, "regional_participation": 1, "labor_plan": 5}


@pytest.mark.parametrize(
    ("rule_id", "price", "grade", "items", "expected"),
    [
        # 전남 5억 미만: 기술 4.3 + 경영 BB- 18 + 지역 3 + 근로조건 2
        (JEONNAM, _U200, "BB-", _JN_SMALL, "27.3"),
        (JEONNAM, _U500, "BBB0", _JN_SMALL, "28.3"),
        # 전남 5억 이상: 실적 11.3 + 기술 4.3 + 경영 CCC+ 22 + 지역 3 + 근로조건 2
        (JEONNAM, _O500, "CCC+", _JN_LARGE, "42.6"),
        (JEONNAM, _O1B, "B0", _JN_LARGE, "43.6"),
        # 대구교통공사 5억 미만: 경영 BBB+ 24.8 + 근로조건 5
        (DTC, _U500, "BBB+", _DTC_SMALL, "29.8"),
        # 5억 이상: 실적 6 + 경영 CCC+ 20 + 지역 1 + 근로조건 5
        (DTC, _O500, "CCC+", _DTC_LARGE, "32"),
        # 안산 2억 미만: 실적 9 + 경영 BB- 9
        (ANSAN, _U200, "BB-", {"performance": 9}, "18"),
        # 안산 2억 이상: 실적 23 + 경영 B0 22
        (ANSAN, _U500, "B0", {"performance": 23}, "45"),
        (ANSAN, _O1B, "BB+", {"performance": 25, "reputation": -3}, "46"),
    ],
)
def test_item_inputs_give_source_points(rule_id, price, grade, items, expected):
    scores, violations, missing = _resolve(rule_id, price, grade, items)

    assert (violations, missing) == ([], [])
    assert _total(scores) == Decimal(expected)


@pytest.mark.parametrize(
    ("rule_id", "price", "items"),
    [
        (JEONNAM, _U500, _JN_SMALL),
        (JEONNAM, _O500, _JN_LARGE),
        (DTC, _U500, _DTC_SMALL),
        (DTC, _O500, _DTC_LARGE),
        (ANSAN, _U200, {"performance": 10}),
        (ANSAN, _O500, {"performance": 25}),
    ],
)
def test_each_blank_item_is_named_and_not_assumed(rule_id, price, items):
    table = _table(rule_id)
    band, _ = select_quant_band(table, price)
    names = {item.item_key: item.item_name for item in band.items}
    for key in items:
        rest = {name: value for name, value in items.items() if name != key}
        scores, _, missing = _resolve(rule_id, price, "AAA", rest)
        assert scores is None, key
        assert missing == [names[key]], key
    scores, _, missing = _resolve(rule_id, price, None, items)
    assert scores is None
    assert missing == [names["management"]]


@pytest.mark.parametrize(
    ("rule_id", "price", "items"),
    [
        (JEONNAM, _O500, {**_JN_LARGE, "performance": 13.1}),
        (JEONNAM, _U500, {**_JN_SMALL, "technical_capacity": 5.1}),
        (JEONNAM, _U500, {**_JN_SMALL, "reputation": -7.1}),
        (DTC, _O500, {**_DTC_LARGE, "regional_participation": 3.1}),
        (DTC, _U500, {"labor_plan": 5.1}),
        # 5억 미만 대구교통공사에는 이행실적 항목이 없습니다.
        (DTC, _U500, {"labor_plan": 5, "performance": 1}),
        (ANSAN, _U200, {"performance": 10.1}),
        # 안산 신인도는 감점만 있습니다.
        (ANSAN, _U200, {"performance": 10, "reputation": 0.5}),
        (ANSAN, _U200, {"performance": 10, "reputation": -3.1}),
    ],
)
def test_over_limit_or_absent_item_is_rejected(rule_id, price, items):
    scores, violations, _ = _resolve(rule_id, price, "AAA", items)

    assert scores is None
    assert violations


@pytest.mark.parametrize(
    ("rule_id", "price", "grade", "items", "expected"),
    [
        # 전남 가점은 수행능력 28점의 남는 몫까지만: 27.3-2(근로) = 25.3, 여유 2.7
        (JEONNAM, _U500, "BB-", {**_JN_SMALL, "reputation": 4.5}, "30.0"),
        # 대구교통공사 5억 이상: 수행능력 35 만점이면 가점 0
        (
            DTC,
            _O500,
            "AAA",
            {"performance": 7, "regional_participation": 3, "labor_plan": 5, "reputation": 5.5},
            "40",
        ),
    ],
)
def test_reputation_bonus_is_capped_by_ability_limit(rule_id, price, grade, items, expected):
    scores, violations, missing = _resolve(rule_id, price, grade, items)

    assert (violations, missing) == ([], [])
    assert _total(scores) == Decimal(expected)


def test_dtc_table_covers_three_billion_and_above():
    table = _table(DTC)

    assert table.covers(2_999_999_999)
    assert table.covers(3_000_000_000)


def test_dtc_region_points_are_automatic_under_consortium_ban():
    assert _table(DTC).region_auto is True
