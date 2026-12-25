"""전남광주통합특별시 시설분야 적격심사(별표 1)의 정량평가 배점표.

값의 근거는 data/sources/qualification/files/jn_gj 의 원문(예규 제3호, 시행 2026-07-16)
별표 1(691aaba3f21b_jngj_att001.hwp)과 별표 7(263808e5b63c_jngj_att007.hwp)입니다.

전라남도 구판(예규 제1075호) 별표 1 은 기술능력 5점이 배점표 항목 키에 없고 시설물관리용역은
자격자 입력이 필요해 배점표를 두지 않습니다.
"""

from __future__ import annotations

from decimal import Decimal

from src.app.services.evaluation_quant_local import (
    LOWEST_GRADE_LABEL,
    NO_GRADE_LABEL,
    QUANT_ITEM_REGION,
    LocalCreditGrade,
    LocalQuantScoreTable,
)
from src.app.services.evaluation_rules import (
    QUANT_ITEM_LABOR_PLAN,
    QUANT_ITEM_MANAGEMENT,
    QUANT_ITEM_PERFORMANCE,
    QUANT_ITEM_PRICE,
    QUANT_ITEM_REPUTATION,
    QUANT_LIMIT_KIND_CREDIT_GRADE,
    QUANT_LIMIT_KIND_PRICE,
    QUANT_LIMIT_KIND_REPUTATION,
    QUANT_LIMIT_KIND_SCORE,
    QuantScoreBand,
    QuantScoreItem,
)

_SOURCE = (
    "data/sources/qualification/files/jn_gj/691aaba3f21b_jngj_att001.hwp 별표 1, "
    "263808e5b63c_jngj_att007.hwp 별표 7 (예규 제3호, 시행 2026-07-16)"
)

_MANAGEMENT_NOTE = "재무비율로 평가받는 경우에는 정량점수 총점을 직접 입력하십시오."
_REPUTATION_NOTE = "가점·감점 합계를 직접 입력합니다. 가점은 수행능력 배점한도 안에서만 반영합니다."
_SPECIAL_REPUTATION_NOTE = (
    " 2억원 미만은 최근 5년(창업기업·소기업·소상공인 7년) 실적합계가 당해 용역 기초금액 이상이면 "
    "특별신인도 1점을 더합니다. 인정범위와 금액은 공고를 확인하십시오."
)
_LABOR_NOTE = (
    "임금 지급 확약서와 관련법규 준수 확약서를 제출하면 2점, 미제출이면 0점입니다. "
    "하나만 낸 경우의 점수는 원문에 없습니다."
)
_REGION_NOTE = (
    "지역업체 참여비율 40% 이상 4점, 30% 이상 3점, 20% 이상 2점, 그 미만 0점. "
    "지역제한 공고이거나 지역업체 단독·지역업체 간 공동 입찰이면 4점을 입력하십시오."
)
_REGION_NOTE_UNDER_200M = (
    "지역업체 참여비율 40% 이상 2점, 30% 이상 1.5점, 20% 이상 1점, 그 미만 0점. "
    "지역제한 공고이거나 지역업체 단독·지역업체 간 공동 입찰이면 2점을 입력하십시오."
)


def _performance_note(ladder: str) -> str:
    return (
        f"기준금액 대비 최근 5년 실적 100%/70%/40%/10% 이상: {ladder}점. "
        "창업기업·소기업·소상공인은 7년입니다. 공고가 기술인력을 심사항목으로 정하면 "
        "이행실적 배점에서 3점 이내를 분리하므로 정량점수 총점을 직접 입력하십시오."
    )


def _item(
    key: str,
    name: str,
    limit: str,
    *,
    kind: str,
    section: str = "당해용역 수행능력",
    section_no: str = "I",
    limit_min: str | None = "0",
    note: str | None = None,
) -> QuantScoreItem:
    return QuantScoreItem(
        section_no=section_no,
        section_name=section,
        item_key=key,
        item_name=name,
        limit=Decimal(limit),
        limit_kind=kind,
        source=_SOURCE,
        limit_min=Decimal(limit_min) if limit_min is not None else None,
        note=note,
    )


def _band(
    band_key: str,
    band_label: str,
    upper_bound: str | None,
    *,
    performance: tuple[str, str] | None,
    management: str,
    region: str,
    reputation: str,
    price: str,
) -> QuantScoreBand:
    under_200m = performance is None
    items: list[QuantScoreItem] = []
    if performance is not None:
        limit, ladder = performance
        items.append(
            _item(
                QUANT_ITEM_PERFORMANCE,
                "이행실적",
                limit,
                kind=QUANT_LIMIT_KIND_SCORE,
                note=_performance_note(ladder),
            )
        )
    items += [
        _item(
            QUANT_ITEM_MANAGEMENT,
            "경영상태(신용평가등급)",
            management,
            kind=QUANT_LIMIT_KIND_CREDIT_GRADE,
            limit_min=None,
            note=_MANAGEMENT_NOTE,
        ),
        _item(
            QUANT_ITEM_REGION,
            "지역업체 참여도",
            region,
            kind=QUANT_LIMIT_KIND_SCORE,
            note=_REGION_NOTE_UNDER_200M if under_200m else _REGION_NOTE,
        ),
        _item(
            QUANT_ITEM_REPUTATION,
            "신인도",
            reputation,
            kind=QUANT_LIMIT_KIND_REPUTATION,
            limit_min="-6.5",
            note=_REPUTATION_NOTE + (_SPECIAL_REPUTATION_NOTE if under_200m else ""),
        ),
        _item(
            QUANT_ITEM_PRICE,
            "입찰가격",
            price,
            kind=QUANT_LIMIT_KIND_PRICE,
            section="입찰가격",
            section_no="II",
            limit_min=None,
        ),
        _item(
            QUANT_ITEM_LABOR_PLAN,
            "근로조건 이행계획의 적정성",
            "2",
            kind=QUANT_LIMIT_KIND_SCORE,
            section="근로조건 이행계획의 적정성",
            section_no="III",
            note=_LABOR_NOTE,
        ),
    ]
    return QuantScoreBand(
        band_key=band_key,
        band_label=band_label,
        items=tuple(items),
        total_limit=Decimal("100"),
        upper_bound=Decimal(upper_bound) if upper_bound else None,
    )


def _grade(group: str, codes: tuple[str, ...], *scores: str) -> LocalCreditGrade:
    under_200m, to_500m, to_1b, over_1b = (Decimal(value) for value in scores)
    return LocalCreditGrade(group, codes, (under_200m, to_500m, to_1b, over_1b))


# 점수 열은 2억 미만, 2억~5억, 5억~10억, 10억 이상 순서입니다(원문은 5억 이상이 한 열).
# 신용평가등급이 확인되지 않으면 최저등급입니다(별표 1 경영상태 주4).
_GRADES = (
    _grade(
        "AAA~BBB-",
        ("AAA", "AA+", "AA0", "AA-", "A+", "A0", "A-", "BBB+", "BBB0", "BBB", "BBB-"),
        "6",
        "16",
        "28",
        "28",
    ),
    _grade("BB+~BB0", ("BB+", "BB0", "BB"), "6", "16", "27", "27"),
    _grade("BB-", ("BB-",), "5", "15", "26", "26"),
    _grade("B+~B-", ("B+", "B0", "B", "B-"), "4", "14", "25", "25"),
    _grade("CCC+이하", ("CCC+", "CCC", "CCC-", "CC", "C", "D"), "2", "11", "22", "22"),
    _grade(LOWEST_GRADE_LABEL, (NO_GRADE_LABEL,), "2", "11", "22", "22"),
)

_PERFORMANCE_OVER_500M = ("16", "16/13.9/11.8/9.6")

_JNGJ_FACILITY = LocalQuantScoreTable(
    attachment="별표 1",
    table_name="전남광주통합특별시 시설분야용역 적격심사",
    source=_SOURCE,
    bands=(
        _band(
            "under_200m",
            "추정가격 2억원 미만",
            "200000000",
            performance=None,
            management="6",
            region="2",
            # 일반 신인도 9.0 에 특별 신인도 1 을 더합니다.
            reputation="10",
            price="90",
        ),
        _band(
            "200m_500m",
            "추정가격 2억원 이상 5억원 미만",
            "500000000",
            performance=("8", "8/6.9/5.8/4.8"),
            management="16",
            region="4",
            reputation="9",
            price="70",
        ),
        _band(
            "500m_1b",
            "추정가격 5억원 이상 10억원 미만",
            "1000000000",
            performance=_PERFORMANCE_OVER_500M,
            management="28",
            region="4",
            reputation="9",
            price="50",
        ),
        _band(
            "over_1b",
            "추정가격 10억원 이상",
            None,
            performance=_PERFORMANCE_OVER_500M,
            management="28",
            region="4",
            reputation="9",
            price="50",
        ),
    ),
    is_institution=True,
    grades=_GRADES,
    region_auto=True,
    ability_includes_region=True,
)

REGION_TABLES: dict[str, LocalQuantScoreTable] = {
    "SERVC_LOCAL_JNGJ_20260716_ATTACH_01": _JNGJ_FACILITY,
}
