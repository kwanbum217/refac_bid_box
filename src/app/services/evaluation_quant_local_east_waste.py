"""강원(폐기물·생활폐기물)·전북·세종·대구·울산 폐기물처리용역 적격심사 정량평가 배점표.

값의 근거는 각 표의 source 에 적은 원문 파일(data/sources/qualification/files)입니다.
구간 순서는 2억 미만, 2억~5억, 5억~10억, 10억 이상이며, 원문 구간이 더 넓으면 같은 열을
이어지는 구간에 반복합니다.

원문이 정하지 않았거나 입력으로 받지 않는 값은 계산하지 않고 항목 안내에 적습니다.
결격사유 감점은 입력 항목이 아닙니다. 세종 생활폐기물(별표 4의2)은 원문과 가격 규칙이 모두
추정가격 40억원을 경계로 하므로 40억원 미만·이상의 두 구간만 둡니다.

대구(별표 4)는 원문이 "지역제한 금액" 이상·미만으로 나누고 그 금액을 정의하지 않습니다. 가격
규칙과 같이 5억원을 경계로 계산하며 항목 안내에 이를 적습니다.
"""

from __future__ import annotations

from decimal import Decimal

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
    QUANT_ITEM_TECHNICAL,
    QUANT_LIMIT_KIND_CREDIT_GRADE,
    QUANT_LIMIT_KIND_PRICE,
    QUANT_LIMIT_KIND_REPUTATION,
    QUANT_LIMIT_KIND_SCORE,
    LocalCreditGrade,
    LocalQuantScoreTable,
    QuantScoreBand,
    QuantScoreItem,
    local_credit_grade,
    local_quant_bands,
    local_quant_item,
)

_SRC_DIR = "data/sources/qualification/files"
_SRC_DAEGU = (
    f"{_SRC_DIR}/daegu/7560ea7a13d3 별표 4, ed622ea10b74 별표 6, 6ffd81f56c23·2b416ab3a13f "
    "별표 7 (예규 제223호·제238호)"
)
_SRC_GANGWON = (
    f"{_SRC_DIR}/gwd/37662723039f 별표 2, 3add1ab2e30f 별표 4, a1075e67a6bd 별표 6 (예규 제832호)"
)
_SRC_GANGWON_HOUSEHOLD = (
    f"{_SRC_DIR}/gwd/76a0b1f8e227 별표 3, 3add1ab2e30f 별표 4, 773f9d827a9d 별표 5, "
    "a1075e67a6bd 별표 6 (예규 제832호)"
)
_SRC_JEONBUK = f"{_SRC_DIR}/jeonbuk/0238c8e43939 별표 3·4 (예규 제2024-10호)"
_SRC_SEJONG = (
    f"{_SRC_DIR}/sejong/4e5dbb7cfbd2 별표 4, 1f26b28b4932 별표 2, 312733bfaf42 별표 6, "
    "41f747eeda59 별표 7"
)
_SRC_SEJONG_HOUSEHOLD = (
    f"{_SRC_DIR}/sejong/c56401ffa014 별표 4의2, 1f26b28b4932 별표 2, 312733bfaf42 별표 6, "
    "41f747eeda59 별표 7"
)
_SRC_ULSAN = f"{_SRC_DIR}/ulsan/0a4c5d79ff9d 별표 2·3·5 (공고 제2022-1100호)"

_TECHNICAL_NAME = "기술능력(기술인력·기술보유)"
_RATIO_NOTE = "재무비율로 평가받는 경우에는 정량점수 총점을 직접 입력하십시오."
_REPUTATION_NOTE = (
    "가점·감점 합계를 직접 입력합니다. 가점은 수행능력 배점한도 안에서만 반영하며, "
    "음수이면 수행능력 취득점수에서 감점합니다."
)
_SPECIAL_REPUTATION_NOTE = (
    f"{_REPUTATION_NOTE} 2억원 미만은 최근 5년 실적합계가 기초금액 이상이면 "
    "특별신인도 +2점을 합산해 입력합니다."
)

_Bands = tuple[str | None, str | None, str | None, str | None]
_Four = tuple[str, str, str, str]

_UPPER_BBB = (*LOCAL_GRADE_UPPER_A, "BBB+", "BBB0", "BBB", "BBB-")
_GROUPS = (
    ("AAA~BBB-", _UPPER_BBB),
    ("BB+~BB0", LOCAL_GRADE_BB),
    ("BB-", ("BB-",)),
    ("B+~B-", LOCAL_GRADE_B),
    ("CCC+이하", LOCAL_GRADE_CCC),
)
_NOTCH_GROUPS = (
    ("AAA~A-", LOCAL_GRADE_UPPER_A),
    ("BBB+", ("BBB+",)),
    ("BBB0", ("BBB0", "BBB")),
    ("BBB-", ("BBB-",)),
    ("BB+~BB0", LOCAL_GRADE_BB),
    ("BB-", ("BB-",)),
    ("B+~B-", LOCAL_GRADE_B),
    ("CCC+이하", LOCAL_GRADE_CCC),
)


def _grades(
    groups: tuple[tuple[str, tuple[str, ...]], ...], rows: tuple[_Four, ...]
) -> tuple[LocalCreditGrade, ...]:
    """rows 는 구간 순서의 점수이며 서류를 내지 않으면 마지막 행(최저등급)입니다."""
    named = (*groups, (LOCAL_LOWEST_GRADE_LABEL, (LOCAL_NO_GRADE_LABEL,)))
    return tuple(
        local_credit_grade(group, codes, *scores)
        for (group, codes), scores in zip(named, (*rows, rows[-1]), strict=True)
    )


def _table(
    *,
    attachment: str,
    table_name: str,
    source: str,
    performance: _Bands,
    performance_notes: _Bands,
    management: _Four,
    management_notes: _Four,
    region: _Bands,
    region_notes: _Bands,
    price: _Four,
    grades: tuple[LocalCreditGrade, ...],
    region_auto: bool,
    technical: str | _Four | None = None,
    technical_note: str | _Bands | None = None,
    technical_name: str = _TECHNICAL_NAME,
    labor: str | None = None,
    labor_note: str | None = None,
    bonus: _Four | None = None,
    penalty: str = "0",
    reputation_notes: _Bands = (None, None, None, None),
    ability_includes_region: bool = False,
) -> LocalQuantScoreTable:
    """구간 순서(2억 미만부터)의 값으로 배점표를 만듭니다. None 은 원문에 없는 항목입니다."""
    items_by_band = []
    for index in range(4):
        items: list[QuantScoreItem] = []
        perf = performance[index]
        if perf is not None:
            items.append(
                local_quant_item(
                    QUANT_ITEM_PERFORMANCE,
                    "이행실적",
                    perf,
                    kind=QUANT_LIMIT_KIND_SCORE,
                    source=source,
                    note=performance_notes[index],
                )
            )
        if technical is not None:
            items.append(
                local_quant_item(
                    QUANT_ITEM_TECHNICAL,
                    technical_name,
                    technical if isinstance(technical, str) else technical[index],
                    kind=QUANT_LIMIT_KIND_SCORE,
                    source=source,
                    note=technical_note
                    if technical_note is None or isinstance(technical_note, str)
                    else technical_note[index],
                )
            )
        items.append(
            local_quant_item(
                QUANT_ITEM_MANAGEMENT,
                "경영상태(신용평가등급)",
                management[index],
                kind=QUANT_LIMIT_KIND_CREDIT_GRADE,
                source=source,
                limit_min=None,
                note=management_notes[index],
            )
        )
        region_limit = region[index]
        if region_limit is not None:
            items.append(
                local_quant_item(
                    QUANT_ITEM_REGION,
                    "지역업체 참여도",
                    region_limit,
                    kind=QUANT_LIMIT_KIND_SCORE,
                    source=source,
                    section="지역업체 참여도",
                    note=region_notes[index],
                )
            )
        if bonus is not None:
            items.append(
                local_quant_item(
                    QUANT_ITEM_REPUTATION,
                    "신인도",
                    bonus[index],
                    kind=QUANT_LIMIT_KIND_REPUTATION,
                    source=source,
                    limit_min=penalty,
                    note=reputation_notes[index] or _REPUTATION_NOTE,
                )
            )
        if labor is not None:
            items.append(
                local_quant_item(
                    QUANT_ITEM_LABOR_PLAN,
                    "근로조건 이행계획의 적정성",
                    labor,
                    kind=QUANT_LIMIT_KIND_SCORE,
                    source=source,
                    section="근로조건 이행계획의 적정성",
                    note=labor_note,
                )
            )
        items.append(
            local_quant_item(
                QUANT_ITEM_PRICE,
                "입찰가격",
                price[index],
                kind=QUANT_LIMIT_KIND_PRICE,
                source=source,
                section="입찰가격",
                limit_min=None,
            )
        )
        items_by_band.append(tuple(items))
    return LocalQuantScoreTable(
        attachment=attachment,
        table_name=table_name,
        source=source,
        bands=local_quant_bands(tuple(items_by_band)),
        is_institution=True,
        grades=grades,
        region_auto=region_auto,
        ability_includes_region=ability_includes_region,
    )


def _ladder(steps: str) -> str:
    return f"기준금액 대비 실적 100%/75%/50%/25%/0% 이상: {steps}점."


def _five_point_region_note(sido: str) -> str:
    return (
        "지역업체 참여비율 40% 이상 5점, 30% 이상 4점, 20% 이상 3점, 10% 이상 2점, "
        f"10% 미만 1점. {sido} 업체 단독·지역업체 간 공동입찰이거나 지역제한, 공동수급 "
        "불허 공고이면 5점입니다."
    )


_GANGWON_REGION_NOTE = _five_point_region_note("강원")
_GANGWON_SMALL_NOTE = (
    f"{_RATIO_NOTE} 2억원 미만에서 창업기업, 소기업·소상공인은 배점한도를 만점으로 "
    "부여하므로 AAA 등급을 입력하십시오."
)

_GANGWON = _table(
    attachment="별표 2",
    table_name="강원특별자치도 폐기물처리용역 적격심사",
    source=_SRC_GANGWON,
    performance=(None, "10", "25", "35"),
    performance_notes=(
        None,
        _ladder("10/9/8/7/6"),
        _ladder("25/24/23/22/21"),
        _ladder("35/33/31/29/27"),
    ),
    management=("10", "15", "20", "30"),
    management_notes=(_GANGWON_SMALL_NOTE, _RATIO_NOTE, _RATIO_NOTE, _RATIO_NOTE),
    region=(None, "5", "5", "5"),
    region_notes=(None, _GANGWON_REGION_NOTE, _GANGWON_REGION_NOTE, _GANGWON_REGION_NOTE),
    bonus=("6.5", "4.5", "4.5", "4.5"),
    penalty="-2",
    reputation_notes=(_SPECIAL_REPUTATION_NOTE, None, None, None),
    price=("90", "70", "50", "30"),
    grades=_grades(
        _GROUPS,
        (
            ("10", "15", "20", "30"),
            ("10", "15", "20", "29"),
            ("9", "14", "19", "28"),
            ("8", "13", "18", "27"),
            ("6", "10", "15", "24"),
        ),
    ),
    region_auto=True,
)


def _vehicle_note(steps: str) -> str:
    return f"업체 보유대수를 공고가 명시한 최소 필요대수로 나눈 비율 100%/80%/0% 이상: {steps}점."


_GANGWON_HOUSEHOLD_REGION_NOTE = (
    "지역업체 참여비율 30% 이상 3점, 20% 이상 2점, 10% 이상 1점. 10% 미만의 점수는 원문에 "
    "없어 공고를 확인해 입력하십시오. 강원 업체 단독·지역업체 간 공동입찰이거나 지역제한, "
    "공동수급 불허 공고이면 3점입니다."
)
_GANGWON_HOUSEHOLD_LABOR_NOTE = (
    "근로조건 이행계획 확약서를 제출하면 2점, 제출하지 않으면 0점입니다."
)

# 별표 3 은 5억 미만을 한 구간으로 두므로 2억 미만·2억~5억 열에 같은 값을 둡니다.
_GANGWON_HOUSEHOLD = _table(
    attachment="별표 3",
    table_name="강원특별자치도 생활폐기물 수집·운반 대행용역 적격심사",
    source=_SRC_GANGWON_HOUSEHOLD,
    performance=("10", "10", "20", "30"),
    performance_notes=(
        _ladder("10/9.5/9/8.5/8"),
        _ladder("10/9.5/9/8.5/8"),
        _ladder("20/19/18/17/16"),
        _ladder("30/28.5/27/25.5/24"),
    ),
    technical=("5", "5", "10", "15"),
    technical_name="수행능력(수집·운반차량 확보)",
    technical_note=(
        _vehicle_note("5/4.5/4"),
        _vehicle_note("5/4.5/4"),
        _vehicle_note("10/9/8"),
        _vehicle_note("15/13.5/12"),
    ),
    management=("10", "10", "15", "20"),
    management_notes=(_GANGWON_SMALL_NOTE, _RATIO_NOTE, _RATIO_NOTE, _RATIO_NOTE),
    region=("3", "3", "3", "3"),
    region_notes=(_GANGWON_HOUSEHOLD_REGION_NOTE,) * 4,
    labor="2",
    labor_note=_GANGWON_HOUSEHOLD_LABOR_NOTE,
    bonus=("4.5", "4.5", "4.5", "4.5"),
    penalty="-2",
    price=("70", "70", "50", "30"),
    grades=_grades(
        _GROUPS,
        (
            ("10", "10", "15", "20"),
            ("10", "10", "15", "20"),
            ("9", "9", "14", "19"),
            ("8", "8", "13", "18"),
            ("6", "6", "10", "15"),
        ),
    ),
    region_auto=False,
)


def _jeonbuk_region_note(at_40: str, at_30: str, at_20: str) -> str:
    return (
        f"지역업체 참여비율 40% 이상 {at_40}점, 30% 이상 {at_30}점, 20% 이상 {at_20}점, "
        "20% 미만 0점. 지역제한이거나 지역업체 참여도를 적용하지 않아 배점한도를 수행능력에 "
        "합산한다고 공고에 적혀 있으면 배점한도를 입력하십시오."
    )


_JEONBUK_MANAGEMENT_NOTE = (
    "재무비율 또는 종합평가(재무비율+신용평가)로 평가받는 경우에는 정량점수 총점을 "
    "직접 입력하십시오."
)

_JEONBUK = _table(
    attachment="별표 3",
    table_name="전북특별자치도 폐기물처리용역 적격심사",
    source=_SRC_JEONBUK,
    performance=(None, "17", "26", "35"),
    performance_notes=(
        None,
        _ladder("17/15.3/13.6/11.9/10.2"),
        _ladder("26/23.4/20.8/18.2/15.6"),
        _ladder("35/31.5/28/24.5/21"),
    ),
    management=("10", "10", "20", "30"),
    management_notes=(_JEONBUK_MANAGEMENT_NOTE,) * 4,
    region=(None, "3", "4", "5"),
    region_notes=(
        None,
        _jeonbuk_region_note("3", "2.5", "2"),
        _jeonbuk_region_note("4", "3", "2.5"),
        _jeonbuk_region_note("5", "4", "3"),
    ),
    price=("90", "70", "50", "30"),
    grades=_grades(
        _GROUPS,
        (
            ("10", "10", "20", "30"),
            ("9.8", "9.8", "19.4", "29.5"),
            ("9.6", "9.6", "18.8", "29"),
            ("9.4", "9.4", "18.2", "28.5"),
            ("6", "6", "12", "18"),
        ),
    ),
    region_auto=False,
    ability_includes_region=True,
)


def _sejong_performance_note(steps: str) -> str:
    return (
        f"기준규모 대비 실적 100%/70%/40%/10% 이상: {steps}점. 10% 미만의 점수는 원문에 없어 "
        "공고를 확인해 입력하십시오."
    )


_SEJONG_SMALL_NOTE = (
    f"{_RATIO_NOTE} 5억원 미만에서 소기업·소상공인, 창업기업은 배점한도의 최고점을 "
    "부여하므로 AAA 등급을 입력하십시오."
)
_SEJONG_REGION_NOTE = (
    "지역업체 참여비율 30% 이상 3점, 20% 이상 2점, 20% 미만 0점. 세종 업체 단독입찰이거나 "
    "지역업체 참여도를 적용하지 않는다고 공고에 적혀 있으면 3점을 입력하십시오."
)

_SEJONG = _table(
    attachment="별표 4",
    table_name="세종특별자치시 폐기물처리용역 적격심사",
    source=_SRC_SEJONG,
    performance=("10", "10", "17", "17"),
    performance_notes=(
        _sejong_performance_note("10/9/8/7"),
        _sejong_performance_note("10/9/8/7"),
        _sejong_performance_note("17/15/13/11"),
        _sejong_performance_note("17/15/13/11"),
    ),
    technical="10",
    technical_note=(
        "기술인력 보유 9점(기준 미달 0점)과 기술 보유상황 1점의 합계입니다. 폐기물관리법이 "
        "직접 적용되지 않고 공고에 기준이 없으면 기술인력은 최고점입니다."
    ),
    management=("10", "10", "10", "10"),
    management_notes=(_SEJONG_SMALL_NOTE, _SEJONG_SMALL_NOTE, _RATIO_NOTE, _RATIO_NOTE),
    region=(None, None, "3", "3"),
    region_notes=(None, None, _SEJONG_REGION_NOTE, _SEJONG_REGION_NOTE),
    bonus=("5.25", "5.25", "5.25", "5.25"),
    penalty="-5",
    price=("70", "70", "60", "60"),
    grades=_grades(
        _NOTCH_GROUPS,
        tuple(
            (score, score, score, score)
            for score in ("10", "9.9", "9.8", "9.7", "9.6", "9.5", "9.4", "7")
        ),
    ),
    region_auto=False,
)


_SEJONG_HOUSEHOLD_BOUNDARY = Decimal("4000000000")
_SEJONG_HOUSEHOLD_LABOR_NOTE = (
    "근로조건 이행확약서를 제출하면 5점, 제출하지 않으면 0점입니다. 청소용역은 고용승계 확약서도 "
    "포함합니다."
)


def _sejong_household_band(
    *,
    band_key: str,
    label: str,
    upper: Decimal | None,
    performance: str,
    performance_steps: str,
    management: str,
    management_note: str,
    price: str,
) -> QuantScoreBand:
    source = _SRC_SEJONG_HOUSEHOLD
    items = (
        local_quant_item(
            QUANT_ITEM_PERFORMANCE,
            "이행실적",
            performance,
            kind=QUANT_LIMIT_KIND_SCORE,
            source=source,
            note=(
                f"기준규모 대비 실적 70%/40%/10% 이상: {performance_steps}점. 10% 미만의 점수는 "
                "원문에 없어 공고를 확인해 입력하십시오."
            ),
        ),
        local_quant_item(
            QUANT_ITEM_MANAGEMENT,
            "경영상태(신용평가등급)",
            management,
            kind=QUANT_LIMIT_KIND_CREDIT_GRADE,
            source=source,
            limit_min=None,
            note=management_note,
        ),
        local_quant_item(
            QUANT_ITEM_REGION,
            "지역업체 참여도",
            "3",
            kind=QUANT_LIMIT_KIND_SCORE,
            source=source,
            section="지역업체 참여도",
            note=_SEJONG_REGION_NOTE,
        ),
        local_quant_item(
            QUANT_ITEM_REPUTATION,
            "신인도",
            "5.25",
            kind=QUANT_LIMIT_KIND_REPUTATION,
            source=source,
            limit_min="-5",
            note=_REPUTATION_NOTE,
        ),
        local_quant_item(
            QUANT_ITEM_LABOR_PLAN,
            "근로조건 이행계획의 적정성",
            "5",
            kind=QUANT_LIMIT_KIND_SCORE,
            source=source,
            section="근로조건 이행계획의 적정성",
            note=_SEJONG_HOUSEHOLD_LABOR_NOTE,
        ),
        local_quant_item(
            QUANT_ITEM_PRICE,
            "입찰가격",
            price,
            kind=QUANT_LIMIT_KIND_PRICE,
            source=source,
            section="입찰가격",
            limit_min=None,
        ),
    )
    return QuantScoreBand(
        band_key=band_key,
        band_label=label,
        items=items,
        total_limit=Decimal("100"),
        upper_bound=upper,
    )


# 등급 점수는 구간 키(LOCAL_BAND_KEYS)의 순번으로 찾으므로 40억원 미만은 첫 키를, 이상은
# 마지막 키를 쓰고 점수열도 같은 순번에 둡니다(40억원 미만 12점, 이상 15점 배점).
_SEJONG_HOUSEHOLD = LocalQuantScoreTable(
    attachment="별표 4의2",
    table_name="세종특별자치시 생활폐기물처리용역 적격심사",
    source=_SRC_SEJONG_HOUSEHOLD,
    bands=(
        _sejong_household_band(
            band_key=LOCAL_BAND_KEYS[0],
            label="추정가격 40억원 미만",
            upper=_SEJONG_HOUSEHOLD_BOUNDARY,
            performance="10",
            performance_steps="10/9/8",
            management="12",
            management_note=_SEJONG_SMALL_NOTE,
            price="70",
        ),
        _sejong_household_band(
            band_key=LOCAL_BAND_KEYS[-1],
            label="추정가격 40억원 이상",
            upper=None,
            performance="17",
            performance_steps="17/15/13",
            management="15",
            management_note=_RATIO_NOTE,
            price="60",
        ),
    ),
    is_institution=True,
    grades=_grades(
        _NOTCH_GROUPS,
        tuple(
            (under, under, over, over)
            for under, over in (
                ("12", "15"),
                ("11.9", "14.9"),
                ("11.8", "14.8"),
                ("11.7", "14.7"),
                ("11.6", "14.6"),
                ("11.5", "14.5"),
                ("11.4", "14.4"),
                ("11", "12"),
            )
        ),
    ),
    region_auto=False,
)


_DAEGU_BOUNDARY_NOTE = (
    "원문은 지역제한 금액 이상·미만으로 나누며 여기서는 5억원으로 계산합니다. 공고의 지역제한 "
    "금액이 다르면 정량점수 총점을 직접 입력하십시오."
)


def _daegu_performance_note(steps: str) -> str:
    return (
        f"기준규모 대비 실적 100%/70%/40%/10% 이상: {steps}점. 10% 미만의 점수는 원문에 없어 "
        f"공고를 확인해 입력하십시오. {_DAEGU_BOUNDARY_NOTE}"
    )


_DAEGU_MANAGEMENT_NOTE = (
    "고시금액 미만 중소기업자간 경쟁입찰(경쟁제품만)에 참여하는 소기업·소상공인은 배점한도를 "
    f"부여하므로 AAA 등급을 입력하십시오. {_DAEGU_BOUNDARY_NOTE}"
)
_DAEGU_REGION_NOTE = (
    "지역업체 참여비율 30% 이상 3점, 20% 이상 1점. 20% 미만과 지역제한·공동수급 불허의 점수는 "
    f"원문에 없어 공고를 확인해 입력하십시오. {_DAEGU_BOUNDARY_NOTE}"
)
_DAEGU_TECHNICAL_NOTE = (
    "기술인력 보유 9점(기준 미달 0점)과 기술 보유상황 1점의 합계입니다. 폐기물관리법이 직접 "
    "적용되지 않고 공고에 기준이 없으면 기술인력은 최고점이며, 운반용역은 공고에 기준이 없으면 "
    f"기술 보유상황을 최고점으로 평가합니다. {_DAEGU_BOUNDARY_NOTE}"
)
_DAEGU_REPUTATION_NOTE = f"{_REPUTATION_NOTE} {_DAEGU_BOUNDARY_NOTE}"

_DAEGU = _table(
    attachment="별표 4",
    table_name="대구광역시 폐기물처리용역 적격심사",
    source=_SRC_DAEGU,
    performance=("10", "10", "17", "17"),
    performance_notes=(
        _daegu_performance_note("10/8/6/4"),
        _daegu_performance_note("10/8/6/4"),
        _daegu_performance_note("17/15/13/11"),
        _daegu_performance_note("17/15/13/11"),
    ),
    technical="10",
    technical_note=_DAEGU_TECHNICAL_NOTE,
    management=("10", "10", "10", "10"),
    management_notes=(_DAEGU_MANAGEMENT_NOTE,) * 4,
    region=(None, None, "3", "3"),
    region_notes=(None, None, _DAEGU_REGION_NOTE, _DAEGU_REGION_NOTE),
    bonus=("5.5", "5.5", "5.5", "5.5"),
    penalty="-8",
    reputation_notes=(_DAEGU_REPUTATION_NOTE,) * 4,
    price=("70", "70", "60", "60"),
    grades=_grades(
        _NOTCH_GROUPS,
        tuple(
            (score, score, score, score)
            for score in ("10", "9.8", "9.6", "9.4", "9.2", "9", "8.8", "7")
        ),
    ),
    region_auto=False,
    ability_includes_region=True,
)


_ULSAN_REGION_NOTE = _five_point_region_note("울산")

_ULSAN = _table(
    attachment="별표 2",
    table_name="울산광역시 폐기물처리용역 적격심사",
    source=_SRC_ULSAN,
    performance=(None, "15", "25", "45"),
    performance_notes=(
        None,
        _ladder("15/13/12/11/10"),
        _ladder("25/22/19/17/14"),
        _ladder("45/40/35/30/25"),
    ),
    management=("10", "10", "20", "20"),
    management_notes=(_RATIO_NOTE,) * 4,
    region=(None, "5", "5", "5"),
    region_notes=(None, _ULSAN_REGION_NOTE, _ULSAN_REGION_NOTE, _ULSAN_REGION_NOTE),
    bonus=("9.25", "7.25", "7.25", "7.25"),
    penalty="-7",
    reputation_notes=(_SPECIAL_REPUTATION_NOTE, None, None, None),
    price=("90", "70", "50", "30"),
    grades=_grades(
        _GROUPS,
        (
            ("10", "10", "20", "20"),
            ("10", "10", "20", "19"),
            ("9", "9", "19", "18"),
            ("8", "8", "18", "17"),
            ("6", "6", "15", "14"),
        ),
    ),
    region_auto=True,
)


REGION_TABLES: dict[str, LocalQuantScoreTable] = {
    "SERVC_LOCAL_DAEGU_20220930_ATTACH_04": _DAEGU,
    "SERVC_LOCAL_DAEGU_20260511_ATTACH_04": _DAEGU,
    "SERVC_LOCAL_GANGWON_20230611_ATTACH_02": _GANGWON,
    "SERVC_LOCAL_GANGWON_20230611_ATTACH_03": _GANGWON_HOUSEHOLD,
    "SERVC_LOCAL_JEONBUK_20240118_ATTACH_03": _JEONBUK,
    "SERVC_LOCAL_SEJONG_20251201_ATTACH_04": _SEJONG,
    "SERVC_LOCAL_SEJONG_20251201_ATTACH_4_2": _SEJONG_HOUSEHOLD,
    "SERVC_LOCAL_ULSAN_20220810_ATTACH_02": _ULSAN,
}
