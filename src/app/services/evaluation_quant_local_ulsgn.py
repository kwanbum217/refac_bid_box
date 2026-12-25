"""울산 일반·단순노무와 경남 청사관리용역 적격심사의 정량평가 배점표.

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

_SRC_DIR = "data/sources/qualification/files"
_SRC_ULSAN = f"{_SRC_DIR}/ulsan/0e673b450ec3_ulsan_general_20220810.tbl.txt 별표 1·3·4·5"
_SRC_GN_CHEONGSA = f"{_SRC_DIR}/gn/ac96024ea5b6_gn_att1.bin 별표 1·2"

_BANDS: tuple[tuple[str, str, Decimal | None, str], ...] = (
    ("under_200m", "추정가격 2억원 미만", Decimal("200000000"), "90"),
    ("200m_500m", "추정가격 2억원 이상 5억원 미만", Decimal("500000000"), "70"),
    ("500m_1b", "추정가격 5억원 이상 10억원 미만", Decimal("1000000000"), "50"),
    ("over_1b", "추정가격 10억원 이상", None, "30"),
)

_UPPER_A = ("AAA", "AA+", "AA0", "AA-", "A+", "A0", "A-")
_BBB = ("BBB+", "BBB0", "BBB", "BBB-")


def _grades(*rows: tuple[str, str, str, str]) -> tuple[LocalCreditGrade, ...]:
    """행은 AAA~BBB-, BB+~BB0, BB-, B+~B-, CCC+ 이하 순서이고 열은 2억 미만부터 10억 이상입니다.

    서류를 내지 않으면 최저등급입니다(울산 별표 5, 경남 청사 별표 2).
    """
    groups = (
        ("AAA~BBB-", (*_UPPER_A, *_BBB)),
        ("BB+~BB0", ("BB+", "BB0", "BB")),
        ("BB-", ("BB-",)),
        ("B+~B-", ("B+", "B0", "B", "B-")),
        ("CCC+이하", ("CCC+", "CCC", "CCC-", "CC", "C", "D")),
        (LOWEST_GRADE_LABEL, (NO_GRADE_LABEL,)),
    )
    values = [tuple(Decimal(score) for score in row) for row in (*rows, rows[-1])]
    return tuple(
        LocalCreditGrade(group, codes, (row[0], row[1], row[2], row[3]))
        for (group, codes), row in zip(groups, values, strict=True)
    )


_ULSAN_GRADES = _grades(
    ("10", "15", "20", "30"),
    ("10", "15", "20", "29"),
    ("9", "14", "19", "28"),
    ("8", "13", "18", "27"),
    ("6", "10", "15", "24"),
)

_GN_GRADES = _grades(
    ("8", "8", "20", "30"),
    ("7.8", "7.8", "19", "29"),
    ("7.6", "7.6", "18", "28"),
    ("7.4", "7.4", "17", "27"),
    ("6", "6", "16", "26"),
)


def _item(
    key: str,
    name: str,
    limit: str,
    *,
    source: str,
    section_no: str = "I",
    section: str = "해당용역 수행능력",
    kind: str = QUANT_LIMIT_KIND_SCORE,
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


_MANAGEMENT_NOTE = "재무비율로 평가받는 경우에는 정량점수 총점을 직접 입력하십시오."


def _table(
    *,
    table_name: str,
    source: str,
    performance: tuple[tuple[str, str] | None, ...],
    management: tuple[str, ...],
    reputation: tuple[tuple[str, str, str], ...],
    region_note: str,
    grades: tuple[LocalCreditGrade, ...],
    region_auto: bool,
    labor_plan_note: str | None = None,
) -> LocalQuantScoreTable:
    """구간 순서(2억 미만부터)의 값으로 배점표를 만듭니다. 2억 미만은 이행실적·지역 항목이 없습니다.

    reputation 은 구간마다 (가점 한도, 감점 한도, 안내) 입니다.
    """
    bands = []
    for index, (band_key, band_label, upper_bound, price_limit) in enumerate(_BANDS):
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
                note=_MANAGEMENT_NOTE,
            )
        )
        if perf is not None:
            items.append(
                _item(
                    QUANT_ITEM_REGION,
                    "지역업체 참여도",
                    "5",
                    source=source,
                    section_no="II",
                    section="지역업체 참여도",
                    note=region_note,
                )
            )
        bonus, penalty, reputation_note = reputation[index]
        items.append(
            _item(
                QUANT_ITEM_REPUTATION,
                "신인도",
                bonus,
                source=source,
                kind=QUANT_LIMIT_KIND_REPUTATION,
                limit_min=penalty,
                note=reputation_note,
            )
        )
        if labor_plan_note is not None:
            items.append(
                _item(
                    QUANT_ITEM_LABOR_PLAN,
                    "근로조건 이행계획의 적정성",
                    "2",
                    source=source,
                    section="근로조건",
                    note=labor_plan_note,
                )
            )
        items.append(
            _item(
                QUANT_ITEM_PRICE,
                "입찰가격",
                price_limit,
                source=source,
                section_no="II",
                section="입찰가격",
                kind=QUANT_LIMIT_KIND_PRICE,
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
        ability_includes_region=False,
        region_auto=region_auto,
    )


_ULSAN_REPUTATION_NOTE = (
    "가점·감점 합계를 직접 입력합니다. 가점은 수행능력 배점한도 안에서만 반영합니다. "
    "중소기업만 참여하는 입찰에는 중소기업·공동수급 가점을 적용하지 않습니다."
)
_ULSAN_LABOR_PENALTY_NOTE = " 근로조건 이행확약서를 제출하지 않으면 -6점입니다."
_ULSAN_SPECIAL_NOTE = (
    " 추정가격 2억원 미만 특별신인도 +2점: 해당용역 실적 합계가 기초금액 이상인 경우이며, "
    "실적 기간이 원문마다 5년(별표 1)과 3년(별표 3)으로 다르니 공고를 확인하십시오."
)
_ULSAN_REGION_NOTE = (
    "참여비율 40% 이상 5점, 30% 이상 4점, 20% 이상 3점, 10% 이상 2점, 그 미만 1점. "
    "지역제한이거나 공동수급을 허용하지 않은 공고는 5점입니다."
)


def _ulsan(table_name: str, *, simple_labor: bool) -> LocalQuantScoreTable:
    base_note = _ULSAN_REPUTATION_NOTE + (_ULSAN_LABOR_PENALTY_NOTE if simple_labor else "")
    reputation = ("7.25", "-10", base_note)
    return _table(
        table_name=table_name,
        source=_SRC_ULSAN,
        performance=(
            None,
            ("10", "기준금액 대비 실적 100%/75%/50%/25%/0% 이상: 10/9/8/7/6점."),
            ("25", "기준금액 대비 실적 100%/75%/50%/25%/0% 이상: 25/22.5/20/17.5/15점."),
            ("35", "기준금액 대비 실적 100%/75%/50%/25%/0% 이상: 35/31.5/28/24.5/21점."),
        ),
        management=("10", "15", "20", "30"),
        # 2억 미만은 특별신인도 2점을 가점 한도에 더합니다.
        reputation=(
            ("9.25", "-10", base_note + _ULSAN_SPECIAL_NOTE),
            reputation,
            reputation,
            reputation,
        ),
        region_note=_ULSAN_REGION_NOTE,
        grades=_ULSAN_GRADES,
        region_auto=True,
    )


_GN_PERFORMANCE_BASIS = (
    "건물 연면적 대비 실적(공동주택·주상복합 주거용 면적 제외, 최근 5년, "
    "창업기업·소기업·소상공인 7년) 100%/75%/50%/25% 이상/25% 미만: "
)
_GN_REPUTATION_NOTE = (
    "가점·감점 합계를 직접 입력합니다. 가점은 이행실적·경영상태와 합쳐 수행능력 배점한도 안에서만 "
    "반영합니다."
)
_GN_SPECIAL_NOTE = (
    "추정가격 2억원 미만은 특별신인도(해당용역 최근 5년 실적 합계가 기초금액 이상이면 +2점, "
    "창업기업·소기업·소상공인 7년)와 안전보건 확보만 평가합니다. 합계를 직접 입력하십시오."
)
_GN_REGION_NOTE = (
    "공고에 지역업체 배점한도를 수행능력에 합산한다고 적혀 있으면 그 점수(5점 또는 3점)를 입력하고, "
    "아니면 참여비율 40% 이상 5점, 25% 이상 4점, 10% 이상 3점, 그 미만 0점을 입력하십시오."
)
_GN_LABOR_PLAN_NOTE = "임금 지급 확약서 제출 1점, 법령 준수 확약서 제출 1점, 미제출은 0점입니다."


def _gn_cheongsa() -> LocalQuantScoreTable:
    reputation = ("10.5", "-4", _GN_REPUTATION_NOTE)
    return _table(
        table_name="경상남도 청사관리용역 적격심사",
        source=_SRC_GN_CHEONGSA,
        performance=(
            None,
            ("15", f"{_GN_PERFORMANCE_BASIS}15/13/11/9/7점."),
            ("23", f"{_GN_PERFORMANCE_BASIS}23/21/18/15/12점."),
            ("33", f"{_GN_PERFORMANCE_BASIS}33/30/27/24/21점."),
        ),
        management=("8", "8", "20", "30"),
        # 2억 미만 가점 한도 4.0 에는 특별신인도 2점이 이미 들어 있습니다.
        reputation=(("4", "-2", _GN_SPECIAL_NOTE), reputation, reputation, reputation),
        region_note=_GN_REGION_NOTE,
        grades=_GN_GRADES,
        region_auto=False,
        labor_plan_note=_GN_LABOR_PLAN_NOTE,
    )


REGION_TABLES: dict[str, LocalQuantScoreTable] = {
    "SERVC_LOCAL_ULSAN_20220810_ATTACH_01": _ulsan(
        "울산광역시 일반용역 적격심사", simple_labor=False
    ),
    "SERVC_LOCAL_ULSAN_20220810_SIMPLE_LABOR": _ulsan(
        "울산광역시 단순노무용역 적격심사", simple_labor=True
    ),
    "SERVC_LOCAL_GN_20230130_ATTACH_01": _gn_cheongsa(),
}
