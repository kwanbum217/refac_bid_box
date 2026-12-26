"""전남·광주·전남광주·충남 폐기물처리용역 적격심사 정량평가 배점표.

값의 근거는 각 표의 source 에 적은 원문 파일(data/sources/qualification/files)입니다.
구간 경계는 원문의 추정가격 경계(1억·2억·3.3억·3.5억·5억·10억·30억)를 그대로 씁니다.
구간 key 는 등급점수 열을 고르는 식별자이며 실제 경계는 band_label 과 upper_bound 입니다.

원문이 정하지 않아 계산하지 않는 것:
- 재무비율로 평가받는 경우와 결격 감점은 입력 항목이 없어 정량점수 총점을 직접 입력합니다.
- 광주광역시 원문은 신용평가등급 미제출의 처리를 적지 않아 '없음' 등급을 두지 않습니다.
- 감점 항목의 중복 적용은 원문 감점 하한(전남 -10, 전남광주 -9.5, 광주 -3, 충남 -8) 안에서
  입력한 합계를 그대로 씁니다.

대전광역시 공고 제2024-2호(SERVC_LOCAL_DAEJEON_20240120_ATTACH_1_3)는 원문이 저장소에 없어
등록하지 않습니다(저장소의 대전 원문은 이를 폐지한 2025-9528호 판입니다).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from src.app.services.evaluation_quant_local_equipment import (
    _CHUNGNAM_GRADES,
    _CHUNGNAM_TECHNICAL_NOTE,
)
from src.app.services.evaluation_rules import (
    LOCAL_GRADE_B,
    LOCAL_GRADE_BB,
    LOCAL_GRADE_CCC,
    LOCAL_GRADE_UPPER_A,
    LOCAL_LOWEST_GRADE_LABEL,
    LOCAL_NO_GRADE_LABEL,
    QUANT_ITEM_EQUIPMENT,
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
    local_quant_item,
)

_DIR = "data/sources/qualification/files"
_SRC_JEONNAM = (
    f"{_DIR}/jn/8acfd73dabd2 별표 4, 060ac19fdd37 별표 7, 919eaaaebf4f 별표 1 "
    "(전라남도 예규 제1075호)"
)
_SRC_GWANGJU = f"{_DIR}/gj/5ec07a296ee0 별표 1-3·2·3·4·5·8 (광주광역시 예규 제377호)"
_SRC_JNGJ_03 = (
    f"{_DIR}/jn_gj/65f8dd833167 별표 3, 263808e5b63c 별표 7, 691aaba3f21b 별표 1 (예규 제3호)"
)
_SRC_JNGJ_04 = (
    f"{_DIR}/jn_gj/56922c24635c 별표 4, 263808e5b63c 별표 7, 691aaba3f21b 별표 1 (예규 제3호)"
)
_SRC_CHUNGNAM = f"{_DIR}/chungnam/d0bbd1b2e704 별표 3·3-1·3-2·6·7 (공고 2026-1235호)"

_CREDIT_NOTE = "재무비율로 평가받는 경우에는 정량점수 총점을 직접 입력하십시오."
_REPUTATION_NOTE = (
    "가점·감점 합계를 직접 입력합니다. 가점은 수행능력 배점한도 안에서만 반영하며, "
    "음수이면 수행능력 취득점수에서 감점합니다."
)
_SPECIAL_NOTE = (
    " 특별신인도 1점: 최근 5년(창업기업·소기업·소상공인 7년) 실적합계가 당해 용역 "
    "기초금액 이상인 경우입니다. 인정범위와 금액은 공고를 확인하십시오."
)


@dataclass(frozen=True)
class _Band:
    """구간 하나. None 인 항목은 원문 배점표에 없습니다."""

    key: str
    label: str
    upper: str | None
    management: str
    bonus: str
    price: str
    performance: tuple[str, str] | None = None
    equipment: tuple[str, str] | None = None
    technical: tuple[str, str] | None = None
    region: tuple[str, str] | None = None
    reputation_extra: str = ""
    performance_floor: str = "0"
    labor: tuple[str, str] | None = None


def _build(
    *,
    attachment: str,
    table_name: str,
    source: str,
    penalty: str,
    bands: tuple[_Band, ...],
    grades: tuple[LocalCreditGrade, ...],
    region_auto: bool,
    ability_includes_region: bool,
    technical_name: str = "기술능력(기술인력·기술보유)",
) -> LocalQuantScoreTable:
    return LocalQuantScoreTable(
        attachment=attachment,
        table_name=table_name,
        source=source,
        bands=tuple(_score_band(band, source, penalty, technical_name) for band in bands),
        is_institution=True,
        grades=grades,
        region_auto=region_auto,
        ability_includes_region=ability_includes_region,
    )


def _score_band(band: _Band, source: str, penalty: str, technical_name: str) -> QuantScoreBand:
    items: list[QuantScoreItem] = []
    if band.performance is not None:
        limit, note = band.performance
        items.append(
            local_quant_item(
                QUANT_ITEM_PERFORMANCE,
                "이행실적",
                limit,
                kind=QUANT_LIMIT_KIND_SCORE,
                source=source,
                limit_min=band.performance_floor,
                note=note,
            )
        )
    for key, name, pair in (
        (QUANT_ITEM_EQUIPMENT, "수집·운반차량 확보", band.equipment),
        (QUANT_ITEM_TECHNICAL, technical_name, band.technical),
    ):
        if pair is not None:
            limit, note = pair
            items.append(
                local_quant_item(
                    key, name, limit, kind=QUANT_LIMIT_KIND_SCORE, source=source, note=note
                )
            )
    items.append(
        local_quant_item(
            QUANT_ITEM_MANAGEMENT,
            "경영상태(신용평가등급)",
            band.management,
            kind=QUANT_LIMIT_KIND_CREDIT_GRADE,
            source=source,
            limit_min=None,
            note=_CREDIT_NOTE,
        )
    )
    if band.region is not None:
        limit, note = band.region
        items.append(
            local_quant_item(
                QUANT_ITEM_REGION,
                "지역업체 참여도",
                limit,
                kind=QUANT_LIMIT_KIND_SCORE,
                source=source,
                section="지역업체 참여도",
                note=note,
            )
        )
    items.append(
        local_quant_item(
            QUANT_ITEM_REPUTATION,
            "신인도",
            band.bonus,
            kind=QUANT_LIMIT_KIND_REPUTATION,
            source=source,
            limit_min=penalty,
            note=_REPUTATION_NOTE + band.reputation_extra,
        )
    )
    if band.labor is not None:
        limit, note = band.labor
        items.append(
            local_quant_item(
                QUANT_ITEM_LABOR_PLAN,
                "근로조건 이행계획의 적정성",
                limit,
                kind=QUANT_LIMIT_KIND_SCORE,
                source=source,
                section="근로조건 이행계획의 적정성",
                note=note,
            )
        )
    items.append(
        local_quant_item(
            QUANT_ITEM_PRICE,
            "입찰가격",
            band.price,
            kind=QUANT_LIMIT_KIND_PRICE,
            source=source,
            section="입찰가격",
            limit_min=None,
        )
    )
    return QuantScoreBand(
        band_key=band.key,
        band_label=band.label,
        items=tuple(items),
        total_limit=Decimal("100"),
        upper_bound=Decimal(band.upper) if band.upper else None,
    )


def _grades(rows: tuple[tuple[str, str, str, str], ...], *, missing: bool):
    """rows 는 AAA~BBB-, BB+~BB0, BB-, B+~B-, CCC+이하 순서이며 열은 구간 key 순서입니다.

    missing 이 True 면 원문이 미제출·미확인을 최저등급으로 정한 표입니다.
    """
    groups: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("AAA~BBB-", (*LOCAL_GRADE_UPPER_A, "BBB+", "BBB0", "BBB", "BBB-")),
        ("BB+~BB0", LOCAL_GRADE_BB),
        ("BB-", ("BB-",)),
        ("B+~B-", LOCAL_GRADE_B),
        ("CCC+이하", LOCAL_GRADE_CCC),
    )
    if missing:
        groups = (*groups, (LOCAL_LOWEST_GRADE_LABEL, (LOCAL_NO_GRADE_LABEL,)))
        rows = (*rows, rows[-1])
    return tuple(
        local_credit_grade(group, codes, *scores)
        for (group, codes), scores in zip(groups, rows, strict=True)
    )


def _ratio(prefix: str, scores: str) -> str:
    return f"{prefix} 100%/70%/40%/10% 이상: {scores}점."


# 전라남도(예규 제1075호) 별표 4. 1억 미만 / 1억~5억 / 5억 이상.
_JEONNAM_TECHNICAL = (
    "4",
    "기술인력 보유 3점(폐기물관리법 시행규칙 제28조 기술능력 기준 충족 3점, 미달 0점)과 "
    "기술 보유 1점(일일운반처리 기준 이상 운반장비 소유 1점, 미만 0점, 운반하지 않으면 "
    "만점)의 합계를 입력합니다.",
)
_JEONNAM_TABLE = _build(
    attachment="별표 4",
    table_name="전라남도 폐기물처리용역 적격심사",
    source=_SRC_JEONNAM,
    penalty="-10",
    bands=(
        _Band("under_200m", "추정가격 1억원 미만", "100000000", "10", "7.5", "90"),
        _Band(
            "200m_500m",
            "추정가격 1억원 이상 5억원 미만",
            "500000000",
            "16",
            "7.5",
            "80",
            technical=_JEONNAM_TECHNICAL,
        ),
        _Band(
            "500m_1b",
            "추정가격 5억원 이상",
            None,
            "28",
            "7.5",
            "30",
            performance=("34", _ratio("최근 5년 동등 이상 용역 실적", "34/29.5/25/20.4")),
            technical=_JEONNAM_TECHNICAL,
            region=(
                "4",
                "참여비율 40% 이상 4점, 30% 이상 3점, 20% 이상 2점, 20% 미만 0점. "
                "지역제한이거나 지역업체 단독 입찰이면 4점입니다.",
            ),
        ),
    ),
    grades=_grades(
        (
            ("10", "16", "28", "28"),
            ("10", "16", "27", "27"),
            ("9", "15", "26", "26"),
            ("8", "14", "25", "25"),
            ("5", "12", "22", "22"),
        ),
        missing=True,
    ),
    region_auto=False,
    ability_includes_region=True,
)

# 광주광역시 별표 1-3. 지역제한 금액은 규칙(5억·3.3억·3.5억)마다 다릅니다.
_GWANGJU_GRADES = _grades(
    (
        ("10", "10", "28", "28"),
        ("10", "10", "27", "27"),
        ("9", "9", "26", "26"),
        ("8", "8", "25", "25"),
        ("5", "5", "22", "22"),
    ),
    missing=False,
)
_GWANGJU_TECHNICAL = (
    "4",
    "기술인력 보유 3점(폐기물관리법 시행규칙 제28조 기술능력 기준 충족 3점, 미달 1점)과 "
    "기술 보유 1점(신기술·품질인증)의 합계를 입력합니다.",
)


def _gwangju(limit: str, limit_label: str) -> LocalQuantScoreTable:
    return _build(
        attachment="별표 1-3",
        table_name="광주광역시 폐기물처리용역 적격심사",
        source=_SRC_GWANGJU,
        penalty="-3",
        bands=(
            _Band(
                "under_200m",
                "추정가격 1억원 미만",
                "100000000",
                "10",
                "7",
                "90",
                reputation_extra=_SPECIAL_NOTE,
            ),
            _Band(
                "200m_500m",
                f"추정가격 1억원 이상 {limit_label} 미만",
                limit,
                "10",
                "6",
                "80",
                performance=("6", _ratio("최근 5년 실적", "6/5.2/4.4/3.6")),
                technical=_GWANGJU_TECHNICAL,
            ),
            _Band(
                "500m_1b",
                f"추정가격 {limit_label} 이상",
                None,
                "28",
                "6",
                "30",
                performance=("34", _ratio("최근 5년 실적", "34/29.5/25/20.4")),
                technical=_GWANGJU_TECHNICAL,
                region=(
                    "4",
                    "참여비율 40% 이상 4점, 30% 이상 3점, 20% 이상 2점, 20% 미만 0점. "
                    "지역업체 단독 입찰이거나 지역업체 간 공동 입찰이면 4점입니다.",
                ),
            ),
        ),
        grades=_GWANGJU_GRADES,
        region_auto=False,
        ability_includes_region=False,
    )


# 전남광주통합특별시 별표 3. 2억 미만 / 2억~5억 / 5억 이상.
_JNGJ_TECHNICAL = (
    "4",
    "기술인력 보유 3점(폐기물관리법 시행규칙 제28조 기술능력 기준 충족 3점, 미달 0점)과 "
    "기술 보유 1점의 합계를 입력합니다. 폐기물 수집운반업 등 기술보유를 적용할 수 없으면 "
    "배점한도를 부여합니다.",
)
_JNGJ_REGION = (
    "4",
    "참여비율 40% 이상 4점, 30% 이상 3점, 20% 이상 2점, 20% 미만 0점. 지역제한, 지역업체 "
    "단독·지역업체 간 공동, 공동수급 불허이면 4점입니다.",
)
_JNGJ_WASTE = _build(
    attachment="별표 3",
    table_name="전남광주통합특별시 폐기물처리용역 적격심사",
    source=_SRC_JNGJ_03,
    penalty="-9.5",
    bands=(
        _Band(
            "under_200m",
            "추정가격 2억원 미만",
            "200000000",
            "6",
            "10",
            "90",
            technical=_JNGJ_TECHNICAL,
            reputation_extra=_SPECIAL_NOTE,
        ),
        _Band(
            "200m_500m",
            "추정가격 2억원 이상 5억원 미만",
            "500000000",
            "8",
            "9",
            "80",
            performance=("4", _ratio("최근 5년 실적", "4/3.4/2.8/2.2")),
            technical=_JNGJ_TECHNICAL,
            region=_JNGJ_REGION,
        ),
        _Band(
            "500m_1b",
            "추정가격 5억원 이상",
            None,
            "28",
            "9",
            "30",
            performance=("34", _ratio("최근 5년 실적", "34/29.5/25/20.4")),
            technical=_JNGJ_TECHNICAL,
            region=_JNGJ_REGION,
        ),
    ),
    grades=_grades(
        (
            ("6", "8", "28", "28"),
            ("6", "8", "27", "27"),
            ("5", "7", "26", "26"),
            ("4", "6", "25", "25"),
            ("2", "4", "22", "22"),
        ),
        missing=True,
    ),
    region_auto=True,
    ability_includes_region=True,
)


# 전남광주통합특별시 별표 4(생활폐기물). 5억 미만은 이행실적을 평가하지 않고 배점한도를 줍니다.
def _household_note(scores: str) -> str:
    return (
        "최근 5년(창업기업·소기업·소상공인 7년) 생활폐기물 및 유사용역 실적 "
        f"100%/75%/50%/25% 이상/25% 미만: {scores}점. 유사용역 실적은 70%만 인정합니다."
    )


def _capacity(scores: str, what: str) -> str:
    return f"{what} / 최소 필요량 100% 이상/50% 이상/50% 미만: {scores}점. 기준은 공고에 있습니다."


_DISQUALIFICATION = " 결격사유(부실수행·재무위험) 감점은 입력하지 않으며 공고를 확인하십시오."
_LABOR = (
    "2",
    "임금 지급 확약서와 관련법규 준수 확약서를 제출하면 2점, 미제출이면 0점입니다. "
    "하나만 낸 경우의 점수는 원문에 없습니다.",
)


def _household_band(
    key: str,
    label: str,
    upper: str | None,
    *,
    management: str,
    performance: tuple[str, str],
    capacity: str,
    ladder: str,
    price: str,
    floor: str = "0",
) -> _Band:
    return _Band(
        key,
        label,
        upper,
        management,
        "9",
        price,
        performance=performance,
        performance_floor=floor,
        equipment=(capacity, _capacity(ladder, "보유 청소차 대수")),
        technical=(capacity, _capacity(ladder, "보유 인력")),
        reputation_extra=_DISQUALIFICATION,
        labor=_LABOR,
    )


_JNGJ_HOUSEHOLD = _build(
    attachment="별표 4",
    table_name="전남광주통합특별시 생활폐기물 수집·운반 대행용역 적격심사",
    source=_SRC_JNGJ_04,
    penalty="-9.5",
    technical_name="적정인력 보유현황",
    bands=(
        _household_band(
            "under_200m",
            "추정가격 5억원 미만",
            "500000000",
            management="10",
            performance=(
                "10",
                "5억원 미만은 이행실적을 평가하지 않고 배점한도를 부여하므로 10 을 입력합니다.",
            ),
            floor="10",
            capacity="4",
            ladder="4/3.5/3",
            price="70",
        ),
        _household_band(
            "200m_500m",
            "추정가격 5억원 이상 10억원 미만",
            "1000000000",
            management="10",
            performance=("10", _household_note("10/9/8/7/6")),
            capacity="4",
            ladder="4/3.5/3",
            price="70",
        ),
        _household_band(
            "500m_1b",
            "추정가격 10억원 이상 30억원 미만",
            "3000000000",
            management="10",
            performance=("20", _household_note("20/19/18/17/16")),
            capacity="9",
            ladder="9/8/7",
            price="50",
        ),
        _household_band(
            "over_1b",
            "추정가격 30억원 이상",
            None,
            management="20",
            performance=("28", _household_note("28/26/24/22/20")),
            capacity="10",
            ladder="10/8/6",
            price="30",
        ),
    ),
    grades=_grades(
        (
            ("10", "10", "10", "20"),
            ("10", "10", "10", "20"),
            ("9", "9", "9", "19"),
            ("8", "8", "8", "18"),
            ("7", "7", "7", "17"),
        ),
        missing=True,
    ),
    region_auto=False,
    ability_includes_region=False,
)

# 충청남도 별표 3(2026-07-13). 5억 미만 / 5억 이상.
_CHUNGNAM_REGION = (
    "3",
    "참여비율 30% 이상 3점, 20% 이상 1점. 지역제한이거나 공동수급 불허이면 3점입니다. "
    "20% 미만의 점수는 원문에 없습니다.",
)
_CHUNGNAM_CAPACITY = ("10", _CHUNGNAM_TECHNICAL_NOTE)
# 2026 판은 실적 인정 기간이 5년이라 구판(3년) 안내문을 재사용하지 않는다.
_CHUNGNAM_2026_UNDER = (
    "최근 5년(창업기업·소기업·소상공인 7년) 동등 이상 용역 100%/70%/40%/10% 이상 "
    "10/9/8/7점, 유사용역 3/2/1/0.5점을 합산해 10점 한도."
)
_CHUNGNAM_2026_OVER = (
    "최근 5년(창업기업·소기업·소상공인 7년) 동등 이상 용역 100%/70%/40%/10% 이상 "
    "17/15/13/11점, 유사용역 6/4/2/1점을 합산해 17점 한도."
)
_CHUNGNAM_EXTRA = (
    " 국가기관·지방자치단체와 고시금액 미만 경쟁의 소기업·소상공인·창업기업은 경영상태에 "
    "배점한도를 적용하므로 해당하면 총점을 직접 입력하십시오." + _DISQUALIFICATION
)
_CHUNGNAM_TABLE = _build(
    attachment="별표 3",
    table_name="충청남도 폐기물처리용역 적격심사",
    source=_SRC_CHUNGNAM,
    penalty="-8",
    bands=(
        _Band(
            "under_200m",
            "추정가격 5억원 미만",
            "500000000",
            "10",
            "4.75",
            "70",
            performance=("10", _CHUNGNAM_2026_UNDER),
            technical=_CHUNGNAM_CAPACITY,
            reputation_extra=_CHUNGNAM_EXTRA,
        ),
        _Band(
            "500m_1b",
            "추정가격 5억원 이상",
            None,
            "10",
            "4.75",
            "60",
            performance=("17", _CHUNGNAM_2026_OVER),
            technical=_CHUNGNAM_CAPACITY,
            region=_CHUNGNAM_REGION,
            reputation_extra=_CHUNGNAM_EXTRA,
        ),
    ),
    grades=_CHUNGNAM_GRADES,
    region_auto=True,
    ability_includes_region=False,
)

REGION_TABLES: dict[str, LocalQuantScoreTable] = {
    "SERVC_LOCAL_JEONNAM_20230302_ATTACH_4_1_4": _JEONNAM_TABLE,
    "SERVC_LOCAL_GWANGJU_20221115_ATTACH_1_3": _gwangju("500000000", "5억원"),
    "SERVC_LOCAL_GWANGJU_20221115_ATTACH_1_3_METRO_330": _gwangju("330000000", "3억3천만원"),
    "SERVC_LOCAL_GWANGJU_20221115_ATTACH_1_3_METRO_350": _gwangju("350000000", "3억5천만원"),
    "SERVC_LOCAL_JNGJ_20260716_ATTACH_03": _JNGJ_WASTE,
    "SERVC_LOCAL_JNGJ_20260716_ATTACH_04": _JNGJ_HOUSEHOLD,
    "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_03": _CHUNGNAM_TABLE,
}
