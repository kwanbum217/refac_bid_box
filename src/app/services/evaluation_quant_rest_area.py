"""국토관리사무소 졸음쉼터·시설물 청소용역 적격심사 [별표 1] 정량평가 배점표.

원문 대조는 docs/analysis/rest_area_standard_20261226.md 에 있습니다.
"""

from __future__ import annotations

from decimal import Decimal

from src.app.services.evaluation_rules import (
    QUANT_BAND_LABELS,
    QUANT_BAND_OVER_500M,
    QUANT_BAND_UNDER_500M,
    QUANT_ESTIMATED_PRICE_THRESHOLD,
    QUANT_FIXED_TOTAL_LIMIT,
    QUANT_ITEM_DISQUALIFICATION,
    QUANT_ITEM_LABOR_PLAN,
    QUANT_ITEM_MANAGEMENT,
    QUANT_ITEM_PERFORMANCE,
    QUANT_ITEM_PRICE,
    QUANT_ITEM_REPUTATION,
    QUANT_LIMIT_KIND_DISQUALIFICATION,
    QUANT_LIMIT_KIND_PRICE,
    QUANT_LIMIT_KIND_REPUTATION,
    QUANT_LIMIT_KIND_SCORE,
    QuantScoreBand,
    QuantScoreItem,
    QuantScoreTable,
)
from src.app.services.evaluation_rules_institution import (
    JEONJU_REST_AREA_RULE,
    SUNCHEON_REST_AREA_RULE,
    EvaluationRule,
)


def _band(
    band_key: str,
    source: str,
    scored: tuple[tuple[str, str, str], ...],
    price_limit: str,
) -> QuantScoreBand:
    rows = (
        *((key, name, Decimal(limit), QUANT_LIMIT_KIND_SCORE) for key, name, limit in scored),
        (QUANT_ITEM_REPUTATION, "신인도", None, QUANT_LIMIT_KIND_REPUTATION),
        (QUANT_ITEM_PRICE, "입찰가격", Decimal(price_limit), QUANT_LIMIT_KIND_PRICE),
        (
            QUANT_ITEM_DISQUALIFICATION,
            "결격사유",
            Decimal("-20"),
            QUANT_LIMIT_KIND_DISQUALIFICATION,
        ),
    )
    label = QUANT_BAND_LABELS[band_key]
    return QuantScoreBand(
        band_key=band_key,
        band_label=label,
        total_limit=QUANT_FIXED_TOTAL_LIMIT,
        upper_bound=(
            QUANT_ESTIMATED_PRICE_THRESHOLD if band_key == QUANT_BAND_UNDER_500M else None
        ),
        items=tuple(
            QuantScoreItem(
                section_no="",
                section_name=label,
                item_key=key,
                item_name=name,
                limit=limit,
                limit_kind=kind,
                source=source,
            )
            for key, name, limit, kind in rows
        ),
    )


def _table(rule: EvaluationRule) -> QuantScoreTable:
    source = (
        f"{rule.institution_name} 청소용역 적격심사 세부기준 [별표 1]. 경영상태는 [별표 2], "
        "신인도(+4.25 ~ -5.0)는 [별표 3], 근로조건 이행계획의 적정성은 [별표 4]로 평가합니다."
    )
    management = (QUANT_ITEM_MANAGEMENT, "경영상태(신용평가등급)")
    labor = (QUANT_ITEM_LABOR_PLAN, "근로조건 이행계획의 적정성", "10")
    return QuantScoreTable(
        attachment="별표 1",
        table_name=f"{rule.table_name} 항목 및 배점한도",
        source=source,
        is_institution=True,
        bands=(
            _band(QUANT_BAND_UNDER_500M, source, ((*management, "20"), labor), "70"),
            _band(
                QUANT_BAND_OVER_500M,
                source,
                ((QUANT_ITEM_PERFORMANCE, "이행실적", "20"), (*management, "10"), labor),
                "60",
            ),
        ),
    )


REST_AREA_QUANT_SCORE_TABLES: dict[str, QuantScoreTable] = {
    rule.rule_id: _table(rule) for rule in (JEONJU_REST_AREA_RULE, SUNCHEON_REST_AREA_RULE)
}
