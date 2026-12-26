"""대구교통공사 시설분야용역 별표 1의 1(추정가격 30억원 이상) 구간 시험.

기대값은 원문 별표 1의 1 표와 공고 인쇄 낙찰하한율(72.995%)에서 손으로 옮겼습니다.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from src.app.api.v1.evaluations import _resolve_local_quant_inputs
from src.app.schemas.evaluations import QualificationInput
from src.app.services.evaluation_rules import (
    local_quant_score_table_for_rule,
    resolve_score_params,
    select_price_band,
    select_quant_band,
)
from src.app.services.evaluation_rules_institution import INSTITUTION_RULES
from src.app.services.evaluation_scoring import calculate_price_score

DTC = "SERVC_INST_DTC_20241025_GENERAL"
_RULE = next(rule for rule in INSTITUTION_RULES if rule.rule_id == DTC)
_ANNOUNCED = date(2025, 6, 1)


@pytest.mark.parametrize(
    ("price", "max_price", "multiplier", "flat_score", "lwlt"),
    [
        (499_999_999, "70", "60", "55", "87.745"),
        (2_999_999_999, "60", "60", "45", "87.745"),
        (3_000_000_000, "30", "1", "30", "72.995"),
        (9_000_000_000, "30", "1", "30", "72.995"),
    ],
)
def test_price_band_splits_at_three_billion(price, max_price, multiplier, flat_score, lwlt):
    band, _, reason = select_price_band(_RULE.price_bands, Decimal(price))
    params = resolve_score_params(_RULE, price, _ANNOUNCED, None)

    assert reason is None
    assert len(_RULE.price_bands) == 3
    assert band.lwlt_rate == Decimal(lwlt)
    assert params.max_price_score == Decimal(max_price)
    assert params.multiplier == Decimal(multiplier)
    assert params.flat_score == Decimal(flat_score)
    assert params.pass_threshold == Decimal("85")
    assert params.base_rate == Decimal("0.88")


def test_printed_lower_limit_matches_pass_score():
    band, _, _ = select_price_band(_RULE.price_bands, Decimal(5_000_000_000))
    other_points = Decimal("70")
    needed = Decimal("85") - other_points
    ratio = band.base_rate - (band.max_price_score - needed) / band.multiplier / Decimal("100")

    assert ratio == Decimal("0.73")
    assert band.lwlt_rate == Decimal("72.995")


@pytest.mark.parametrize("ratio", ["0.87995", "0.88", "0.8801", "0.93"])
def test_price_score_is_full_from_87_995_percent(ratio):
    band, _, _ = select_price_band(_RULE.price_bands, Decimal(5_000_000_000))

    result = calculate_price_score(
        Decimal(ratio) * Decimal("1000000000"),
        Decimal("1000000000"),
        band.base_rate,
        band.max_price_score,
        band.multiplier,
        band.flat_ratio,
        band.flat_score,
    )

    assert result.score == Decimal("30")


def test_over_three_billion_items_can_be_entered():
    table = local_quant_score_table_for_rule(_RULE)
    band, _ = select_quant_band(table, 3_000_000_000)
    assert band is not None

    limits = {item.item_key: item.limit for item in band.items}
    assert limits == {
        "performance": Decimal("37"),
        "management": Decimal("25"),
        "regional_participation": Decimal("3"),
        "reputation": Decimal("5.5"),
        "labor_plan": Decimal("5"),
        "price": Decimal("30"),
    }

    qualification = QualificationInput(
        management_grade="CCC+",
        quant_items={"performance": 33, "regional_participation": 1, "labor_plan": 5},
    )
    scores, violations, missing = _resolve_local_quant_inputs(qualification, table, band)

    assert (violations, missing) == ([], [])
    assert scores.performance + scores.labor_plan + scores.reputation == Decimal("59")
