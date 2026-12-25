"""전남 2023-03-02 판, 대구교통공사, 안산도시개발의 일반용역 적격심사 정량평가 배점표.

값의 근거는 각 표의 source 에 적은 원문 파일(data/sources/qualification/files)입니다.
전남은 시·도 배점표로 여기서 만들고, 두 기관은 열 값만 두어
evaluation_quant_institution_citation 이 기관 배점표로 만듭니다(순환 임포트 회피).
해석이 필요했던 곳은 docs/analysis/quant_core4_rest_20261226.md 에 있습니다.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from src.app.services.evaluation_rules import (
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
    QUANT_ITEM_TECHNICAL,
    QUANT_LIMIT_KIND_CREDIT_GRADE,
    QUANT_LIMIT_KIND_PRICE,
    QUANT_LIMIT_KIND_REPUTATION,
    QUANT_LIMIT_KIND_SCORE,
    LocalQuantScoreTable,
    QuantScoreItem,
    local_credit_grade,
    local_quant_bands,
    local_quant_item,
)

_DIR = "data/sources/qualification/files"
_SRC_JEONNAM = f"{_DIR}/jn/919eaaaebf4f 별표 1, 060ac19fdd37 별표 7 (예규 제1075호)"
_SRC_DTC = (
    f"{_DIR}/daegu_transit/e21c14e7e04e 별표 1·1의 1·6·7 "
    "(대구교통공사 일반용역 적격심사 세부기준 2024-10-25)"
)
_SRC_ANSAN = (
    f"{_DIR}/ansan_urban/3709ed4762bc 별표 1-1·1-2 "
    "(안산도시개발 일반용역 적격심사 세부기준 2024-02-06)"
)

_LABOR_SECTION = "근로조건 이행계획의 적정성"
_CREDIT_NOTE = "재무비율로 평가받는 경우에는 정량점수 총점을 직접 입력하십시오."


def _jeonnam_items(over_500m: bool) -> tuple[QuantScoreItem, ...]:
    def item(key: str, name: str, limit: str, **kwargs: Any) -> QuantScoreItem:
        kwargs.setdefault("kind", QUANT_LIMIT_KIND_SCORE)
        return local_quant_item(key, name, limit, source=_SRC_JEONNAM, **kwargs)

    items = []
    if over_500m:
        items.append(
            item(
                QUANT_ITEM_PERFORMANCE,
                "이행실적",
                "13",
                note=(
                    "최근 5년 동등 이상 용역 실적 100%/70%/40%/10% 이상: 13/11.3/9.6/7.8점. "
                    "10개월 이상 계속 수행한 실적만 인정합니다. 10% 미만 점수는 원문에 없습니다."
                ),
            )
        )
    items += [
        item(
            QUANT_ITEM_MANAGEMENT,
            "경영상태(신용평가등급)",
            "26" if over_500m else "19",
            kind=QUANT_LIMIT_KIND_CREDIT_GRADE,
            limit_min=None,
            note=_CREDIT_NOTE,
        ),
        item(
            QUANT_ITEM_TECHNICAL,
            "기술능력(기술인력 보유상황)",
            "5",
            note=(
                "청소·시설물경비용역은 배점한도 5점을 입력합니다. 그 밖에는 1인 이상 기술사·"
                "기능장 또는 3인 이상 기사/1인 이상 기사·산업기사 또는 2인 이상 기능사/"
                "1인 이상 기능사/미보유: 5/4.3/3.6/3점."
            ),
        ),
        item(
            QUANT_ITEM_REGION,
            "지역업체 참여도",
            "4",
            section="지역업체 참여도",
            note=(
                "전남 업체 참여비율 40% 이상 4점, 30% 이상 3점, 20% 이상 2점, 그 미만 0점. "
                "지역제한이거나 지역업체 단독 참여이면 4점입니다."
            ),
        ),
        item(
            QUANT_ITEM_REPUTATION,
            "신인도",
            "4.5",
            kind=QUANT_LIMIT_KIND_REPUTATION,
            limit_min="-7",
            note=(
                "별표 7 가점·감점 합계를 직접 입력합니다. 가점은 수행능력 배점한도 안에서만 "
                "반영하며, 고용창출(시설분야 제외)과 폐기물 항목은 적용하지 않습니다."
            ),
        ),
        item(
            QUANT_ITEM_LABOR_PLAN,
            _LABOR_SECTION,
            "2",
            section=_LABOR_SECTION,
            note="임금 지급 확약서 1점과 법규 준수 확약서 1점이며 미제출은 0점입니다.",
        ),
        item(
            QUANT_ITEM_PRICE,
            "입찰가격",
            "50" if over_500m else "70",
            kind=QUANT_LIMIT_KIND_PRICE,
            section="입찰가격",
            limit_min=None,
        ),
    ]
    return tuple(items)


def _jeonnam_grades() -> tuple:
    # 값은 (5억 미만, 5억 이상) 점수이며 등급이 확인되지 않으면 최저등급입니다.
    rows = (
        (
            "AAA~BBB-",
            (*LOCAL_GRADE_UPPER_A, "BBB+", "BBB0", "BBB", "BBB-"),
            "19",
            "26",
        ),
        ("BB+~BB0", LOCAL_GRADE_BB, "19", "25"),
        ("BB-", ("BB-",), "18", "24"),
        ("B+~B-", LOCAL_GRADE_B, "17", "23"),
        ("CCC+이하", LOCAL_GRADE_CCC, "16", "22"),
        (LOCAL_LOWEST_GRADE_LABEL, (LOCAL_NO_GRADE_LABEL,), "16", "22"),
    )
    return tuple(
        local_credit_grade(group, codes, under, under, over, over)
        for group, codes, under, over in rows
    )


_JEONNAM = LocalQuantScoreTable(
    attachment="별표 1",
    table_name="전라남도 시설분야용역 적격심사",
    source=_SRC_JEONNAM,
    bands=local_quant_bands(
        (_jeonnam_items(False),) * 2 + (_jeonnam_items(True),) * 2,
    ),
    is_institution=True,
    grades=_jeonnam_grades(),
    region_auto=False,
    ability_includes_region=True,
)

REGION_TABLES: dict[str, LocalQuantScoreTable] = {
    "SERVC_LOCAL_JEONNAM_20230302_ATTACH_1_1_4": _JEONNAM,
}

# 아래 두 기관의 값은 evaluation_quant_institution_citation 의 _Column 인자입니다.
# 등급 점수 순서는 AAA~A-, BBB+, BBB0, BBB-, BB+~BB0, BB-, B+~B-, CCC+이하, 최저등급입니다.
_DTC_GRADES = ("25", "24.8", "24.6", "24.4", "24.2", "24", "23.8", "20", "20")
_DTC_LABOR_NOTE = "근로조건 이행확약서를 제출하면 5점, 제출하지 않으면 0점입니다."
_DTC_COMMON: dict[str, Any] = {
    "management": "25",
    "grades": _DTC_GRADES,
    "labor": "5",
    "labor_note": _DTC_LABOR_NOTE,
}

# 별표 1 은 추정가격 30억원 미만, 별표 1의 1 은 30억원 이상 열입니다.
_DTC_REGION_NOTE = (
    "대구 업체 참여비율 30% 이상 3점, 20% 이상 1점, 그 미만 0점. 대구 업체만 "
    "참여하거나 지역제한·공동수급 불허이면 3점입니다."
)
DTC_COLUMNS: tuple[dict[str, Any], ...] = (
    {
        **_DTC_COMMON,
        "band_key": "under_500m",
        "band_label": "추정가격 5억원 미만",
        "upper_bound": Decimal("500000000"),
        "price": "70",
    },
    {
        **_DTC_COMMON,
        "band_key": "over_500m",
        "band_label": "추정가격 5억원 이상 30억원 미만",
        "upper_bound": Decimal("3000000000"),
        "price": "60",
        "performance": "7",
        "performance_note": (
            "최근 5년 동일용역 실적 100%/70%/40%/10% 이상: 7/6/5/4점. 3개월 이상 계속 "
            "수행한 실적만 인정합니다. 10% 미만 점수는 원문에 없습니다."
        ),
        "region": "3",
        "region_note": _DTC_REGION_NOTE,
    },
    {
        **_DTC_COMMON,
        "band_key": "over_3b",
        "band_label": "추정가격 30억원 이상",
        "upper_bound": None,
        "price": "30",
        "performance": "37",
        "performance_note": (
            "최근 5년 동일용역 실적 100%/70%/40%/10% 이상: 37/35/33/31점. 10% 미만 점수는 "
            "원문에 없습니다."
        ),
        "region": "3",
        "region_note": _DTC_REGION_NOTE,
    },
)
DTC_TABLE: dict[str, Any] = {
    "attachment": "별표 1·1의 1",
    "table_name": "대구교통공사 시설분야용역 적격심사",
    "source": _SRC_DTC,
    "reputation": ("5.5", "-3"),
    "region_auto": True,
}

_ANSAN_MANAGEMENT_NOTE = (
    "재무제표(자기자본비율·유동비율)로 평가받는 경우에는 정량점수 총점을 직접 입력하십시오. "
    "서류를 내지 않으면 최저등급입니다."
)


def _ansan_column(
    band_key: str,
    band_label: str,
    upper_bound: Decimal | None,
    *,
    limit: str,
    ladder: str,
    grades: tuple[str, ...],
    price: str,
) -> dict[str, Any]:
    return {
        "band_key": band_key,
        "band_label": band_label,
        "upper_bound": upper_bound,
        "performance": limit,
        "performance_note": (f"최근 5년 용역 수행실적 100%/75%/50%/25%/0% 이상: {ladder}점."),
        "management": limit,
        "management_note": _ANSAN_MANAGEMENT_NOTE,
        "grades": grades,
        "price": price,
    }


ANSAN_COLUMNS: tuple[dict[str, Any], ...] = (
    _ansan_column(
        "under_200m",
        "추정가격 2억원 미만",
        Decimal("200000000"),
        limit="10",
        ladder="10/9/8/7/6",
        grades=("10", "10", "10", "10", "10", "9", "8", "6", "6"),
        price="80",
    ),
    _ansan_column(
        "over_200m",
        "추정가격 2억원 이상",
        None,
        limit="25",
        ladder="25/23/21/19/17",
        grades=("25", "25", "25", "25", "24", "23", "22", "19", "19"),
        price="50",
    ),
)
ANSAN_TABLE: dict[str, Any] = {
    "attachment": "별표 1-1·1-2",
    "table_name": "안산도시개발 일반용역 적격심사",
    "source": _SRC_ANSAN,
    # 신인도는 계약질서 준수정도 감점(최대 -3)만 있고 가점은 없습니다.
    "reputation": ("0", "-3"),
    "reputation_note": (
        "감점 합계를 직접 입력합니다. 서면경고 1회 -0.5, 2회 이상 -1, 부정당업자 제재기간 "
        "만료 후 그 제재기간에 해당하는 기간 중이면 -2점이며 가점은 없습니다."
    ),
}
