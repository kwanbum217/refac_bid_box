"""강원·충남·대전 시·도 일반용역 적격심사의 정량평가 배점표.

값의 근거는 각 표의 source 에 적은 원문 파일(data/sources/qualification/files)입니다.
지원하는 경영상태 평가는 신용평가등급뿐입니다. 구간 순서는 2억 미만, 2억~5억, 5억~10억,
10억 이상이며 충남은 원문의 5억 경계 두 열을 앞뒤 두 구간에 반복합니다.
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

_BANDS: tuple[tuple[str, str, Decimal | None], ...] = (
    ("under_200m", "추정가격 2억원 미만", Decimal("200000000")),
    ("200m_500m", "추정가격 2억원 이상 5억원 미만", Decimal("500000000")),
    ("500m_1b", "추정가격 5억원 이상 10억원 미만", Decimal("1000000000")),
    ("over_1b", "추정가격 10억원 이상", None),
)

_SRC_DIR = "data/sources/qualification/files"
_SRC_GANGWON = (
    f"{_SRC_DIR}/gwd/cc7a84631971 별표1, 3add1ab2e30f 별표4, 773f9d827a9d 별표5, "
    "a1075e67a6bd 별표6 (예규 832호)"
)
_SRC_CHUNGNAM_2019 = f"{_SRC_DIR}/chungnam/82677fa16f68 별표1·1-1·1-2·6·8 (공고 2019-2047)"
_SRC_CHUNGNAM_2021 = f"{_SRC_DIR}/chungnam/0ff04a71bb3c 별표1·1-1·1-2·6·7 (공고 2021-1670)"
_SRC_CHUNGNAM_2026 = f"{_SRC_DIR}/chungnam/d123ad901f6f 별표1·1-1·1-2·6·7 (공고 2026-1235)"
_SRC_DAEJEON = f"{_SRC_DIR}/daejeon/194799c3a43d, 6cfe2e0ddf33 별표1~8 (공고 2025-9528)"

_CREDIT_ONLY = "재무비율로 평가받는 경우에는 정량점수 총점을 직접 입력하십시오."
_REPUTATION_NOTE = (
    "가점·감점 합계를 직접 입력합니다. 가점은 수행능력 배점한도 안에서만 반영하며, "
    "음수이면 수행능력 취득점수에서 감점합니다."
)


def _grade(group: str, codes: tuple[str, ...], *scores: str) -> LocalCreditGrade:
    under_200m, to_500m, to_1b, over_1b = (Decimal(value) for value in scores)
    return LocalCreditGrade(group, codes, (under_200m, to_500m, to_1b, over_1b))


_UPPER_A = ("AAA", "AA+", "AA0", "AA-", "A+", "A0", "A-")
_UPPER_BBB = (*_UPPER_A, "BBB+", "BBB0", "BBB", "BBB-")
_BB = ("BB+", "BB0", "BB")
_B = ("B+", "B0", "B", "B-")
_CCC = ("CCC+", "CCC", "CCC-", "CC", "C", "D")


def _grades(
    *rows: tuple[str, tuple[str, ...], tuple[str, str, str, str]],
) -> tuple[LocalCreditGrade, ...]:
    """마지막 행(CCC+이하)을 서류 미제출의 최저등급으로 한 번 더 둡니다."""
    lowest = rows[-1][2]
    return (
        *(_grade(group, codes, *scores) for group, codes, scores in rows),
        _grade(LOWEST_GRADE_LABEL, (NO_GRADE_LABEL,), *lowest),
    )


_GANGWON_GRADES = _grades(
    ("AAA~BBB-", _UPPER_BBB, ("10", "15", "20", "30")),
    ("BB+~BB0", _BB, ("10", "15", "20", "29")),
    ("BB-", ("BB-",), ("9", "14", "19", "28")),
    ("B+~B-", _B, ("8", "13", "18", "27")),
    ("CCC+이하", _CCC, ("6", "10", "15", "24")),
)

# 충남 별표6 의 25점 열이며 세 판본이 같습니다.
_CHUNGNAM_GRADES = _grades(
    ("AAA~A-", _UPPER_A, ("25", "25", "25", "25")),
    ("BBB+", ("BBB+",), ("24.8", "24.8", "24.8", "24.8")),
    ("BBB0", ("BBB0", "BBB"), ("24.7", "24.7", "24.7", "24.7")),
    ("BBB-", ("BBB-",), ("24.6", "24.6", "24.6", "24.6")),
    ("BB+~BB0", _BB, ("24.5", "24.5", "24.5", "24.5")),
    ("BB-", ("BB-",), ("24.3", "24.3", "24.3", "24.3")),
    ("B+~B-", _B, ("24", "24", "24", "24")),
    ("CCC+이하", _CCC, ("20", "20", "20", "20")),
)

# 대전 별표3 은 배점한도(30·20·10·8점)별 열입니다. 2억 미만 배점한도가 단순노무는 8점,
# 기타 일반용역은 10점이라 등급표가 다릅니다.
_UPPER_BB0 = (*_UPPER_BBB, *_BB)
_DAEJEON_SIMPLE_GRADES = _grades(
    ("AAA~BB0", _UPPER_BB0, ("8", "10", "20", "30")),
    ("BB-", ("BB-",), ("7", "9", "19", "29")),
    ("B+~B-", _B, ("6", "8", "18", "28")),
    ("CCC+이하", _CCC, ("5", "6", "15", "24")),
)
_DAEJEON_GENERAL_GRADES = _grades(
    ("AAA~BB0", _UPPER_BB0, ("10", "10", "20", "30")),
    ("BB-", ("BB-",), ("9", "9", "19", "29")),
    ("B+~B-", _B, ("8", "8", "18", "28")),
    ("CCC+이하", _CCC, ("6", "6", "15", "24")),
)

_FourLimits = tuple[str | None, str | None, str | None, str | None]


def _item(
    key: str,
    name: str,
    limit: str,
    *,
    kind: str,
    source: str,
    section: str = "해당용역 수행능력",
    limit_min: str | None = "0",
    note: str | None = None,
) -> QuantScoreItem:
    return QuantScoreItem(
        section_no="I" if section == "해당용역 수행능력" else "II",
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
    performance: _FourLimits,
    performance_notes: _FourLimits,
    management: tuple[str, str, str, str],
    management_note: str,
    region: _FourLimits,
    region_note: str,
    labor: _FourLimits,
    labor_note: str | None,
    bonus: tuple[str, str, str, str],
    penalty: str,
    reputation_notes: _FourLimits,
    price: tuple[str, str, str, str],
    grades: tuple[LocalCreditGrade, ...],
    ability_includes_region: bool,
    region_auto: bool,
    attachment: str = "별표 1",
) -> LocalQuantScoreTable:
    """구간 순서(2억 미만부터)의 값으로 배점표를 만듭니다. None 은 원문에 없는 항목입니다."""
    bands = []
    for index, (band_key, band_label, upper_bound) in enumerate(_BANDS):
        items: list[QuantScoreItem] = []
        perf = performance[index]
        if perf is not None:
            items.append(
                _item(
                    QUANT_ITEM_PERFORMANCE,
                    "이행실적",
                    perf,
                    kind=QUANT_LIMIT_KIND_SCORE,
                    source=source,
                    note=performance_notes[index],
                )
            )
        items.append(
            _item(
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
                _item(
                    QUANT_ITEM_REGION,
                    "지역업체 참여도",
                    region_limit,
                    kind=QUANT_LIMIT_KIND_SCORE,
                    source=source,
                    section="지역업체 참여도",
                    note=region_note,
                )
            )
        labor_limit = labor[index]
        if labor_limit is not None:
            items.append(
                _item(
                    QUANT_ITEM_LABOR_PLAN,
                    "근로조건 이행계획의 적정성",
                    labor_limit,
                    kind=QUANT_LIMIT_KIND_SCORE,
                    source=source,
                    section="근로조건 이행계획",
                    note=labor_note,
                )
            )
        extra = reputation_notes[index]
        items.append(
            _item(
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
            _item(
                QUANT_ITEM_PRICE,
                "입찰가격",
                price[index],
                kind=QUANT_LIMIT_KIND_PRICE,
                source=source,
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
        ability_includes_region=ability_includes_region,
        region_auto=region_auto,
    )


def _ladder_note(period: str, steps: str, scores: str) -> str:
    return f"{period} 실적. 기준 대비 비율 {steps} 구간 점수: {scores}점."


_GANGWON_STEPS = "100% 이상/75%/50%/25%/0% 이상"
_GANGWON_PERIOD = "최근 5년(창업기업·소기업·소상공인 7년)"
_GANGWON_SPECIAL = (
    "2억원 미만 특별신인도: 해당용역 최근 5년 실적합계가 기초금액 이상이면 +2점을 "
    "가점 합계에 더합니다."
)
_GANGWON_MANAGEMENT = (
    f"{_CREDIT_ONLY} 추정가격 2억원 미만 경쟁입찰의 창업기업·소기업·소상공인은 "
    "경영상태 만점이므로 정량점수 총점을 직접 입력하십시오."
)


def _gangwon(*, simple_labor: bool) -> LocalQuantScoreTable:
    if simple_labor:
        region_limit, region_steps = "3", "30% 이상 3점, 20% 이상 2점, 10% 이상 1점."
    else:
        region_limit = "5"
        region_steps = "40% 이상 5점, 30% 이상 4점, 20% 이상 3점, 10% 이상 2점, 10% 미만 1점."
    return _table(
        table_name=f"강원특별자치도 {'단순노무' if simple_labor else '일반'}용역 적격심사",
        source=_SRC_GANGWON,
        performance=(None, "10", "25", "35"),
        performance_notes=(
            None,
            _ladder_note(_GANGWON_PERIOD, _GANGWON_STEPS, "10/9/8/7/6"),
            _ladder_note(_GANGWON_PERIOD, _GANGWON_STEPS, "25/22.5/20/17.5/15"),
            _ladder_note(_GANGWON_PERIOD, _GANGWON_STEPS, "35/31.5/28/24.5/21"),
        ),
        management=("10", "15", "20", "30"),
        management_note=_GANGWON_MANAGEMENT,
        region=(None, region_limit, region_limit, region_limit),
        region_note=(
            f"참여비율 {region_steps} 지역제한이거나 공동수급 불허이면 {region_limit}점입니다."
        ),
        labor=(None, "2", "2", "2") if simple_labor else (None, None, None, None),
        labor_note="근로조건 이행확약서를 제출하면 2점, 내지 않으면 0점입니다.",
        bonus=("6.5", "4.5", "4.5", "4.5"),
        penalty="-2",
        reputation_notes=(_GANGWON_SPECIAL, None, None, None),
        price=("90", "70", "50", "30"),
        grades=_GANGWON_GRADES,
        ability_includes_region=False,
        region_auto=True,
    )


_CHUNGNAM_STEPS = (
    "동등이상용역 100%/70%/40%/10% 이상 7/6/5/4점, 유사용역 3/2/1/0.5점을 합산해 7점 한도."
)


def _chungnam(
    source: str, *, period: str, special: str, ability_includes_region: bool
) -> LocalQuantScoreTable:
    perf_note = (
        f"{period} 실적. {_CHUNGNAM_STEPS} 3개월 이상 수행한 실적만 인정하며 아파트·주상복합 "
        "청소 실적은 인정하지 않습니다."
    )
    return _table(
        table_name="충청남도 시설분야용역 적격심사",
        source=source,
        performance=(None, None, "7", "7"),
        performance_notes=(None, None, perf_note, perf_note),
        management=("25", "25", "25", "25"),
        management_note=(
            f"재무비율 평가는 없습니다. {special} 해당하면 정량점수 총점을 직접 입력하십시오."
        ),
        region=(None, None, "3", "3"),
        region_note=(
            "참여비율 30% 이상 3점, 20% 이상 1점. 지역제한이거나 공동수급 불허이면 3점입니다."
        ),
        labor=("5", "5", "5", "5"),
        labor_note=(
            "근로조건 이행확약서를 제출하면 5점, 내지 않으면 0점이며 결격사유 감점 20점이 "
            "따로 적용됩니다."
        ),
        bonus=("4.25", "4.25", "4.25", "4.25"),
        penalty="-5",
        reputation_notes=(None, None, None, None),
        price=("70", "70", "60", "60"),
        grades=_CHUNGNAM_GRADES,
        ability_includes_region=ability_includes_region,
        region_auto=True,
    )


_DAEJEON_STEPS = "100% 이상/70%/40%/10%/10% 미만"
_DAEJEON_PERIOD = (
    "최근 5년(창업기업·소기업·소상공인 7년, 공고로 10년 이내·기준금액 70%까지 하향 가능)"
)
_DAEJEON_SPECIAL = (
    "2억원 미만 특별신인도: 최근 5년 실적합계가 당해 용역 기초금액 이상이면 +1점을 "
    "가점 합계에 더합니다."
)
_DAEJEON_REGION = (
    "참여비율 40% 이상 5점, 30% 이상 4점, 20% 이상 3점, 20% 미만 0점. 단독 또는 지역업체 간 "
    "공동 입찰은 5점입니다. 지역제한 등으로 수행능력에 합산한다고 공고에 적혀 있으면 "
    "5점을 입력하십시오."
)


def _daejeon(*, simple_labor: bool) -> LocalQuantScoreTable:
    if simple_labor:
        performance: _FourLimits = (None, "12", "22", "32")
        scores = ("12/11/10/9/0", "22/20/18/16/0", "32/29/26/23/0")
        management = ("8", "10", "20", "30")
        grades = _DAEJEON_SIMPLE_GRADES
        kind = "청소·시설물경비·시설물관리"
    else:
        performance = (None, "15", "25", "35")
        scores = ("15/13/11/9/0", "25/22/19/16/0", "35/31/27/23/0")
        management = ("10", "10", "20", "30")
        grades = _DAEJEON_GENERAL_GRADES
        kind = "기타 일반"
    suffix = " 3개월 이상 수행한 실적만 인정합니다." if simple_labor else ""
    low, middle, high = (
        f"{_ladder_note(_DAEJEON_PERIOD, _DAEJEON_STEPS, value)}{suffix}" for value in scores
    )
    return _table(
        table_name=f"대전광역시 {kind}용역 적격심사",
        source=_SRC_DAEJEON,
        performance=performance,
        performance_notes=(None, low, middle, high),
        management=management,
        management_note=(
            f"{_CREDIT_ONLY} 추정가격 2억원 미만의 소기업·소상공인·창업기업은 경영상태 "
            "만점이므로 정량점수 총점을 직접 입력하십시오."
        ),
        region=(None, "5", "5", "5"),
        region_note=_DAEJEON_REGION,
        labor=("2", "3", "3", "3") if simple_labor else (None, None, None, None),
        labor_note="근로조건 이행확약서를 제출하면 배점한도, 내지 않으면 0점입니다.",
        bonus=("11", "10", "10", "10"),
        penalty="-3",
        reputation_notes=(_DAEJEON_SPECIAL, None, None, None),
        price=("90", "70", "50", "30"),
        grades=grades,
        ability_includes_region=False,
        region_auto=False,
    )


REGION_TABLES: dict[str, LocalQuantScoreTable] = {
    "SERVC_LOCAL_GANGWON_20230611_ATTACH_01": _gangwon(simple_labor=False),
    "SERVC_LOCAL_GANGWON_20230611_SIMPLE_LABOR": _gangwon(simple_labor=True),
    "SERVC_LOCAL_CHUNGNAM_20200201_ATTACH_01": _chungnam(
        _SRC_CHUNGNAM_2019,
        period="최근 3년(창업기업 7년)",
        special=(
            "추정가격 고시금액 미만 중소기업자간 경쟁입찰(경쟁제품만)의 "
            "소기업·소상공인·창업기업은 만점입니다."
        ),
        ability_includes_region=True,
    ),
    "SERVC_LOCAL_CHUNGNAM_20211201_ATTACH_01": _chungnam(
        _SRC_CHUNGNAM_2021,
        period="최근 5년(창업기업·소기업·소상공인 7년)",
        special="추정가격 고시금액 미만 경쟁입찰의 소기업·소상공인·창업기업은 만점입니다.",
        ability_includes_region=True,
    ),
    "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01": _chungnam(
        _SRC_CHUNGNAM_2026,
        period="최근 5년(창업기업·소기업·소상공인 7년)",
        special="추정가격 고시금액 미만 경쟁입찰의 소기업·소상공인·창업기업은 만점입니다.",
        ability_includes_region=False,
    ),
    "SERVC_LOCAL_DAEJEON_20260101_ATTACH_01": _daejeon(simple_labor=False),
    "SERVC_LOCAL_DAEJEON_20260101_SIMPLE_LABOR": _daejeon(simple_labor=True),
}
