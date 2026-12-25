"""경북(1568호)·대전(2024-2호)·경기(748호) 적격심사의 정량평가 배점표.

값의 근거는 각 표의 source 에 적은 원문 파일이거나, 원문 전문이 첨부된 공고의 추출
텍스트입니다. 등록하지 않은 규칙의 이유는 docs/analysis/quant_table_rest_20261226.md 에
적습니다.
"""

from __future__ import annotations

from src.app.services.evaluation_quant_local_east import (
    _GB_GENERAL_GRADES,
    _GB_LABOR_NOTE,
    _GB_SIMPLE_GRADES,
    _gb,
)
from src.app.services.evaluation_quant_local_mid import (
    _DAEJEON_GENERAL_GRADES,
    _DAEJEON_SIMPLE_GRADES,
    _grades,
    _ladder_note,
    _table,
)
from src.app.services.evaluation_rules import (
    LOCAL_GRADE_B,
    LOCAL_GRADE_BB,
    LOCAL_GRADE_CCC,
    LOCAL_GRADE_UPPER_A,
    LocalCreditGrade,
    LocalQuantScoreTable,
)

_SRC_DIR = "data/sources/qualification/files"
_GB_1568_BASIS = (
    "1568호 별표 원문이 저장소에 없어 직전 1559호와 직후 1571호의 같은 별표 배점·등급표로 확인"
)
_SRC_GB_1559 = f"{_SRC_DIR}/gb/2998afddfb78 (예규 1559호)"
_SRC_GB_SIMPLE = (
    f"{_SRC_GB_1559} 별표 2·5·6·7, {_SRC_DIR}/gb/66c3aa643d31 (1571호). {_GB_1568_BASIS}"
)
_SRC_GB_GENERAL = (
    f"{_SRC_GB_1559} 별표 1·5·6·7, {_SRC_DIR}/gb/9e7f26893d12 (1571호). {_GB_1568_BASIS}"
)
_SRC_DAEJEON_2024 = (
    "대전광역시 공고 제2024-2호 별표 1-1·1-4·2·3·5·7·8 (공고 R25BK01214648 첨부 전문, "
    "data/text_store/notices/R25BK01214648_000.json.gz)"
)
_SRC_GG_748 = (
    f"{_SRC_DIR}/gg/c231f0609a39 경기도 예규 제748호 별표 1-2·1-3·1-4·2·4, "
    f"{_SRC_DIR}/gg/f12fd7374e39 (별표 값 동일)"
)

_GB_1568_SIMPLE = _gb(
    "별표 2",
    "경상북도 단순노무용역 적격심사(예규 1568호)",
    _SRC_GB_SIMPLE,
    under=("11", "10", "70"),
    over=("21", "20", "50"),
    under_ladder="11/10/9/8/7",
    over_ladder="21/19/17/15/13",
    grades=_GB_SIMPLE_GRADES,
    labor_note=_GB_LABOR_NOTE,
)
_GB_1568_GENERAL = _gb(
    "별표 1",
    "경상북도 기타 일반용역 적격심사(예규 1568호)",
    _SRC_GB_GENERAL,
    under=("11", "15", "70"),
    over=("26", "20", "50"),
    under_ladder="11/9.5/8/6.5/5",
    over_ladder="26/23/20/17/14",
    grades=_GB_GENERAL_GRADES,
    labor_note=None,
)

_DAEJEON_2024_STEPS = "100% 이상/70%/40%/40% 미만"
_DAEJEON_2024_PERIOD = "최근 5년(창업기업·소기업·소상공인 7년)"
_DAEJEON_2024_REGION = (
    "참여비율 40% 이상 5점, 30% 이상 4점, 20% 이상 3점, 20% 미만 0점. 단독 또는 지역업체 간 "
    "공동 입찰은 5점입니다. 지역제한이나 지역업체 참여도 미적용 공고는 공고의 별도 평가기준을 "
    "확인하십시오."
)


def _daejeon_2024(*, simple_labor: bool) -> LocalQuantScoreTable:
    if simple_labor:
        performance = (None, "12", "22", "32")
        scores = ("12/11/10/9", "22/20/18/16", "32/29/26/23")
        management = ("8", "10", "20", "30")
        grades = _DAEJEON_SIMPLE_GRADES
        kind = "청소·시설물경비·시설물관리"
    else:
        performance = (None, "15", "25", "35")
        scores = ("15/13/11/9", "25/22/19/16", "35/31/27/23")
        management = ("10", "10", "20", "30")
        grades = _DAEJEON_GENERAL_GRADES
        kind = "기타 일반"
    suffix = (
        " 3개월 이상 계속 수행한 실적만 인정하며 아파트·주상복합 청소 실적은 인정하지 않습니다."
        if simple_labor
        else ""
    )
    low, middle, high = (
        f"{_ladder_note(_DAEJEON_2024_PERIOD, _DAEJEON_2024_STEPS, value)}{suffix}"
        for value in scores
    )
    return _table(
        attachment="별표 1-1" if simple_labor else "별표 1-4",
        table_name=f"대전광역시 {kind}용역 적격심사(공고 2024-2)",
        source=_SRC_DAEJEON_2024,
        performance=performance,
        performance_notes=(None, low, middle, high),
        management=management,
        management_note="재무비율로 평가받는 경우에는 정량점수 총점을 직접 입력하십시오.",
        region=(None, "5", "5", "5"),
        region_note=_DAEJEON_2024_REGION,
        labor=("2", "3", "3", "3") if simple_labor else (None, None, None, None),
        labor_note="근로조건 이행확약서를 제출하면 배점한도, 내지 않으면 0점입니다.",
        # 2억 미만은 일반 신인도 12점에 특별신인도 1점을 더합니다.
        bonus=("13", "12", "12", "12"),
        penalty="-3",
        reputation_notes=(
            "2억원 미만 특별신인도: 최근 5년 실적합계가 당해 용역 기초금액 이상이면 +1점을 "
            "가점 합계에 더합니다.",
            None,
            None,
            None,
        ),
        price=("90", "70", "50", "30"),
        grades=grades,
        ability_includes_region=False,
        region_auto=False,
    )


_GG_UPPER = (*LOCAL_GRADE_UPPER_A, "BBB+", "BBB0", "BBB")


def _gg_grades(*rows: tuple[str, str, str, str]) -> tuple[LocalCreditGrade, ...]:
    """경기 별표 2. rows 는 AAA~BBB0, BBB-, BB+~BB0, BB-, B+~B-, CCC+ 이하 순서입니다."""
    groups = (
        ("AAA~BBB0", _GG_UPPER),
        ("BBB-", ("BBB-",)),
        ("BB+~BB0", LOCAL_GRADE_BB),
        ("BB-", ("BB-",)),
        ("B+~B-", LOCAL_GRADE_B),
        ("CCC+이하", LOCAL_GRADE_CCC),
    )
    return _grades(
        *((group, codes, scores) for (group, codes), scores in zip(groups, rows, strict=True))
    )


_GG_SW_GRADES = _gg_grades(
    ("10", "20", "20", "30"),
    ("10", "20", "20", "29.5"),
    ("10", "19.5", "19.5", "29"),
    ("9", "19", "19", "28"),
    ("8", "18", "18", "27"),
    ("6", "15", "15", "24"),
)
_GG_WASTE_GRADES = _gg_grades(
    ("15", "20", "20", "30"),
    ("15", "20", "20", "29.5"),
    ("15", "19.5", "19.5", "29"),
    ("14", "19", "19", "28"),
    ("13", "18", "18", "27"),
    ("11", "15", "15", "24"),
)
_GG_LAND_GRADES = _gg_grades(
    ("10", "15", "20", "30"),
    ("10", "15", "20", "29.5"),
    ("10", "14.5", "19.5", "29"),
    ("9", "14", "19", "28"),
    ("8", "13", "18", "27"),
    ("6", "10", "15", "24"),
)

_GG_REGION_NOTE = (
    "참여비율 40% 이상 3점, 25% 이상 2점, 10% 이상 1점, 그 미만 0점. "
    "지역제한 공고이면 공고를 확인해 3점을 입력하십시오."
)


def _gg_table(
    *,
    attachment: str,
    table_name: str,
    performance: tuple[str | None, str, str, str],
    ladders: tuple[str | None, str, str, str],
    management: tuple[str, str, str, str],
    bonus: tuple[str, str, str, str],
    price: tuple[str, str, str, str],
    grades: tuple[LocalCreditGrade, ...],
) -> LocalQuantScoreTable:
    notes = [
        None if ladder is None else f"기준금액 대비 실적 100%/75%/50%/25%/0% 이상: {ladder}점."
        for ladder in ladders
    ]
    region = ["3" if limit is not None else None for limit in performance]
    return _table(
        attachment=attachment,
        table_name=table_name,
        source=_SRC_GG_748,
        performance=performance,
        performance_notes=(notes[0], notes[1], notes[2], notes[3]),
        management=management,
        management_note="재무비율로 평가받는 경우에는 정량점수 총점을 직접 입력하십시오.",
        region=(region[0], region[1], region[2], region[3]),
        region_note=_GG_REGION_NOTE,
        labor=(None, None, None, None),
        labor_note=None,
        bonus=bonus,
        penalty="-5",
        reputation_notes=(None, None, None, None),
        price=price,
        grades=grades,
        ability_includes_region=False,
        region_auto=True,
    )


_GG_1_2 = _gg_table(
    attachment="별표 1-2",
    table_name="경기도 소프트웨어용역 적격심사",
    performance=(None, "27", "27", "37"),
    ladders=(None, "27/24/21/18/15", "27/24/21/18/15", "37/33/29/25/21"),
    management=("10", "20", "20", "30"),
    bonus=("6.5", "4.5", "4.5", "4.5"),
    price=("90", "50", "50", "30"),
    grades=_GG_SW_GRADES,
)
_GG_1_3 = _gg_table(
    attachment="별표 1-3",
    table_name="경기도 폐기물처리용역 적격심사",
    performance=("12", "17", "27", "37"),
    ladders=("12/11/10/9/8", "17/15/13/11/9", "27/24/22/20/18", "37/33/29/25/21"),
    management=("15", "20", "20", "30"),
    bonus=("6.5", "4.5", "4.5", "4.5"),
    price=("70", "60", "50", "30"),
    grades=_GG_WASTE_GRADES,
)
_GG_1_4 = _gg_table(
    attachment="별표 1-4",
    table_name="경기도 육상운송용역 적격심사",
    performance=(None, "12", "27", "37"),
    ladders=(None, "12/11/10/9/8", "27/24/21/18/15", "37/33/29/25/21"),
    management=("10", "15", "20", "30"),
    bonus=("6.5", "4.5", "4.5", "4.5"),
    price=("90", "70", "50", "30"),
    grades=_GG_LAND_GRADES,
)

REGION_TABLES: dict[str, LocalQuantScoreTable] = {
    "SERVC_LOCAL_GB_20241212_ATTACH_01": _GB_1568_GENERAL,
    "SERVC_LOCAL_GB_20241212_ATTACH_02": _GB_1568_SIMPLE,
    "SERVC_LOCAL_DAEJEON_20240120_ATTACH_01": _daejeon_2024(simple_labor=False),
    "SERVC_LOCAL_DAEJEON_20240120_SIMPLE_LABOR": _daejeon_2024(simple_labor=True),
    "SERVC_LOCAL_GG_20250808_ATTACH_1_2": _GG_1_2,
    "SERVC_LOCAL_GG_20250808_ATTACH_1_3": _GG_1_3,
    "SERVC_LOCAL_GG_20250808_ATTACH_1_4": _GG_1_4,
}
