"""전북·광주 일반용역·단순노무 적격심사의 정량평가 배점표.

값의 근거는 각 표의 source 에 적은 원문 파일(data/sources/qualification/files)입니다.
등급이 없는 업체의 점수는 두 원문에 없어 등급표에 넣지 않습니다.
"""

from __future__ import annotations

from decimal import Decimal

from src.app.services.evaluation_quant_local import (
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

# 구간 순서는 2억 미만, 2억~5억, 5억~10억, 10억 이상입니다.
_BANDS: tuple[tuple[str, str, Decimal | None], ...] = (
    ("under_200m", "추정가격 2억원 미만", Decimal("200000000")),
    ("200m_500m", "추정가격 2억원 이상 5억원 미만", Decimal("500000000")),
    ("500m_1b", "추정가격 5억원 이상 10억원 미만", Decimal("1000000000")),
    ("over_1b", "추정가격 10억원 이상", None),
)
_SRC_JEONBUK = (
    "data/sources/qualification/files/jeonbuk/0238c8e43939_jb_general_2024_10.hwp "
    "별표 1·2 (부칙 제2024-10호, 2024-01-18 시행)"
)
_SRC_GWANGJU = (
    "data/sources/qualification/files/gj/5ec07a296ee0_별표.hwp 별표 1-1·3·5·7·8 "
    "(예규 제377호, 2022-11-15 시행)"
)

_UPPER = (
    "AAA",
    "AA+",
    "AA0",
    "AA-",
    "A+",
    "A0",
    "A-",
    "BBB+",
    "BBB0",
    "BBB",
    "BBB-",
)
_BB = ("BB+", "BB0", "BB")
_B = ("B+", "B0", "B", "B-")
_CCC = ("CCC+", "CCC", "CCC-", "CC", "C", "D")


def _grades(*rows: tuple[str, str, str, str]) -> tuple[LocalCreditGrade, ...]:
    groups = (
        ("AAA~BBB-", _UPPER),
        ("BB+~BB0", _BB),
        ("BB-", ("BB-",)),
        ("B+~B-", _B),
        ("CCC+이하", _CCC),
    )
    result = []
    for (group, codes), row in zip(groups, rows, strict=True):
        under_200m, to_500m, to_1b, over_1b = (Decimal(value) for value in row)
        result.append(LocalCreditGrade(group, codes, (under_200m, to_500m, to_1b, over_1b)))
    return tuple(result)


_JEONBUK_GRADES = _grades(
    ("10", "20", "26", "30"),
    ("9.8", "19.5", "25.2", "29.4"),
    ("9.6", "19", "24.4", "28.8"),
    ("9.4", "18.5", "23.6", "28.2"),
    ("6", "18", "23", "24"),
)
_GWANGJU_GRADES = _grades(
    ("8", "16", "28", "28"),
    ("8", "16", "27", "27"),
    ("7", "15", "26", "26"),
    ("6", "14", "25", "25"),
    ("5", "11", "22", "22"),
)

_JEONBUK_PERF_RATIOS = "100%/75%/50%/25%/0% 이상"
_JEONBUK_PERFORMANCE = (
    None,
    ("7", f"기준금액 대비 실적 {_JEONBUK_PERF_RATIOS}: 7/6.5/6/5.5/5점."),
    ("20", f"기준금액 대비 실적 {_JEONBUK_PERF_RATIOS}: 20/18/16/14/12점."),
    ("35", f"기준금액 대비 실적 {_JEONBUK_PERF_RATIOS}: 35/31/27/23/20점."),
)
_GWANGJU_PERF_TAIL = (
    "10% 미만 점수는 원문에 없습니다. 공고가 기술인력 항목을 추가하면 배점표가 달라지므로 "
    "정량점수 총점을 직접 입력하십시오."
)
_GWANGJU_PERF_LARGE = (
    "16",
    f"기준금액 대비 실적 100%/70%/40%/10% 이상: 16/13.9/11.8/9.6점. {_GWANGJU_PERF_TAIL}",
)
_GWANGJU_PERFORMANCE = (
    None,
    ("8", f"기준금액 대비 실적 100%/70%/40%/10% 이상: 8/6.9/5.8/4.8점. {_GWANGJU_PERF_TAIL}"),
    _GWANGJU_PERF_LARGE,
    _GWANGJU_PERF_LARGE,
)


def _jeonbuk_region_note(at_40: str, at_30: str, at_20: str) -> str:
    return (
        f"지역업체 합산 참여비율 40% 이상 {at_40}점, 30% 이상 {at_30}점, 20% 이상 {at_20}점, "
        "그 미만 0점. 지역제한을 하거나 지역업체 참여도를 적용하지 않아 배점한도를 수행능력에 "
        "합산한다고 공고에 명시되어 있으면 그 공고에 따라 입력하십시오."
    )


_JEONBUK_REGION = (
    None,
    ("3", _jeonbuk_region_note("3", "2.5", "2")),
    ("4", _jeonbuk_region_note("4", "3", "2")),
    ("5", _jeonbuk_region_note("5", "4", "3")),
)
_GWANGJU_REGION_ITEM = (
    "4",
    "지역업체 참여비율 40% 이상 4점, 30% 이상 3점, 20% 이상 2점, 그 미만 0점. 지역제한 금액 "
    "미만 사업이 지역제한이거나 지역업체가 단독 또는 지역업체끼리 입찰하면 4점을 입력하십시오.",
)
_GWANGJU_REGION = (None, _GWANGJU_REGION_ITEM, _GWANGJU_REGION_ITEM, _GWANGJU_REGION_ITEM)

_JEONBUK_MANAGEMENT_NOTE = (
    "재무비율 또는 종합평가(재무비율+신용평가)로 평가받는 경우에는 "
    "정량점수 총점을 직접 입력하십시오."
)
_GWANGJU_MANAGEMENT_NOTE = "재무비율로 평가받는 경우에는 정량점수 총점을 직접 입력하십시오."

_JEONBUK_REPUTATION_NOTE = (
    "가점·감점 합계를 직접 입력합니다. 가점은 수행능력 배점한도 안에서만 반영합니다. "
    "중소기업만 참여하는 입찰에는 중소기업 가점이 없습니다. 감점에는 하도급법 위반, 임금체불 "
    "명단 공개, 근로조건 이행확약서 미제출(단순노무용역만, -5점)이 있습니다."
)
_GWANGJU_REPUTATION_NOTE = (
    "가점·감점 합계를 직접 입력합니다. 가점은 수행능력 배점한도 안에서만 반영합니다. "
    "감점에는 지연배상금 부과(최근 1년, 당해 발주기관)와 노동관련법 위반(단순노무형만)이 "
    "있습니다."
)
_GWANGJU_SPECIAL_REPUTATION_NOTE = (
    f"{_GWANGJU_REPUTATION_NOTE} 2억원 미만은 최근 5년(창업기업·소기업·소상공인 7년) "
    "실적합계가 기초금액 이상이면 특별 신인도 1점을 더합니다. 인정범위와 기준금액은 공고를 "
    "확인하십시오."
)
_GWANGJU_LABOR_NOTE = (
    "임금 지급 확약서와 근로기준법 등 관련법규 준수 확약서를 제출하면 2점, 미제출이면 0점입니다."
)


def _item(
    key: str,
    name: str,
    limit: str,
    *,
    source: str,
    kind: str = QUANT_LIMIT_KIND_SCORE,
    section_no: str = "I",
    section: str = "해당용역 수행능력",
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
    attachment: str,
    source: str,
    performance: tuple[tuple[str, str] | None, ...],
    management: tuple[str, str, str, str],
    management_note: str,
    region: tuple[tuple[str, str] | None, ...],
    labor_plan: bool,
    bonus: tuple[str, str, str, str],
    penalty: str,
    price: tuple[str, str, str, str],
    reputation_notes: tuple[str, str, str, str],
    grades: tuple[LocalCreditGrade, ...],
    ability_includes_region: bool,
) -> LocalQuantScoreTable:
    bands = []
    for index, (band_key, band_label, upper_bound) in enumerate(_BANDS):
        items: list[QuantScoreItem] = []
        perf = performance[index]
        if perf is not None:
            limit, note = perf
            items.append(_item(QUANT_ITEM_PERFORMANCE, "이행실적", limit, source=source, note=note))
        items.append(
            _item(
                QUANT_ITEM_MANAGEMENT,
                "경영상태(신용평가등급)",
                management[index],
                source=source,
                kind=QUANT_LIMIT_KIND_CREDIT_GRADE,
                limit_min=None,
                note=management_note,
            )
        )
        region_item = region[index]
        if region_item is not None:
            limit, note = region_item
            items.append(
                _item(
                    QUANT_ITEM_REGION,
                    "지역업체 참여도",
                    limit,
                    source=source,
                    section_no="II",
                    section="지역업체 참여도",
                    note=note,
                )
            )
        if labor_plan:
            items.append(
                _item(
                    QUANT_ITEM_LABOR_PLAN,
                    "근로조건 이행계획의 적정성",
                    "2",
                    source=source,
                    section_no="II",
                    section="근로조건 이행계획의 적정성",
                    note=_GWANGJU_LABOR_NOTE,
                )
            )
        items.append(
            _item(
                QUANT_ITEM_REPUTATION,
                "신인도",
                bonus[index],
                source=source,
                kind=QUANT_LIMIT_KIND_REPUTATION,
                limit_min=penalty,
                note=reputation_notes[index],
            )
        )
        items.append(
            _item(
                QUANT_ITEM_PRICE,
                "입찰가격",
                price[index],
                source=source,
                kind=QUANT_LIMIT_KIND_PRICE,
                section_no="II",
                section="입찰가격",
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
        attachment=attachment,
        table_name=table_name,
        source=source,
        bands=tuple(bands),
        is_institution=True,
        grades=grades,
        region_auto=False,
        ability_includes_region=ability_includes_region,
    )


_JEONBUK_TABLE = _table(
    table_name="전북특별자치도 일반용역 적격심사",
    attachment="별표 1",
    source=_SRC_JEONBUK,
    performance=_JEONBUK_PERFORMANCE,
    management=("10", "20", "26", "30"),
    management_note=_JEONBUK_MANAGEMENT_NOTE,
    region=_JEONBUK_REGION,
    labor_plan=False,
    bonus=("5.5", "5.5", "5.5", "5.5"),
    penalty="-15",
    price=("90", "70", "50", "30"),
    reputation_notes=(_JEONBUK_REPUTATION_NOTE,) * 4,
    grades=_JEONBUK_GRADES,
    ability_includes_region=True,
)
_GWANGJU_TABLE = _table(
    table_name="광주광역시 청소·시설물경비·시설물관리용역 적격심사",
    attachment="별표 1-1",
    source=_SRC_GWANGJU,
    performance=_GWANGJU_PERFORMANCE,
    management=("8", "16", "28", "28"),
    management_note=_GWANGJU_MANAGEMENT_NOTE,
    region=_GWANGJU_REGION,
    labor_plan=True,
    # 2억 미만은 일반 신인도 6점에 특별 신인도 1점을 더합니다.
    bonus=("7.0", "6.0", "6.0", "6.0"),
    penalty="-3",
    # 광주는 5억원 이상이 한 열이라 10억원 이상도 50점입니다.
    price=("90", "70", "50", "50"),
    reputation_notes=(
        _GWANGJU_SPECIAL_REPUTATION_NOTE,
        _GWANGJU_REPUTATION_NOTE,
        _GWANGJU_REPUTATION_NOTE,
        _GWANGJU_REPUTATION_NOTE,
    ),
    grades=_GWANGJU_GRADES,
    ability_includes_region=False,
)

REGION_TABLES: dict[str, LocalQuantScoreTable] = {
    "SERVC_LOCAL_JEONBUK_20240118_ATTACH_01": _JEONBUK_TABLE,
    "SERVC_LOCAL_JEONBUK_20240118_SIMPLE_LABOR": _JEONBUK_TABLE,
    "SERVC_LOCAL_GWANGJU_20221115_ATTACH_1_1": _GWANGJU_TABLE,
}
