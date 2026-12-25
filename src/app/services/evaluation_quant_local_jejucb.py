"""제주·충북 일반용역과 단순노무, 세종 시설분야용역의 정량평가 배점표.

값의 근거는 각 표의 source 에 적은 원문 파일(data/sources/qualification/files)입니다.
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

# 아래 배점 튜플은 모두 이 구간 순서(2억 미만부터 10억 이상)입니다.
_BANDS: tuple[tuple[str, str, Decimal | None], ...] = (
    ("under_200m", "추정가격 2억원 미만", Decimal("200000000")),
    ("200m_500m", "추정가격 2억원 이상 5억원 미만", Decimal("500000000")),
    ("500m_1b", "추정가격 5억원 이상 10억원 미만", Decimal("1000000000")),
    ("over_1b", "추정가격 10억원 이상", None),
)

_SRC_DIR = "data/sources/qualification/files"
_SRC_JEJU = (
    f"{_SRC_DIR}/jeju/35eb99d49807 별표 1(개정 2023.12.13), 1729861c4675 별표 2 신인도, "
    "a7780d2330f3 별표 3 (예규 82호)"
)
_SRC_CB = f"{_SRC_DIR}/cb/bc661e78176a 별표 1 (공고 제2023-1428호, 파일 형식은 PDF)"
_SRC_SEJONG = (
    f"{_SRC_DIR}/sejong/1f26b28b4932 별표 2(개정 2025.11.14), 312733bfaf42 별표 6, "
    "41f747eeda59 별표 7 (예규 32호)"
)

_UPPER_A = ("AAA", "AA+", "AA0", "AA-", "A+", "A0", "A-")
_BB = ("BB+", "BB0", "BB")
_B = ("B+", "B0", "B", "B-")
_CCC = ("CCC+", "CCC", "CCC-", "CC", "C", "D")


def _grade(group: str, codes: tuple[str, ...], *scores: str) -> LocalCreditGrade:
    under_200m, to_500m, to_1b, over_1b = (Decimal(value) for value in scores)
    return LocalCreditGrade(group, codes, (under_200m, to_500m, to_1b, over_1b))


# 서류를 내지 않으면 최저등급입니다(제주 별표 3 3.나).
_JEJU_GRADES = (
    _grade("AAA", ("AAA",), "10", "15", "20", "30"),
    _grade("AA+~AA-", ("AA+", "AA0", "AA-"), "9.7", "14.7", "19.7", "29.7"),
    _grade("A+", ("A+",), "9.5", "14.5", "19.5", "29.5"),
    _grade("A0", ("A0",), "9.3", "14.3", "19.3", "29.3"),
    _grade("A-", ("A-",), "9", "14", "19", "29"),
    _grade("BBB+", ("BBB+",), "8.7", "13.7", "18.7", "28.7"),
    _grade("BBB0", ("BBB0", "BBB"), "8.5", "13.5", "18.5", "28.5"),
    _grade("BBB-", ("BBB-",), "8.3", "13.3", "18.3", "28.3"),
    # 2억~5억의 12점은 다른 구간과 간격이 다르지만 원문 값입니다.
    _grade("BB+~BB0", _BB, "8", "12", "18", "28"),
    _grade("BB-", ("BB-",), "7.7", "11.7", "17.7", "27.7"),
    _grade("B+~B-", _B, "7.5", "11.5", "17.5", "27.5"),
    _grade("CCC+이하", _CCC, "7", "10", "15", "25"),
    _grade(LOWEST_GRADE_LABEL, (NO_GRADE_LABEL,), "7", "10", "15", "25"),
)

# 등급이 확인되지 않으면 최저등급입니다(충북 별표 1 경영상태 주 6).
_CB_GRADES = (
    _grade("AAA~BBB-", (*_UPPER_A, "BBB+", "BBB0", "BBB", "BBB-"), "10", "15", "20", "30"),
    _grade("BB+~BB0", _BB, "10", "15", "20", "29"),
    _grade("BB-", ("BB-",), "9", "14", "19", "28"),
    _grade("B+~B-", _B, "8", "13", "18", "27"),
    _grade("CCC+이하", _CCC, "6", "10", "15", "24"),
    _grade(LOWEST_GRADE_LABEL, (NO_GRADE_LABEL,), "6", "10", "15", "24"),
)


def _sejong_grade(group: str, codes: tuple[str, ...], score: str) -> LocalCreditGrade:
    return _grade(group, codes, score, score, score, score)


# 별표 6 의 25점 열입니다. 확인서를 내지 않으면 최저등급입니다(별표 6 주 3).
_SEJONG_GRADES = (
    _sejong_grade("AAA~A-", _UPPER_A, "25"),
    _sejong_grade("BBB+", ("BBB+",), "24.8"),
    _sejong_grade("BBB0", ("BBB0", "BBB"), "24.7"),
    _sejong_grade("BBB-", ("BBB-",), "24.6"),
    _sejong_grade("BB+~BB0", _BB, "24.5"),
    _sejong_grade("BB-", ("BB-",), "24.3"),
    _sejong_grade("B+~B-", _B, "24"),
    _sejong_grade("CCC+이하", _CCC, "20"),
    _sejong_grade(LOWEST_GRADE_LABEL, (NO_GRADE_LABEL,), "20"),
)

_PERFORMANCE_SECTION = ("I", "해당용역 수행능력")
_REGION_SECTION = ("II", "지역업체 참여도")
_PRICE_SECTION = ("II", "입찰가격")


def _item(
    key: str,
    name: str,
    limit: str,
    *,
    kind: str,
    source: str,
    section: tuple[str, str] = _PERFORMANCE_SECTION,
    limit_min: str | None = "0",
    note: str | None = None,
) -> QuantScoreItem:
    return QuantScoreItem(
        section_no=section[0],
        section_name=section[1],
        item_key=key,
        item_name=name,
        limit=Decimal(limit),
        limit_kind=kind,
        source=source,
        limit_min=Decimal(limit_min) if limit_min is not None else None,
        note=note,
    )


def _management(limit: str, source: str, note: str) -> QuantScoreItem:
    return _item(
        QUANT_ITEM_MANAGEMENT,
        "경영상태(신용평가등급)",
        limit,
        kind=QUANT_LIMIT_KIND_CREDIT_GRADE,
        source=source,
        limit_min=None,
        note=note,
    )


def _reputation(limit: str, limit_min: str, source: str, note: str) -> QuantScoreItem:
    return _item(
        QUANT_ITEM_REPUTATION,
        "신인도",
        limit,
        kind=QUANT_LIMIT_KIND_REPUTATION,
        source=source,
        limit_min=limit_min,
        note=note,
    )


def _price(limit: str, source: str) -> QuantScoreItem:
    return _item(
        QUANT_ITEM_PRICE,
        "입찰가격",
        limit,
        kind=QUANT_LIMIT_KIND_PRICE,
        source=source,
        section=_PRICE_SECTION,
        limit_min=None,
    )


def _bands(items_by_band: tuple[tuple[QuantScoreItem, ...], ...]) -> tuple[QuantScoreBand, ...]:
    return tuple(
        QuantScoreBand(
            band_key=key,
            band_label=label,
            items=items,
            total_limit=Decimal("100"),
            upper_bound=upper,
        )
        for (key, label, upper), items in zip(_BANDS, items_by_band, strict=True)
    )


_RATIO_NOTE = "재무비율로 평가받는 경우에는 정량점수 총점을 직접 입력하십시오."


def _jeju_items(
    performance: tuple[str, str] | None, management: str, price: str
) -> tuple[QuantScoreItem, ...]:
    items: list[QuantScoreItem] = []
    if performance is not None:
        limit, ladder = performance
        items.append(
            _item(
                QUANT_ITEM_PERFORMANCE,
                "이행실적",
                limit,
                kind=QUANT_LIMIT_KIND_SCORE,
                source=_SRC_JEJU,
                note=(
                    f"당해용역 기초금액 대비 실적 100%/75%/50%/25%/0% 이상: {ladder}점. "
                    "최근 5년(소기업·소상공인·창업기업 7년)."
                ),
            )
        )
    items.append(_management(management, _SRC_JEJU, _RATIO_NOTE))
    items.append(
        _reputation(
            "14",
            "-15",
            _SRC_JEJU,
            "지역업체·공동수급 가점을 포함한 가감 합계를 직접 입력합니다. 가점은 수행능력 "
            "배점한도 안에서만 반영합니다. 지역제한 입찰은 제주 업체 가점을 평가하지 않고, "
            "근로조건 이행확약서 미제출 -5점은 단순노무에만 적용합니다.",
        )
    )
    items.append(_price(price, _SRC_JEJU))
    return tuple(items)


def _cb_items(
    performance: tuple[str, str] | None, management: str, bonus: str, price: str
) -> tuple[QuantScoreItem, ...]:
    items: list[QuantScoreItem] = []
    if performance is not None:
        limit, ladder = performance
        items.append(
            _item(
                QUANT_ITEM_PERFORMANCE,
                "이행실적",
                limit,
                kind=QUANT_LIMIT_KIND_SCORE,
                source=_SRC_CB,
                note=(
                    f"기준금액 대비 실적 100%/75%/50%/25%/25% 미만: {ladder}점. "
                    "최근 5년(소기업·소상공인·창업기업 7년). 기술능력을 별도 평가하는 공고는 "
                    "배점이 달라 정량점수 총점을 직접 입력하십시오."
                ),
            )
        )
    items.append(_management(management, _SRC_CB, _RATIO_NOTE))
    if performance is not None:
        items.append(
            _item(
                QUANT_ITEM_REGION,
                "지역업체 참여도",
                "5",
                kind=QUANT_LIMIT_KIND_SCORE,
                source=_SRC_CB,
                section=_REGION_SECTION,
                note=(
                    "참여비율 40% 이상 5점, 30% 이상 4점, 20% 이상 3점, 10% 이상 2점, "
                    "10% 미만 1점. 충북 업체 단독·지역업체 간 공동, 지역제한, 공동수급 불허는 "
                    "5점."
                ),
            )
        )
    items.append(
        _reputation(
            bonus,
            "-7",
            _SRC_CB,
            "가점·감점 합계를 직접 입력합니다. 가점은 수행능력 배점한도 안에서만 반영합니다. "
            "근로조건 이행확약서 미제출(적용대상 용역)은 -2점입니다.",
        )
    )
    items.append(_price(price, _SRC_CB))
    return tuple(items)


def _sejong_items(performance: bool, price: str) -> tuple[QuantScoreItem, ...]:
    items: list[QuantScoreItem] = []
    if performance:
        items.append(
            _item(
                QUANT_ITEM_PERFORMANCE,
                "이행실적",
                "7",
                kind=QUANT_LIMIT_KIND_SCORE,
                source=_SRC_SEJONG,
                note=(
                    "동일용역 실적 100%/70%/40%/10% 이상: 7/6/5/4점. 최근 5년(소기업·"
                    "소상공인·창업기업 7년). 10% 미만 점수는 원문에 없습니다."
                ),
            )
        )
    items.append(
        _management(
            "25",
            _SRC_SEJONG,
            "신용평가등급으로만 평가합니다."
            if performance
            else "소기업·소상공인·창업기업은 최고점 특례가 있으므로 해당하면 정량점수 총점을 "
            "직접 입력하십시오.",
        )
    )
    items.append(
        _reputation(
            "4.75",
            "-2",
            _SRC_SEJONG,
            "가점·감점 합계를 직접 입력합니다. 가점은 수행능력 배점한도 안에서만 반영합니다.",
        )
    )
    if performance:
        items.append(
            _item(
                QUANT_ITEM_REGION,
                "지역업체 참여도",
                "3",
                kind=QUANT_LIMIT_KIND_SCORE,
                source=_SRC_SEJONG,
                section=_REGION_SECTION,
                note=(
                    "참여비율 30% 이상 3점, 20% 이상 2점, 20% 미만 0점. 세종 업체 단독은 "
                    "3점. 공고에서 이 항목을 적용하지 않는다고 하면 3점을 입력하십시오."
                ),
            )
        )
    items.append(
        _item(
            QUANT_ITEM_LABOR_PLAN,
            "근로조건 이행계획",
            "5",
            kind=QUANT_LIMIT_KIND_SCORE,
            source=_SRC_SEJONG,
            section=("III", "근로조건 이행계획의 적정성"),
            note="확약서 제출 5점, 미제출 0점. 고용승계 확약은 청소용역에 한정합니다.",
        )
    )
    items.append(_price(price, _SRC_SEJONG))
    return tuple(items)


_JEJU_TABLE = LocalQuantScoreTable(
    attachment="별표 1",
    table_name="제주특별자치도 일반용역 적격심사",
    source=_SRC_JEJU,
    bands=_bands(
        (
            _jeju_items(None, "10", "90"),
            _jeju_items(("15", "15/13.5/12/10.5/9"), "15", "70"),
            _jeju_items(("30", "30/27/24/21/18"), "20", "50"),
            _jeju_items(("40", "40/36/32/28/24"), "30", "30"),
        )
    ),
    is_institution=True,
    grades=_JEJU_GRADES,
    region_auto=False,
    ability_includes_region=False,
)

_CB_TABLE = LocalQuantScoreTable(
    attachment="별표 1",
    table_name="충청북도 일반용역 적격심사",
    source=_SRC_CB,
    bands=_bands(
        (
            _cb_items(None, "10", "10", "90"),
            _cb_items(("10", "10/9/8/7/6"), "15", "12", "70"),
            _cb_items(("25", "25/22.5/20/17.5/15"), "20", "12", "50"),
            _cb_items(("35", "35/31.5/28/24.5/21"), "30", "12", "30"),
        )
    ),
    is_institution=True,
    grades=_CB_GRADES,
    # 원문은 공동수급 불허 입찰에 조건 없이 배점한도를 줍니다.
    region_auto=True,
    ability_includes_region=False,
)

_SEJONG_TABLE = LocalQuantScoreTable(
    attachment="별표 2",
    table_name="세종특별자치시 시설분야용역 적격심사",
    source=_SRC_SEJONG,
    bands=_bands(
        (
            _sejong_items(False, "70"),
            _sejong_items(False, "70"),
            _sejong_items(True, "60"),
            _sejong_items(True, "60"),
        )
    ),
    is_institution=True,
    grades=_SEJONG_GRADES,
    region_auto=False,
    # 별표 2 의 수행능력 소계(32점)에는 지역업체 참여도가 없습니다.
    ability_includes_region=False,
)

REGION_TABLES: dict[str, LocalQuantScoreTable] = {
    "SERVC_LOCAL_JEJU_20240101_ATTACH_01": _JEJU_TABLE,
    "SERVC_LOCAL_JEJU_20240101_SIMPLE_LABOR": _JEJU_TABLE,
    "SERVC_LOCAL_CB_20231020_ATTACH_01": _CB_TABLE,
    "SERVC_LOCAL_CB_20231020_SIMPLE_LABOR": _CB_TABLE,
    "SERVC_LOCAL_SEJONG_20251201_ATTACH_02": _SEJONG_TABLE,
}
