"""경북·대구 시·도 일반용역·단순노무 적격심사의 정량평가 배점표.

값의 근거는 각 표의 source 에 적은 원문 파일(data/sources/qualification/files)입니다.
두 지역 모두 공동수급 불허만으로 지역업체 배점한도를 주지 않으므로 지역 점수는 입력받습니다.
"""

from __future__ import annotations

from src.app.services.evaluation_rules import (
    LOCAL_BAND_KEYS,
    LOCAL_GRADE_B,
    LOCAL_GRADE_BB,
    LOCAL_GRADE_CCC,
    LOCAL_GRADE_UPPER_A,
    LOCAL_LOWEST_GRADE_LABEL,
    LOCAL_NO_GRADE_LABEL,
    QUANT_ITEM_LABOR_PLAN,
    QUANT_ITEM_MANAGEMENT,
    QUANT_ITEM_PERFORMANCE,
    QUANT_ITEM_PRICE,
    QUANT_ITEM_REGION,
    QUANT_ITEM_REPUTATION,
    QUANT_LIMIT_KIND_CREDIT_GRADE,
    QUANT_LIMIT_KIND_PRICE,
    QUANT_LIMIT_KIND_REPUTATION,
    QUANT_LIMIT_KIND_SCORE,
    LocalCreditGrade,
    LocalQuantScoreTable,
    local_credit_grade,
    local_quant_bands,
    local_quant_item,
)

_SRC_DIR = "data/sources/qualification/files"
_SRC_GB_SIMPLE = (
    f"{_SRC_DIR}/gb/66c3aa643d31 별표 1, b8b235d864e7 별표 5, 6f9ba5dde4bc 별표 7, "
    "828d20a912ad 별표 6 (예규 1571호)"
)
_SRC_GB_GENERAL = (
    f"{_SRC_DIR}/gb/ca623d40a627 별표 4, b8b235d864e7 별표 5, 6f9ba5dde4bc 별표 7, "
    "828d20a912ad 별표 6 (예규 1571호)"
)
_SRC_DAEGU = (
    f"{_SRC_DIR}/daegu/036ab03c59cf·8d4b05afddb2 별표 1, ed622ea10b74 별표 6, "
    "6ffd81f56c23·2b416ab3a13f 별표 7 (예규 223·238호)"
)

_LABOR_SECTION = "근로조건 이행계획의 적정성"


def _grades_gb(*rows: tuple[str, str]) -> tuple[LocalCreditGrade, ...]:
    """경북 별표 5. rows 는 (5억원 미만 열 점수, 5억원 이상 열 점수)를 등급 순서로 받습니다."""
    groups = (
        ("AAA~BBB-", (*LOCAL_GRADE_UPPER_A, "BBB+", "BBB0", "BBB", "BBB-")),
        ("BB+~BB0", LOCAL_GRADE_BB),
        ("BB-", ("BB-",)),
        ("B+~B-", LOCAL_GRADE_B),
        ("CCC+이하", LOCAL_GRADE_CCC),
        (LOCAL_LOWEST_GRADE_LABEL, (LOCAL_NO_GRADE_LABEL,)),
    )
    return tuple(
        local_credit_grade(group, codes, under, under, over, over)
        for (group, codes), (under, over) in zip(groups, rows, strict=True)
    )


# 서류를 확인하지 못하면 최저등급입니다(경북 별표 5 나, 대구 별표 6 주 3).
_GB_SIMPLE_GRADES = _grades_gb(
    ("10", "20"), ("10", "19"), ("10", "18"), ("9", "17"), ("8", "16"), ("8", "16")
)
_GB_GENERAL_GRADES = _grades_gb(
    ("15", "20"), ("15", "19"), ("14", "18"), ("13", "17"), ("12", "16"), ("12", "16")
)
_DAEGU_GRADES = tuple(
    local_credit_grade(group, codes, *([score] * len(LOCAL_BAND_KEYS)))
    for group, codes, score in (
        ("AAA~A-", LOCAL_GRADE_UPPER_A, "25"),
        ("BBB+", ("BBB+",), "24.8"),
        ("BBB0", ("BBB0", "BBB"), "24.6"),
        ("BBB-", ("BBB-",), "24.4"),
        ("BB+~BB0", LOCAL_GRADE_BB, "24.2"),
        ("BB-", ("BB-",), "24"),
        ("B+~B-", LOCAL_GRADE_B, "23.8"),
        ("CCC+이하", LOCAL_GRADE_CCC, "20"),
        (LOCAL_LOWEST_GRADE_LABEL, (LOCAL_NO_GRADE_LABEL,), "20"),
    )
)

_GB_MANAGEMENT_NOTE = (
    "재무비율로 평가받거나, 고시금액 미만 중소기업자간 경쟁(경쟁제품만) 입찰의 소기업·소상공인·"
    "7년 이내 창업기업이면 신용평가 배점한도를 받으므로 정량점수 총점을 직접 입력하십시오."
)
_DAEGU_MANAGEMENT_NOTE = (
    "재무비율로 평가받거나, 고시금액 미만 중소기업자간 경쟁(경쟁제품만) 입찰의 소기업·소상공인이면 "
    "신용평가 배점한도를 받으므로 정량점수 총점을 직접 입력하십시오."
)
_GB_REGION_NOTE = (
    "참여비율 40% 이상 4점, 25% 이상 3점, 10% 이상 2점, 그 미만 0점. 지역업체 단독·공동 입찰이면 "
    "4점입니다. 지역제한이나 지역업체 참여도 미적용 공고는 공고의 별도 평가기준을 확인하십시오."
)
_DAEGU_REGION_NOTE = "참여비율 30% 이상 3점, 20% 이상 1점, 그 미만 0점."
_GB_REPUTATION_NOTE = "가점·감점 합계를 직접 입력합니다. 가점은 이행실적·경영상태 배점한도에 부족한 몫까지만 반영합니다."
_DAEGU_REPUTATION_NOTE = (
    "가점·감점 합계를 직접 입력합니다. 가점은 이행실적·경영상태·지역업체 참여도 배점한도 안에서만 "
    "반영합니다."
)
_GB_LABOR_NOTE = "근로조건 이행확약서 제출 5점, 미제출 0점. 미제출은 결격(-20점) 사유입니다."
_DAEGU_LABOR_NOTE = "근로조건 이행확약서 제출 5점, 미제출 0점."


def _band_items(
    *,
    source: str,
    performance: tuple[str, str] | None,
    management: str,
    management_note: str,
    region: str | None,
    region_note: str,
    bonus: str,
    penalty: str,
    reputation_note: str,
    labor_note: str | None,
    price: str,
):
    items = []
    if performance is not None:
        limit, note = performance
        items.append(
            local_quant_item(
                QUANT_ITEM_PERFORMANCE,
                "이행실적",
                limit,
                kind=QUANT_LIMIT_KIND_SCORE,
                source=source,
                note=note,
            )
        )
    items.append(
        local_quant_item(
            QUANT_ITEM_MANAGEMENT,
            "경영상태(신용평가등급)",
            management,
            kind=QUANT_LIMIT_KIND_CREDIT_GRADE,
            source=source,
            limit_min=None,
            note=management_note,
        )
    )
    if region is not None:
        items.append(
            local_quant_item(
                QUANT_ITEM_REGION,
                "지역업체 참여도",
                region,
                kind=QUANT_LIMIT_KIND_SCORE,
                source=source,
                section="지역업체 참여도",
                note=region_note,
            )
        )
    items.append(
        local_quant_item(
            QUANT_ITEM_REPUTATION,
            "신인도",
            bonus,
            kind=QUANT_LIMIT_KIND_REPUTATION,
            source=source,
            limit_min=penalty,
            note=reputation_note,
        )
    )
    if labor_note is not None:
        items.append(
            local_quant_item(
                QUANT_ITEM_LABOR_PLAN,
                "근로조건 이행계획",
                "5",
                kind=QUANT_LIMIT_KIND_SCORE,
                source=source,
                section=_LABOR_SECTION,
                note=labor_note,
            )
        )
    items.append(
        local_quant_item(
            QUANT_ITEM_PRICE,
            "입찰가격",
            price,
            kind=QUANT_LIMIT_KIND_PRICE,
            source=source,
            section="입찰가격",
            limit_min=None,
        )
    )
    return tuple(items)


def _gb_perf(limit: str, ladder: str) -> tuple[str, str]:
    return limit, (
        "기초금액 대비 최근 5년(창업·소기업·소상공인 7년) 동일용역 실적 "
        f"100%/75%/50%/25%/0% 이상: {ladder}점. 3개월 이상 계속 수행한 실적만 인정하며 "
        "청소용역은 공동주택·주상복합 실적을 인정하지 않습니다."
    )


def _gb(
    attachment: str,
    table_name: str,
    source: str,
    *,
    under: tuple[str, str, str],
    over: tuple[str, str, str],
    under_ladder: str,
    over_ladder: str,
    grades: tuple[LocalCreditGrade, ...],
    labor_note: str | None,
) -> LocalQuantScoreTable:
    """경북 표는 5억원 경계 두 열입니다. under/over 는 (이행실적, 경영상태, 가격) 배점입니다."""

    def column(values: tuple[str, str, str], ladder: str):
        performance, management, price = values
        return _band_items(
            source=source,
            performance=_gb_perf(performance, ladder),
            management=management,
            management_note=_GB_MANAGEMENT_NOTE,
            region="4",
            region_note=_GB_REGION_NOTE,
            bonus="5",
            penalty="-5",
            reputation_note=_GB_REPUTATION_NOTE,
            labor_note=labor_note,
            price=price,
        )

    low = column(under, under_ladder)
    high = column(over, over_ladder)
    return LocalQuantScoreTable(
        attachment=attachment,
        table_name=table_name,
        source=source,
        bands=local_quant_bands((low, low, high, high)),
        is_institution=True,
        grades=grades,
        region_auto=False,
        ability_includes_region=False,
    )


def _daegu() -> LocalQuantScoreTable:
    """대구 단순노무는 2억원 경계 두 열이며 2억원 미만은 이행실적·지역 항목이 없습니다."""

    def column(performance: tuple[str, str] | None, region: str | None, price: str):
        return _band_items(
            source=_SRC_DAEGU,
            performance=performance,
            management="25",
            management_note=_DAEGU_MANAGEMENT_NOTE,
            region=region,
            region_note=_DAEGU_REGION_NOTE,
            bonus="5.5",
            penalty="-5",
            reputation_note=_DAEGU_REPUTATION_NOTE,
            labor_note=_DAEGU_LABOR_NOTE,
            price=price,
        )

    low = column(None, None, "70")
    high = column(
        (
            "7",
            "해당 용역규모 대비 최근 5년(창업·소기업·소상공인 7년) 동일용역 실적 "
            "100%/70%/40%/10% 이상: 7/6/5/4점. 아파트·주상복합 청소실적은 인정하지 않습니다.",
        ),
        "3",
        "60",
    )
    return LocalQuantScoreTable(
        attachment="별표 1",
        table_name="대구광역시 단순노무 일반용역 적격심사",
        source=_SRC_DAEGU,
        bands=local_quant_bands((low, high, high, high)),
        is_institution=True,
        grades=_DAEGU_GRADES,
        region_auto=False,
        ability_includes_region=True,
    )


_GB_SIMPLE = _gb(
    "별표 1",
    "경상북도 단순노무용역 적격심사",
    _SRC_GB_SIMPLE,
    under=("11", "10", "70"),
    over=("21", "20", "50"),
    under_ladder="11/10/9/8/7",
    over_ladder="21/19/17/15/13",
    grades=_GB_SIMPLE_GRADES,
    labor_note=_GB_LABOR_NOTE,
)
_GB_GENERAL = _gb(
    "별표 4",
    "경상북도 기타 일반용역 적격심사",
    _SRC_GB_GENERAL,
    under=("11", "15", "70"),
    over=("26", "20", "50"),
    under_ladder="11/9.5/8/6.5/5",
    over_ladder="26/23/20/17/14",
    grades=_GB_GENERAL_GRADES,
    labor_note=None,
)
_DAEGU = _daegu()

REGION_TABLES: dict[str, LocalQuantScoreTable] = {
    "SERVC_LOCAL_GB_20260108_ATTACH_01": _GB_SIMPLE,
    "SERVC_LOCAL_GB_20260108_ATTACH_04": _GB_GENERAL,
    "SERVC_LOCAL_DAEGU_20220930_ATTACH_01": _DAEGU,
    "SERVC_LOCAL_DAEGU_20260511_ATTACH_01": _DAEGU,
}
