"""강원특별자치도 별표 3 생활폐기물 수집·운반 대행용역 규칙과 배점표를 원문 값과 대조합니다.

근거: data/sources/qualification/files/gwd/76a0b1f8e227_tbl3_gwd.txt(별표 3),
3add1ab2e30f 별표 4, 773f9d827a9d 별표 5, a1075e67a6bd 별표 6, 본문 제6조①,
86e1aa191727 PDF 참고 산식.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.app.services.evaluation_flat_zones import flat_zone_for
from src.app.services.evaluation_quant_local import LOCAL_QUANT_SCORE_TABLES, apply_notice_facts
from src.app.services.evaluation_rules import (
    LOCAL_RULES,
    QUANT_LIMIT_KIND_FIXED,
    QUANT_LIMIT_KIND_SCORE,
    get_rule_by_id,
    quant_band_scored_limit_total,
    resolve_evaluation_rule_from_raw_data,
    resolve_score_params,
)

RULE_ID = "SERVC_LOCAL_GANGWON_20230611_ATTACH_03"
# (추정가격, B, k, 통과점수, 평탄 점수)
BANDS = (
    (300_000_000, "70", "20", "95", "65"),
    (700_000_000, "50", "20", "95", "45"),
    (2_000_000_000, "30", "40", "90", "20"),
)


def _rule():
    rule = get_rule_by_id(RULE_ID, LOCAL_RULES)
    assert rule is not None, f"{RULE_ID} 규칙이 없습니다."
    return rule


def _table():
    assert RULE_ID in LOCAL_QUANT_SCORE_TABLES, f"{RULE_ID} 배점표가 없습니다."
    return LOCAL_QUANT_SCORE_TABLES[RULE_ID]


def _band(price: int):
    return next(b for b in _table().bands if b.upper_bound is None or price < b.upper_bound)


@pytest.mark.parametrize(("price", "b", "k", "threshold", "flat"), BANDS)
def test_price_band_threshold_and_flat_zone(price, b, k, threshold, flat) -> None:
    rule = _rule()
    params = resolve_score_params(rule, price, "2026-03-01", None)

    assert (params.max_price_score, params.multiplier) == (Decimal(b), Decimal(k))
    assert params.pass_threshold == Decimal(threshold)
    assert rule.base_rate == Decimal("0.88")
    assert rule.lwlt_rate == Decimal("87.745")

    band = next(
        row for row in rule.price_bands if row.upper_bound is None or price < row.upper_bound
    )
    zone = flat_zone_for(RULE_ID, band.upper_bound)
    assert zone is not None
    assert (zone.flat_ratio, zone.flat_score) == (Decimal("0.8825"), Decimal(flat))


@pytest.mark.parametrize(("price", "b", "k", "threshold", "flat"), BANDS)
def test_lower_limit_rate_matches_pass_score(price, b, k, threshold, flat) -> None:
    """비가격 만점일 때 등록한 산식에서 87.745% 투찰이 통과점수에 닿는지 확인합니다."""
    rule = _rule()
    params = resolve_score_params(rule, price, "2026-03-01", None)
    ratio = (rule.lwlt_rate / 100).quantize(Decimal("0.0001"), rounding="ROUND_HALF_UP")
    non_price = Decimal("100") - params.max_price_score
    gap = abs(rule.base_rate - ratio) * 100
    price_score = params.max_price_score - params.multiplier * gap

    assert non_price + price_score >= params.pass_threshold
    assert non_price + price_score - params.multiplier * Decimal("0.01") < params.pass_threshold


@pytest.mark.parametrize(
    ("price", "performance", "equipment", "management", "price_score"),
    [
        (100_000_000, "10", "5", "10", "70"),
        (300_000_000, "10", "5", "10", "70"),
        (700_000_000, "20", "10", "15", "50"),
        (2_000_000_000, "30", "15", "20", "30"),
    ],
)
def test_item_limits_total_100(price, performance, equipment, management, price_score) -> None:
    band = _band(price)
    limits = {item.item_key: item.limit for item in band.items}

    assert limits == {
        "performance": Decimal(performance),
        "technical_capacity": Decimal(equipment),
        "management": Decimal(management),
        "regional_participation": Decimal("3"),
        "reputation": Decimal("4.5"),
        "labor_plan": Decimal("2"),
        "price": Decimal(price_score),
    }
    assert quant_band_scored_limit_total(band) == Decimal("100")


@pytest.mark.parametrize(
    ("price", "performance_steps", "vehicle_steps"),
    [
        (300_000_000, "10/9.5/9/8.5/8", "5/4.5/4"),
        (700_000_000, "20/19/18/17/16", "10/9/8"),
        (2_000_000_000, "30/28.5/27/25.5/24", "15/13.5/12"),
    ],
)
def test_step_scores_and_notes(price, performance_steps, vehicle_steps) -> None:
    items = {item.item_key: item for item in _band(price).items}

    assert performance_steps in items["performance"].note
    assert vehicle_steps in items["technical_capacity"].note
    assert "30% 이상 3점" in items["regional_participation"].note
    assert "10% 미만의 점수는 원문에 없어" in items["regional_participation"].note
    assert "제출하지 않으면 0점" in items["labor_plan"].note
    assert items["reputation"].limit_min == Decimal("-2")


@pytest.mark.parametrize(
    ("group", "scores"),
    [
        ("AAA~BBB-", ("10", "10", "15", "20")),
        ("BB+~BB0", ("10", "10", "15", "20")),
        ("BB-", ("9", "9", "14", "19")),
        ("B+~B-", ("8", "8", "13", "18")),
        ("CCC+이하", ("6", "6", "10", "15")),
    ],
)
def test_credit_grade_scores(group, scores) -> None:
    grades = {grade.grade_group: grade.scores for grade in _table().grades}

    assert grades[group] == tuple(Decimal(value) for value in scores)


def test_household_waste_method_name_selects_attachment_3() -> None:
    result = resolve_evaluation_rule_from_raw_data(
        category="Servc",
        raw_data={
            "sucsfbidMthdNm": "적격심사제(생활폐기물 수집·운반)",
            "sucsfbidMthdCd": "낙030001",
            "dminsttNm": "강원특별자치도 원주시",
            "bidNtceDt": "2026-03-01",
        },
        region_code="51",
        region_name="강원특별자치도",
        institution_regime="LOCAL",
        estimated_price=300_000_000,
    )

    assert result.rule is not None
    assert result.rule.rule_id == RULE_ID


def test_source_names_attachment_6_for_small_business_note() -> None:
    assert RULE_ID in LOCAL_QUANT_SCORE_TABLES, f"{RULE_ID} 배점표가 없습니다."

    for band in LOCAL_QUANT_SCORE_TABLES[RULE_ID].bands:
        for item in band.items:
            assert "a1075e67a6bd 별표 6" in item.source


def test_small_business_full_score_note_only_under_200_million() -> None:
    """별표 6 3.가 특례는 추정가격 2억원 미만에만 적용됩니다."""
    for price, expected in ((199_999_999, True), (200_000_000, False), (499_999_999, False)):
        items = {item.item_key: item for item in _band(price).items}

        assert ("창업기업" in items["management"].note) is expected


@pytest.mark.parametrize(
    ("method", "kind"),
    [
        ("(없음)공동수급불허", QUANT_LIMIT_KIND_FIXED),
        ("공동이행방식", QUANT_LIMIT_KIND_SCORE),
    ],
)
def test_region_points_fixed_only_when_consortium_banned(method, kind) -> None:
    """별표 4 3-1 주2: 공동수급을 허용하지 않으면 배점한도 3점을 적용합니다."""
    table = apply_notice_facts(_table(), {"cmmnSpldmdMethdNm": method})

    for band in table.bands:
        item = next(row for row in band.items if row.item_key == "regional_participation")
        assert (item.limit_kind, item.limit) == (kind, Decimal("3"))
