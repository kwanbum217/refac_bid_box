"""공고문 지목으로만 배정되는 기관 규칙의 정량평가 배점표.

값은 각 기관 원문 별표의 표 셀을 옮긴 것입니다. 원문 위치와 셀은
docs/analysis/inst_citation_quant_20261226.md 에 있습니다.

총점을 직접 넣으면 quant_basis 와 무관하게 그 총점으로 계산하고(evaluations.py),
항목별 입력만 시·도 배점표와 같은 흐름(local_quant_score_table_for_rule)으로 계산합니다.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from decimal import Decimal

from src.app.services.evaluation_quant_core4_rest import (
    ANSAN_COLUMNS,
    ANSAN_TABLE,
    DTC_COLUMNS,
    DTC_TABLE,
)
from src.app.services.evaluation_quant_local import LOCAL_QUANT_SCORE_TABLES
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
    QUANT_LIMIT_KIND_CREDIT_GRADE,
    QUANT_LIMIT_KIND_PRICE,
    QUANT_LIMIT_KIND_REPUTATION,
    QUANT_LIMIT_KIND_SCORE,
    LocalCreditGrade,
    LocalQuantScoreTable,
    QuantScoreBand,
    local_quant_item,
)


@dataclass(frozen=True)
class InstitutionCitationQuantScoreTable(LocalQuantScoreTable):
    """기관 적격심사 별표. 시·도 표와 달리 원문이 인쇄한 추정가격 범위만 씁니다."""

    lower_bound: Decimal | None = None

    def covers(self, estimated_price: Decimal | int | float | str | None) -> bool:
        """원문 별표의 추정가격 범위에 드는 공고만 True 입니다."""
        uppers = [band.upper_bound for band in self.bands]
        if self.lower_bound is None and None in uppers and len(self.bands) == 1:
            return True
        try:
            price = Decimal(str(estimated_price))
        except ArithmeticError:
            return False
        if not price.is_finite() or price <= 0:
            return False
        if self.lower_bound is not None and price < self.lower_bound:
            return False
        return any(upper is None or price < upper for upper in uppers)


@dataclass(frozen=True)
class _BandCreditGrade(LocalCreditGrade):
    """구간 키가 시·도 네 구간과 다른 기관 등급 한 줄. scores 는 band_keys 순서입니다."""

    band_keys: tuple[str, ...] = ()

    def score_for(self, band_key: str) -> Decimal:
        return self.scores[self.band_keys.index(band_key)]


_GRADE_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("AAA~A-", LOCAL_GRADE_UPPER_A),
    ("BBB+", ("BBB+",)),
    ("BBB0", ("BBB0", "BBB")),
    ("BBB-", ("BBB-",)),
    ("BB+~BB0", LOCAL_GRADE_BB),
    ("BB-", ("BB-",)),
    ("B+~B-", LOCAL_GRADE_B),
    ("CCC+이하", LOCAL_GRADE_CCC),
    (LOCAL_LOWEST_GRADE_LABEL, (LOCAL_NO_GRADE_LABEL,)),
)

# 별표의 배점한도 열. 순서는 _GRADE_GROUPS 이며 마지막 값은 등급 미확인(최저등급)입니다.
_GRADES_30 = ("30", "30", "30", "30", "29.4", "28.8", "28.2", "24", "0")
_GRADES_25 = ("25", "24.8", "24.6", "24.4", "24.2", "24", "23.8", "20", "20")
_GRADES_20 = ("20", "19.8", "19.6", "19.4", "19.2", "19", "18.8", "16", "16")
_GRADES_15 = ("15", "14.8", "14.6", "14.4", "14.2", "14", "13.8", "12", "12")
_GRADES_10 = ("10", "9.8", "9.6", "9.4", "9.2", "9", "8.8", "7", "7")
_GRADES_10_AERAKWON = ("10", "10", "9.8", "9.6", "9.4", "9.2", "9", "7", "7")
_GRADES_10_WOOMYEONSAN = ("10", "9.5", "9", "8.5", "8", "7.5", "7", "5", "5")

_PRICE_SECTION = "입찰가격"
_LABOR_SECTION = "근로조건 이행계획의 적정성"


@dataclass(frozen=True)
class _Column:
    """별표의 추정가격 열 하나."""

    band_key: str
    band_label: str
    upper_bound: Decimal | None
    management: str
    grades: tuple[str, ...]
    price: str
    performance: str | None = None
    performance_note: str | None = None
    region: str | None = None
    labor: str | None = None
    management_note: str | None = None
    region_note: str | None = None
    labor_note: str | None = None


def _items(
    column: _Column,
    source: str,
    reputation: tuple[str, str] | None,
    reputation_note: str | None,
) -> QuantScoreBand:
    items = []
    if column.performance is not None:
        items.append(
            local_quant_item(
                QUANT_ITEM_PERFORMANCE,
                "이행실적",
                column.performance,
                kind=QUANT_LIMIT_KIND_SCORE,
                source=source,
                note=column.performance_note,
            )
        )
    items.append(
        local_quant_item(
            QUANT_ITEM_MANAGEMENT,
            "경영상태(신용평가등급)",
            column.management,
            kind=QUANT_LIMIT_KIND_CREDIT_GRADE,
            source=source,
            limit_min=None,
            note=column.management_note
            or "신용평가등급 외의 방법이나 배점한도 부여 특례는 정량점수 총점을 직접 입력하십시오.",
        )
    )
    if column.region is not None:
        items.append(
            local_quant_item(
                QUANT_ITEM_REGION,
                "지역업체 참여도",
                column.region,
                kind=QUANT_LIMIT_KIND_SCORE,
                source=source,
                section="지역업체 참여도",
                note=column.region_note
                or (
                    "참여비율 40% 이상 3점, 25% 이상 2점, 10% 이상 1점. 지역제한이 있거나 "
                    "공동수급을 허용하지 않는 입찰은 3점을 입력하십시오."
                ),
            )
        )
    if reputation is not None:
        bonus, penalty = reputation
        items.append(
            local_quant_item(
                QUANT_ITEM_REPUTATION,
                "신인도",
                bonus,
                kind=QUANT_LIMIT_KIND_REPUTATION,
                source=source,
                limit_min=penalty,
                note=reputation_note
                or "가점·감점 합계를 직접 입력합니다. 가점은 수행능력 배점한도 안에서만 반영합니다.",
            )
        )
    if column.labor is not None:
        items.append(
            local_quant_item(
                QUANT_ITEM_LABOR_PLAN,
                _LABOR_SECTION,
                column.labor,
                kind=QUANT_LIMIT_KIND_SCORE,
                source=source,
                section=_LABOR_SECTION,
                note=column.labor_note,
            )
        )
    items.append(
        local_quant_item(
            QUANT_ITEM_PRICE,
            "입찰가격",
            column.price,
            kind=QUANT_LIMIT_KIND_PRICE,
            source=source,
            section=_PRICE_SECTION,
            limit_min=None,
        )
    )
    return QuantScoreBand(
        band_key=column.band_key,
        band_label=column.band_label,
        items=tuple(items),
        total_limit=Decimal("100"),
        upper_bound=column.upper_bound,
    )


def _table(
    *,
    attachment: str,
    table_name: str,
    source: str,
    columns: tuple[_Column, ...],
    reputation: tuple[str, str] | None,
    lower_bound: Decimal | None = None,
    reputation_note: str | None = None,
    region_auto: bool = False,
) -> InstitutionCitationQuantScoreTable:
    keys = tuple(column.band_key for column in columns)
    grades = []
    for index, (group, codes) in enumerate(_GRADE_GROUPS):
        scores = [Decimal(column.grades[index]) for column in columns]
        scores += scores[-1:] * (4 - len(scores))
        grades.append(
            _BandCreditGrade(group, codes, (scores[0], scores[1], scores[2], scores[3]), keys)
        )
    return InstitutionCitationQuantScoreTable(
        attachment=attachment,
        table_name=table_name,
        source=source,
        bands=tuple(_items(column, source, reputation, reputation_note) for column in columns),
        is_institution=True,
        grades=tuple(grades),
        region_auto=region_auto,
        ability_includes_region=any(column.region is not None for column in columns),
        lower_bound=lower_bound,
    )


_500M = Decimal("500000000")
_200M = Decimal("200000000")


def _under_500m(upper_bound: Decimal | None, **values: object) -> _Column:
    return _Column("under_500m", "추정가격 5억원 미만", upper_bound, **values)  # type: ignore[arg-type]


def _over_500m(**values: object) -> _Column:
    return _Column("over_500m", "추정가격 5억원 이상", None, **values)  # type: ignore[arg-type]


_KAC = _table(
    attachment="별표 2",
    table_name="한국공항공사 시설분야용역 적격심사 (지침 제777호)",
    source="한국공항공사 일반용역 적격심사세부기준 지침 제777호 별표 2·별표 10",
    columns=(_under_500m(_500M, management="20", grades=_GRADES_20, labor="10", price="70"),),
    reputation=("4.25", "-5"),
)

_REB_SRC = "한국부동산원 적격심사 세부기준 별표 3·4·6·7 (공고 R26BK01819294 첨부)"
_REB = _table(
    attachment="별표 3",
    table_name="한국부동산원 청소·경비 용역 적격심사",
    source=_REB_SRC,
    columns=(
        _Column(
            "under_200m",
            "추정가격 2억원 미만",
            _200M,
            management="10",
            grades=_GRADES_10,
            performance="15",
            performance_note="별표 6: 동등이상 15/13/12/10점, 유사 8/7/6/5점.",
            labor="5",
            price="70",
        ),
        _Column(
            "over_200m",
            "추정가격 2억원 이상",
            None,
            management="15",
            grades=_GRADES_15,
            performance="20",
            performance_note="별표 6: 동등이상 20/18/16/14점, 유사 10/9/8/7점.",
            labor="5",
            price="60",
        ),
    ),
    reputation=("3", "-2"),
)

# 별표 7 의 등급표에는 20점 열이 없어 5억원 이상(경영상태 20점)은 등록하지 않습니다.
_AERAKWON = _table(
    attachment="별표 2",
    table_name="(재)대구애락원 단순노무용역 적격심사",
    source="(재)대구애락원 단순노무용역 적격심사 세부기준 별표 2·7 (공고 R26BK01857655 첨부)",
    columns=(
        _under_500m(
            _500M,
            management="10",
            grades=_GRADES_10_AERAKWON,
            performance="15",
            performance_note="동일용역 실적 5개 이상/4/3/2/1개 이하: 15/14/13/12/11점.",
            labor="5",
            price="70",
        ),
    ),
    reputation=("5", "-5"),
)

_KEIMYUNG = _table(
    attachment="별표 1",
    table_name="계명대학교 시설분야용역 적격심사",
    source="계명대학교 일반용역 적격심사기준 별표 1 (공고 R26BK01266300 첨부)",
    columns=(_under_500m(_500M, management="20", grades=_GRADES_20, labor="10", price="70"),),
    reputation=("4.25", "-5"),
)

_WOOMYEONSAN = _table(
    attachment="별표 1",
    table_name="우면산인프라웨이(주) 시설분야 일반용역 적격심사",
    source="우면산인프라웨이(주) 적격심사 세부평가기준 별표 1 (공고 R26BK01270427 첨부)",
    columns=(
        _Column(
            "all",
            "시설분야 일반용역",
            None,
            management="10",
            grades=_GRADES_10_WOOMYEONSAN,
            performance="30",
            performance_note=(
                "터널청소 실적 비율 100%/80%/60%/40%/25% 이상: 30/29/28/27/26점. "
                "25% 미만은 입찰이 제한됩니다."
            ),
            price="60",
        ),
    ),
    reputation=None,
)

_SH = _table(
    attachment="별표 1",
    table_name="서울주택도시개발공사 사옥 보안용역 적격심사",
    source="서울주택도시개발공사 사옥 보안용역 적격심사 세부기준 별표 1 (공고 R26BK01345978 첨부)",
    columns=(
        _Column(
            "500m_1b",
            "추정가격 5억원 이상 10억원 미만",
            Decimal("1000000000"),
            management="30",
            grades=_GRADES_30,
            performance="17",
            performance_note="실적 100%/75%/50%/25%/0% 이상: 17/15/13/11/9점.",
            region="3",
            price="50",
        ),
    ),
    reputation=("13.5", "-22"),
    lower_bound=_500M,
)

_KRA = _table(
    attachment="별표 2",
    table_name="한국마사회 시설분야용역 적격심사",
    source="한국마사회 일반용역 적격심사 세부기준 별표 2·7 (공고 R26BK01509296 첨부)",
    columns=(
        _under_500m(_500M, management="25", grades=_GRADES_25, labor="5", price="70"),
        _over_500m(
            management="25",
            grades=_GRADES_25,
            performance="10",
            performance_note="동등이상 10/9/8/7점. 유사용역 평점은 세부기준을 확인하십시오.",
            labor="5",
            price="60",
        ),
    ),
    reputation=("4.25", "-5"),
)

_KRC = _table(
    attachment="별표 2",
    table_name="한국농어촌공사 시설분야용역 적격심사 (20251001판)",
    source="한국농어촌공사 일반용역 적격심사세부기준(2025-10-01) 별표 2·9",
    columns=(
        _under_500m(_500M, management="20", grades=_GRADES_20, labor="10", price="70"),
        _over_500m(
            management="10",
            grades=_GRADES_10,
            performance="20",
            performance_note="별표 2-1 의 동등이상·유사용역 실적 평점을 입력하십시오.",
            labor="10",
            price="60",
        ),
    ),
    reputation=("4.25", "-5"),
)


# 졸음쉼터 두 사무소의 별표 2 는 같은 값입니다(docs/analysis/rest_area_standard_20261226.md).
def _rest_area(source: str, table_name: str) -> InstitutionCitationQuantScoreTable:
    return _table(
        attachment="별표 1",
        table_name=table_name,
        source=source,
        columns=(
            _under_500m(_500M, management="20", grades=_GRADES_20, labor="10", price="70"),
            _over_500m(
                management="10",
                grades=_GRADES_10,
                performance="20",
                labor="10",
                price="60",
            ),
        ),
        reputation=("4.25", "-5"),
    )


_KECO = _table(
    attachment="별표 2",
    table_name="한국환경공단 시설분야용역 적격심사",
    source=(
        "한국환경공단 일반용역 적격심사 세부기준 별표 2·10 "
        "(지침-406호 2023-05-01 판과 지침-554호 2026-01-01 판의 별표 10 값이 같음)"
    ),
    columns=(
        _under_500m(_500M, management="20", grades=_GRADES_20, labor="10", price="70"),
        _over_500m(
            management="10",
            grades=_GRADES_10,
            performance="20",
            labor="10",
            price="60",
        ),
    ),
    reputation=("4.25", "-5"),
)


def _kaoif() -> InstitutionCitationQuantScoreTable:
    """공고가 지목한 대구광역시 예규 제223호 별표 1 은 대구 단순노무 배점표와 같습니다."""
    daegu = LOCAL_QUANT_SCORE_TABLES["SERVC_LOCAL_DAEGU_20220930_ATTACH_01"]
    values = {field.name: getattr(daegu, field.name) for field in fields(daegu)}
    values["table_name"] = "대구광역시 단순노무 일반용역 적격심사 (예규 제223호, 공고 지목)"
    return InstitutionCitationQuantScoreTable(**values)


_DTC = _table(columns=tuple(_Column(**column) for column in DTC_COLUMNS), **DTC_TABLE)
_ANSAN = _table(columns=tuple(_Column(**column) for column in ANSAN_COLUMNS), **ANSAN_TABLE)


INSTITUTION_CITATION_QUANT_SCORE_TABLES: dict[str, InstitutionCitationQuantScoreTable] = {
    "SERVC_INST_DTC_20241025_GENERAL": _DTC,
    "SERVC_INST_ANSAN_20240206_GENERAL": _ANSAN,
    "SERVC_INST_KAC_20260302_FACILITY": _KAC,
    "SERVC_INST_REB_20260813_CLEANING_SECURITY": _REB,
    "SERVC_INST_AERAKWON_20261126_SIMPLE_LABOR": _AERAKWON,
    "SERVC_INST_KAOIF_20261111_DAEGU223_SIMPLE_LABOR": _kaoif(),
    "SERVC_INST_KEIMYUNG_20260109_FACILITY": _KEIMYUNG,
    "SERVC_INST_WOOMYEONSAN_20260113_FACILITY": _WOOMYEONSAN,
    "SERVC_INST_SH_20260220_SECURITY": _SH,
    "SERVC_INST_KRA_20220801_FACILITY": _KRA,
    "SERVC_INST_KRC_20251001_FACILITY": _KRC,
    "SERVC_INST_KECO_20230501_ATTACH_02": _KECO,
    "SERVC_INST_JEONJU_REST_AREA_20261201_ATTACH_01": _rest_area(
        "전주국토관리사무소 졸음쉼터 청소용역 적격심사 세부기준 별표 1·2",
        "전주국토관리사무소 졸음쉼터 청소용역 적격심사",
    ),
    "SERVC_INST_SUNCHEON_REST_AREA_20250101_ATTACH_01": _rest_area(
        "순천국토관리사무소 시설물 청소용역 적격심사 세부기준 별표 1·2",
        "순천국토관리사무소 시설물 청소용역 적격심사",
    ),
}
