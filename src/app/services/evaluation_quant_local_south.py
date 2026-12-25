"""경남·부산 시·도 일반용역 적격심사의 정량평가 배점표.

값의 근거는 각 표의 source 에 적은 원문 파일(data/sources/qualification/files)입니다.
경영상태는 신용평가등급만 지원합니다.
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

_BANDS = (
    ("under_200m", "추정가격 2억원 미만", Decimal("200000000"), "90"),
    ("200m_500m", "추정가격 2억원 이상 5억원 미만", Decimal("500000000"), "70"),
    ("500m_1b", "추정가격 5억원 이상 10억원 미만", Decimal("1000000000"), "50"),
    ("over_1b", "추정가격 10억원 이상", None, "30"),
)

_SRC_DIR = "data/sources/qualification/files"
_SRC_GN = (
    f"{_SRC_DIR}/gn/63107ac1756e 경상남도 일반용역 등 적격심사 세부기준(23.1.30. 시행, "
    "공고 제2023-23호) 별표 1"
)
_SRC_BUSAN = f"{_SRC_DIR}/busan/b142d8a724f1, 242b87586a42 (부산광역시 공고 제2025-1981호) 별표 1"

_UPPER_A = ("AAA", "AA+", "AA0", "AA-", "A+", "A0", "A-")
_BB = ("BB+", "BB0", "BB")
_B = ("B+", "B0", "B", "B-")
_CCC = ("CCC+", "CCC", "CCC-", "CC", "C", "D")


def _grade(group: str, codes: tuple[str, ...], *scores: str) -> LocalCreditGrade:
    under_200m, to_500m, to_1b, over_1b = (Decimal(value) for value in scores)
    return LocalCreditGrade(group, codes, (under_200m, to_500m, to_1b, over_1b))


# 점수 열은 2억 미만, 2억~5억, 5억~10억, 10억 이상 순서입니다.
# 서류를 내지 않으면 최저등급입니다(경남 서류 미제출 조항, 부산 별표 1 경영상태 주6).
_GN_GRADES = (
    _grade("AAA~BBB-", (*_UPPER_A, "BBB+", "BBB0", "BBB", "BBB-"), "10", "15", "20", "30"),
    _grade("BB+~BB0", _BB, "9.8", "14.7", "19", "29"),
    _grade("BB-", ("BB-",), "9.6", "14.4", "18", "28"),
    _grade("B+~B-", _B, "9.4", "14", "17", "27"),
    _grade("CCC+이하", _CCC, "7", "13", "16", "26"),
    _grade(LOWEST_GRADE_LABEL, (NO_GRADE_LABEL,), "7", "13", "16", "26"),
)

_BUSAN_GRADES = (
    _grade("AAA~BBB0", (*_UPPER_A, "BBB+", "BBB0", "BBB"), "10", "15", "20", "30"),
    _grade("BBB-", ("BBB-",), "10", "15", "20", "29.5"),
    _grade("BB+~BB0", _BB, "10", "14.5", "19.5", "29"),
    _grade("BB-", ("BB-",), "9", "14", "19", "28"),
    _grade("B+~B-", _B, "8", "13", "18", "27"),
    _grade("CCC+이하", _CCC, "6", "10", "15", "24"),
    _grade(LOWEST_GRADE_LABEL, (NO_GRADE_LABEL,), "6", "10", "15", "24"),
)

# 이행실적 배점은 2억 미만에는 없습니다. 값은 (배점한도, 실적비율별 점수)입니다.
_GN_PERFORMANCE = (
    None,
    ("10", "10/9/8/7/6"),
    ("25", "25/23/21/18/15"),
    ("35", "35/31/27/23/20"),
)
_BUSAN_PERFORMANCE = (
    None,
    ("10", "10/9/8/7/6"),
    ("25", "25/22.5/20/17.5/15"),
    ("35", "35/31.5/28/24.5/21"),
)

_MANAGEMENT_LIMITS = ("10", "15", "20", "30")

_GN_MANAGEMENT_NOTE = "재무비율로 평가받는 경우에는 정량점수 총점을 직접 입력하십시오."
_BUSAN_MANAGEMENT_NOTE = (
    "재무비율로 평가받는 경우에는 정량점수 총점을 직접 입력하십시오. "
    "신용평가등급이 확인되지 않으면 최저등급입니다."
)

# 경남은 배점한도 합산을 입찰공고에 명시하도록 해 공동수급 불허만으로는 확정할 수 없습니다.
_GN_REGION_NOTE = (
    "참여비율 40% 이상 5점, 25% 이상 4점, 10% 이상 3점, 그 미만 0점. 지역업체 단독입찰·"
    "지역업체 간 공동입찰이거나, 공고에 배점한도를 합산한다고 적혀 있으면 5점을 입력하십시오."
)
_BUSAN_REGION_NOTE = (
    "참여비율 40% 이상 5점, 30% 이상 4점, 20% 이상 3점, 10% 이상 2점, 그 미만 1점. "
    "지역업체 단독입찰·지역업체 간 공동입찰이거나 지역제한 공고이면 5점을 입력하십시오."
)

_GN_REPUTATION_NOTE = (
    "가점·감점 합계를 직접 입력합니다. 가점은 수행능력 배점한도 안에서만 반영합니다."
)
_GN_SPECIAL_NOTE = (
    "특별신인도 합계를 직접 입력합니다. 최근 5년(창업기업·소기업·소상공인 7년) 실적합계가 "
    "기초금액 이상이면 2점, 안전보건 인증 2점, 사망재해·산재은폐와 중대재해 각 -1점. "
    "가점은 수행능력 배점한도 안에서만 반영합니다."
)
_BUSAN_REPUTATION_NOTE = (
    "가점·감점 합계를 직접 입력합니다. 가점은 수행능력 배점한도 안에서만 반영합니다. "
    "중대재해·산재은폐 각 -1점, 임금체불 명단공개 건당 -0.4점(한도 -1점)."
)
_BUSAN_SPECIAL_NOTE = (
    " 2억원 미만은 최근 3년 실적합계가 기초금액 이상이면 특별신인도 2점을 가점에 더합니다."
)
_BUSAN_SIMPLE_NOTE = " 단순노무용역은 근로조건 보호지침 확약서 미제출 시 -2점입니다."


def _item(
    key: str,
    name: str,
    limit: str,
    *,
    kind: str,
    source: str,
    section: str = "해당용역 수행능력",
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
        source=source,
        limit_min=Decimal(limit_min) if limit_min is not None else None,
        note=note,
    )


def _table(
    *,
    table_name: str,
    source: str,
    performance: tuple[tuple[str, str] | None, ...],
    performance_note: str,
    management_note: str,
    region_note: str,
    reputation: tuple[tuple[str, str, str], ...],
    grades: tuple[LocalCreditGrade, ...],
    ability_includes_region: bool,
    region_auto: bool,
) -> LocalQuantScoreTable:
    """구간 순서(2억 미만부터)의 값으로 배점표를 만듭니다. 2억 미만은 이행실적·지역 항목이 없습니다."""
    bands = []
    for index, (band_key, band_label, upper_bound, price_limit) in enumerate(_BANDS):
        items: list[QuantScoreItem] = []
        perf = performance[index]
        if perf is not None:
            limit, ladder = perf
            items.append(
                _item(
                    QUANT_ITEM_PERFORMANCE,
                    "이행실적",
                    limit,
                    kind=QUANT_LIMIT_KIND_SCORE,
                    source=source,
                    note=f"기준금액 대비 실적 100%/75%/50%/25%/0% 이상: {ladder}점."
                    f"{performance_note}",
                )
            )
        items.append(
            _item(
                QUANT_ITEM_MANAGEMENT,
                "경영상태(신용평가등급)",
                _MANAGEMENT_LIMITS[index],
                kind=QUANT_LIMIT_KIND_CREDIT_GRADE,
                source=source,
                limit_min=None,
                note=management_note,
            )
        )
        if perf is not None:
            items.append(
                _item(
                    QUANT_ITEM_REGION,
                    "지역업체 참여도",
                    "5",
                    kind=QUANT_LIMIT_KIND_SCORE,
                    source=source,
                    section="지역업체 참여도",
                    section_no="II",
                    note=region_note,
                )
            )
        bonus, penalty, reputation_note = reputation[index]
        items.append(
            _item(
                QUANT_ITEM_REPUTATION,
                "신인도",
                bonus,
                kind=QUANT_LIMIT_KIND_REPUTATION,
                source=source,
                limit_min=penalty,
                note=reputation_note,
            )
        )
        items.append(
            _item(
                QUANT_ITEM_PRICE,
                "입찰가격",
                price_limit,
                kind=QUANT_LIMIT_KIND_PRICE,
                source=source,
                section="입찰가격",
                section_no="II",
                limit_min=None,
            )
        )
        bands.append(
            QuantScoreBand(
                band_key=band_key,
                band_label=band_label,
                items=tuple(items),
                total_limit=Decimal("100"),
                upper_bound=upper_bound,
            )
        )
    return LocalQuantScoreTable(
        attachment="별표 1",
        table_name=table_name,
        source=source,
        bands=tuple(bands),
        is_institution=True,
        grades=grades,
        ability_includes_region=ability_includes_region,
        region_auto=region_auto,
    )


def _busan(*, simple_labor: bool) -> LocalQuantScoreTable:
    suffix = _BUSAN_SIMPLE_NOTE if simple_labor else ""
    over = ("14.5", "-5", _BUSAN_REPUTATION_NOTE + suffix)
    return _table(
        table_name="부산광역시 일반용역 적격심사",
        source=_SRC_BUSAN,
        performance=_BUSAN_PERFORMANCE,
        performance_note=(
            " 공고가 기술능력 별도평가를 지정하면 정량점수 총점을 직접 입력하십시오."
        ),
        management_note=_BUSAN_MANAGEMENT_NOTE,
        region_note=_BUSAN_REGION_NOTE,
        reputation=(
            ("16.5", "-5", _BUSAN_REPUTATION_NOTE + _BUSAN_SPECIAL_NOTE + suffix),
            over,
            over,
            over,
        ),
        grades=_BUSAN_GRADES,
        ability_includes_region=False,
        region_auto=True,
    )


_GN_OVER = ("10.5", "-4", _GN_REPUTATION_NOTE)

REGION_TABLES: dict[str, LocalQuantScoreTable] = {
    "SERVC_LOCAL_GN_20230105_ATTACH_01": _table(
        table_name="경상남도 일반용역 적격심사",
        source=_SRC_GN,
        performance=_GN_PERFORMANCE,
        performance_note="",
        management_note=_GN_MANAGEMENT_NOTE,
        region_note=_GN_REGION_NOTE,
        reputation=(("4", "-2", _GN_SPECIAL_NOTE), _GN_OVER, _GN_OVER, _GN_OVER),
        grades=_GN_GRADES,
        ability_includes_region=True,
        region_auto=False,
    ),
    "SERVC_LOCAL_BUSAN_20250626_ATTACH_01": _busan(simple_labor=False),
    "SERVC_LOCAL_BUSAN_20250626_SIMPLE_LABOR": _busan(simple_labor=True),
}
