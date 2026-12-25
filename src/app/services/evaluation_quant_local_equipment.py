"""수집·운반차량 확보 또는 기술능력 항목이 있는 시·도 적격심사 정량평가 배점표.

값의 근거는 각 표의 source 에 적은 원문 파일(data/sources/qualification/files)입니다.
구간 순서는 2억 미만, 2억~5억, 5억~10억, 10억 이상이며, 원문 구간이 더 넓으면 같은 열을
이어지는 구간에 반복합니다. 인천 폐기물(별표 2)은 신용평가등급표가 없어 등록하지 않습니다.
"""

from __future__ import annotations

from src.app.services.evaluation_quant_local_mid import _DAEJEON_GENERAL_GRADES
from src.app.services.evaluation_rules import (
    LOCAL_GRADE_B,
    LOCAL_GRADE_BB,
    LOCAL_GRADE_CCC,
    LOCAL_GRADE_UPPER_A,
    LOCAL_LOWEST_GRADE_LABEL,
    LOCAL_NO_GRADE_LABEL,
    QUANT_ITEM_EQUIPMENT,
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
    QuantScoreItem,
    local_credit_grade,
    local_quant_bands,
    local_quant_item,
)

_SRC_DIR = "data/sources/qualification/files"
_SRC_GN = f"{_SRC_DIR}/gn_household/bd9be9f67975 별표 1 (경상남도 공고 제2023-2207호)"
_SRC_ULSAN = f"{_SRC_DIR}/ulsan/0e673b450ec3_ulsan_general_20220810.tbl.txt 별표 1-1·3·5"
_SRC_CHUNGNAM = f"{_SRC_DIR}/chungnam/82677fa16f68 별표 3·3-1·3-2·6 (공고 2019-2047)"
_SRC_DAEJEON = f"{_SRC_DIR}/daejeon/6cfe2e0ddf33 별표 1-3·2·3·4·5 (공고 2025-9528)"

_EQUIPMENT_NAME = "수집·운반차량 확보"
_TECHNICAL_NAME = "기술능력(기술인력·기술보유)"
_CREDIT_NOTE = "재무비율로 평가받는 경우에는 정량점수 총점을 직접 입력하십시오."
_REPUTATION_NOTE = (
    "가점·감점 합계를 직접 입력합니다. 가점은 수행능력 배점한도 안에서만 반영하며, "
    "음수이면 수행능력 취득점수에서 감점합니다."
)

_Bands = tuple[str | None, str | None, str | None, str | None]
_Grades = tuple[tuple[str, str, str, str], ...]


def _four(values: list[str]) -> _Bands:
    first, second, third, fourth = values
    return first, second, third, fourth


def _table(
    *,
    attachment: str,
    table_name: str,
    source: str,
    performance: _Bands,
    performance_notes: _Bands,
    capacity_key: str,
    capacity_name: str,
    capacity: _Bands,
    capacity_notes: _Bands,
    management: tuple[str, str, str, str],
    management_note: str,
    region: _Bands,
    region_note: str | None,
    bonus: tuple[str, str, str, str],
    penalty: str,
    reputation_notes: _Bands,
    price: tuple[str, str, str, str],
    grades: tuple[LocalCreditGrade, ...],
    region_auto: bool,
) -> LocalQuantScoreTable:
    """구간 순서(2억 미만부터)의 값으로 배점표를 만듭니다. None 은 원문에 없는 항목입니다."""
    items_by_band = []
    for index in range(4):
        items: list[QuantScoreItem] = []
        for key, name, limit, note in (
            (QUANT_ITEM_PERFORMANCE, "이행실적", performance[index], performance_notes[index]),
            (capacity_key, capacity_name, capacity[index], capacity_notes[index]),
        ):
            if limit is not None:
                items.append(
                    local_quant_item(
                        key, name, limit, kind=QUANT_LIMIT_KIND_SCORE, source=source, note=note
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
                note=management_note,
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
                    note=region_note,
                )
            )
        extra = reputation_notes[index]
        items.append(
            local_quant_item(
                QUANT_ITEM_REPUTATION,
                "신인도",
                bonus[index],
                kind=QUANT_LIMIT_KIND_REPUTATION,
                source=source,
                limit_min=penalty,
                note=f"{_REPUTATION_NOTE} {extra}" if extra else _REPUTATION_NOTE,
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
        ability_includes_region=False,
    )


def _grades(
    groups: tuple[tuple[str, tuple[str, ...]], ...], rows: _Grades
) -> tuple[LocalCreditGrade, ...]:
    """rows 는 구간 순서의 점수이며 서류를 내지 않으면 마지막 행(최저등급)입니다."""
    named = (*groups, (LOCAL_LOWEST_GRADE_LABEL, (LOCAL_NO_GRADE_LABEL,)))
    return tuple(
        local_credit_grade(group, codes, *scores)
        for (group, codes), scores in zip(named, (*rows, rows[-1]), strict=True)
    )


_BBB_PLUS = ("BBB+",)
_BBB_ZERO = ("BBB0", "BBB")
_BBB_MINUS = ("BBB-",)
_UPPER_BBB = (*LOCAL_GRADE_UPPER_A, *_BBB_PLUS, *_BBB_ZERO, *_BBB_MINUS)

_NOTCH_GROUPS = (
    ("AAA~A-", LOCAL_GRADE_UPPER_A),
    ("BBB+", _BBB_PLUS),
    ("BBB0", _BBB_ZERO),
    ("BBB-", _BBB_MINUS),
    ("BB+~BB0", LOCAL_GRADE_BB),
    ("BB-", ("BB-",)),
    ("B+~B-", LOCAL_GRADE_B),
    ("CCC+이하", LOCAL_GRADE_CCC),
)

_GN_GRADES = _grades(
    _NOTCH_GROUPS,
    (
        ("10", "10", "15", "20"),
        ("9.8", "9.8", "14.8", "19.8"),
        ("9.6", "9.6", "14.6", "19.6"),
        ("9.4", "9.4", "14.4", "19.4"),
        ("9.2", "9.2", "14.2", "19.2"),
        ("9", "9", "14", "19"),
        ("8.8", "8.8", "13.8", "18.8"),
        ("7", "7", "11", "15"),
    ),
)

_CHUNGNAM_GRADES = _grades(
    _NOTCH_GROUPS,
    tuple(
        (score, score, score, score)
        for score in ("10", "9.9", "9.8", "9.7", "9.6", "9.5", "9.4", "7")
    ),
)

_ULSAN_GRADES = _grades(
    (
        ("AAA~BBB-", _UPPER_BBB),
        ("BB+~BB0", LOCAL_GRADE_BB),
        ("BB-", ("BB-",)),
        ("B+~B-", LOCAL_GRADE_B),
        ("CCC+이하", LOCAL_GRADE_CCC),
    ),
    (
        ("10", "10", "15", "20"),
        ("10", "10", "15", "19"),
        ("9.5", "9.5", "14", "18"),
        ("9", "9", "13", "17"),
        ("8", "8", "12", "16"),
    ),
)


def _equipment_note(scores: str) -> str:
    return (
        "업체보유대수 / 최소한의 필요대수 비율 100% 이상/80% 이상/80% 미만: "
        f"{scores}점. 4.5톤 이상 청소차 기준입니다."
    )


_GN_HOUSEHOLD = _table(
    attachment="별표 1",
    table_name="경상남도 생활폐기물 수집·운반대행용역 적격심사",
    source=_SRC_GN,
    performance=("8", "12", "15", "20"),
    performance_notes=_four(
        [
            f"최근 5년 해당용역 실적 100%/75%/50%/25% 이상/25% 미만: {scores}점."
            for scores in (
                "8/7.5/7/6.5/6",
                "12/11.2/10.4/9.6/8.8",
                "15/14/13/12/11",
                "20/18.7/17.4/16.1/14.8",
            )
        ]
    ),
    capacity_key=QUANT_ITEM_EQUIPMENT,
    capacity_name=_EQUIPMENT_NAME,
    capacity=("12", "18", "20", "30"),
    capacity_notes=_four(
        [_equipment_note(scores) for scores in ("12/10.8/9.6", "18/16/14", "20/18/16", "30/28/26")]
    ),
    management=("10", "10", "15", "20"),
    management_note=_CREDIT_NOTE,
    region=(None, None, None, None),
    region_note=None,
    bonus=("3", "3", "3", "3"),
    penalty="-10",
    reputation_notes=(
        "가점은 근로조건 이행확인서 제출 2점과 복지분야 수행계획 최대 1점입니다. 감점 하한은 "
        "폐기물관리법 위반(△3·△2·△1)과 노동관련법 위반(△3·△1)을 모두 더한 값이며, 원문은 "
        "중복 적용 여부를 적지 않았으니 공고를 확인하십시오.",
    )
    * 4,
    price=("70", "60", "50", "30"),
    grades=_GN_GRADES,
    region_auto=False,
)

_ULSAN_REPUTATION = (
    "생활폐기물 용역은 근로조건 이행확약서를 제출하지 않으면 -6점입니다. 중소기업만 "
    "참여하는 입찰에는 중소기업·공동수급 가점을 적용하지 않습니다."
)
_ULSAN_SPECIAL = (
    " 추정가격 2억원 미만 특별신인도 +2점: 해당용역 실적 합계가 기초금액 이상인 경우이며, "
    "실적 기간은 공고를 확인하십시오."
)


def _ulsan_performance_note(scores: str) -> str:
    return f"최근 5년 실적 100%/75%/50%/25%/0% 이상: {scores}점."


_ULSAN_WASTE = _table(
    attachment="별표 1-1",
    table_name="울산광역시 생활폐기물 수집·운반 대행용역 적격심사",
    source=_SRC_ULSAN,
    performance=("10", "10", "20", "30"),
    performance_notes=(
        _ulsan_performance_note("10/9.5/9/8.5/8"),
        _ulsan_performance_note("10/9.5/9/8.5/8"),
        _ulsan_performance_note("20/19/18/17/16"),
        _ulsan_performance_note("30/28.5/27/25.5/24"),
    ),
    capacity_key=QUANT_ITEM_EQUIPMENT,
    capacity_name=_EQUIPMENT_NAME,
    capacity=("5", "5", "10", "15"),
    capacity_notes=(
        _equipment_note("5/4.5/4"),
        _equipment_note("5/4.5/4"),
        _equipment_note("10/9/8"),
        _equipment_note("15/13.5/12"),
    ),
    management=("10", "10", "15", "20"),
    management_note=_CREDIT_NOTE,
    region=("5", "5", "5", "5"),
    region_note=(
        "참여비율 40% 이상 5점, 30% 이상 4점, 20% 이상 3점, 10% 이상 2점, 그 미만 1점. "
        "지역제한이거나 공동수급을 허용하지 않은 공고는 5점입니다."
    ),
    # 2억 미만은 특별신인도 2점을 가점 한도에 더합니다.
    bonus=("9.25", "7.25", "7.25", "7.25"),
    penalty="-13",
    reputation_notes=(
        _ULSAN_REPUTATION + _ULSAN_SPECIAL,
        _ULSAN_REPUTATION,
        _ULSAN_REPUTATION,
        _ULSAN_REPUTATION,
    ),
    price=("70", "70", "50", "30"),
    grades=_ULSAN_GRADES,
    region_auto=True,
)

_CHUNGNAM_UNDER = (
    "최근 3년(창업기업 7년) 동등 이상 용역 100%/70%/40%/10% 이상 10/9/8/7점, 유사용역 "
    "3/2/1/0.5점을 합산해 10점 한도."
)
_CHUNGNAM_OVER = (
    "최근 3년(창업기업 7년) 동등 이상 용역 100%/70%/40%/10% 이상 17/15/13/11점, 유사용역 "
    "6/4/2/1점을 합산해 17점 한도."
)
_TECHNICAL_WASTE_EXEMPT = (
    "폐기물 수집·운반업 등 기술보유상황을 적용할 수 없으면 배점한도를 부여합니다."
)

_CHUNGNAM_TECHNICAL_NOTE = (
    "기술인력 보유 9점(폐기물관리법 기술능력 기준 충족 9점, 미달 0점)과 기술 보유 1점의 "
    f"합계를 입력합니다. {_TECHNICAL_WASTE_EXEMPT}"
)

_CHUNGNAM_WASTE = _table(
    attachment="별표 3",
    table_name="충청남도 폐기물처리용역 적격심사",
    source=_SRC_CHUNGNAM,
    performance=("10", "10", "17", "17"),
    performance_notes=(_CHUNGNAM_UNDER, _CHUNGNAM_UNDER, _CHUNGNAM_OVER, _CHUNGNAM_OVER),
    capacity_key=QUANT_ITEM_TECHNICAL,
    capacity_name=_TECHNICAL_NAME,
    capacity=("10", "10", "10", "10"),
    capacity_notes=(_CHUNGNAM_TECHNICAL_NOTE,) * 4,
    management=("10", "10", "10", "10"),
    management_note=(
        "재무비율 평가는 없습니다. 고시금액 미만 중소기업자간 경쟁의 소기업·소상공인·창업기업과 "
        "국가기관·지방자치단체는 배점한도를 적용하므로 해당하면 총점을 직접 입력하십시오."
    ),
    region=(None, None, "3", "3"),
    region_note=(
        "참여비율 30% 이상 3점, 20% 이상 1점. 지역제한이거나 공동수급 불허이면 3점입니다."
    ),
    bonus=("4.75", "4.75", "4.75", "4.75"),
    penalty="-8",
    reputation_notes=(None, None, None, None),
    price=("70", "70", "60", "60"),
    grades=_CHUNGNAM_GRADES,
    region_auto=True,
)

_DAEJEON_TECHNICAL_NOTE = (
    "기술인력 보유 3점(폐기물관리법 기술능력 기준 충족 3점, 미달 1점)과 기술 보유 1점의 "
    f"합계를 입력합니다. {_TECHNICAL_WASTE_EXEMPT}"
)


def _daejeon_performance_note(scores: str) -> str:
    return (
        f"최근 5년(창업기업·소기업·소상공인 7년) 실적 100% 이상/70%/40%/10%/10% 미만: {scores}점."
    )


_DAEJEON_WASTE = _table(
    attachment="별표 1-3",
    table_name="대전광역시 폐기물처리용역 적격심사",
    source=_SRC_DAEJEON,
    performance=(None, "11", "21", "31"),
    performance_notes=(
        None,
        _daejeon_performance_note("11/10/9/8/0"),
        _daejeon_performance_note("21/19/17/15/0"),
        _daejeon_performance_note("31/28/25/22/0"),
    ),
    capacity_key=QUANT_ITEM_TECHNICAL,
    capacity_name=_TECHNICAL_NAME,
    capacity=(None, "4", "4", "4"),
    capacity_notes=(
        None,
        _DAEJEON_TECHNICAL_NOTE,
        _DAEJEON_TECHNICAL_NOTE,
        _DAEJEON_TECHNICAL_NOTE,
    ),
    management=("10", "10", "20", "30"),
    management_note=_CREDIT_NOTE,
    region=(None, "5", "5", "5"),
    region_note=(
        "참여비율 40% 이상 5점, 30% 이상 4점, 20% 이상 3점, 20% 미만 0점. 단독 또는 지역업체 간 "
        "공동 입찰은 5점입니다."
    ),
    bonus=("11", "10", "10", "10"),
    penalty="-3",
    reputation_notes=(
        "2억원 미만 특별신인도: 최근 5년 실적합계가 당해 용역 기초금액 이상이면 +1점을 가점 "
        "합계에 더합니다.",
        None,
        None,
        None,
    ),
    price=("90", "70", "50", "30"),
    grades=_DAEJEON_GENERAL_GRADES,
    region_auto=False,
)

REGION_TABLES: dict[str, LocalQuantScoreTable] = {
    "SERVC_LOCAL_GN_20240101_HOUSEHOLD": _GN_HOUSEHOLD,
    "SERVC_LOCAL_GN_20240101_HOUSEHOLD_SIMPLE": _GN_HOUSEHOLD,
    "SERVC_LOCAL_ULSAN_20220810_ATTACH_1_1": _ULSAN_WASTE,
    "SERVC_LOCAL_CHUNGNAM_20200201_ATTACH_03": _CHUNGNAM_WASTE,
    "SERVC_LOCAL_DAEJEON_20260101_ATTACH_1_3": _DAEJEON_WASTE,
}
