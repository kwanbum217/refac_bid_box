"""시·도 일반용역·단순노무 적격심사의 정량평가 배점표와 공통 조회.

경기·서울·인천 표를 직접 두고 다른 지역은 지역 모듈에서 합칩니다. 값의 근거는 각 표의 source 에 적은 원문 파일(data/sources/qualification/files)입니다.
조달청 별표 10·11 의 등급 점수와 신인도 항목은 쓰지 않습니다.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from src.app.services.evaluation_quant_core4_rest import REGION_TABLES as _CORE4_REGION_TABLES
from src.app.services.evaluation_quant_local_east import REGION_TABLES as _EAST_REGION_TABLES
from src.app.services.evaluation_quant_local_east_waste import (
    REGION_TABLES as _EAST_WASTE_REGION_TABLES,
)
from src.app.services.evaluation_quant_local_equipment import (
    REGION_TABLES as _EQUIPMENT_REGION_TABLES,
)
from src.app.services.evaluation_quant_local_jbgj import REGION_TABLES as _JBGJ_REGION_TABLES
from src.app.services.evaluation_quant_local_jejucb import REGION_TABLES as _JEJUCB_REGION_TABLES
from src.app.services.evaluation_quant_local_jnjngj import REGION_TABLES as _JNJNGJ_REGION_TABLES
from src.app.services.evaluation_quant_local_jnjngj_waste import (
    REGION_TABLES as _JNJNGJ_WASTE_REGION_TABLES,
)
from src.app.services.evaluation_quant_local_mid import REGION_TABLES as _MID_REGION_TABLES
from src.app.services.evaluation_quant_local_rest import REGION_TABLES as _REST_REGION_TABLES
from src.app.services.evaluation_quant_local_south import REGION_TABLES as _SOUTH_REGION_TABLES
from src.app.services.evaluation_quant_local_ulsgn import REGION_TABLES as _ULSGN_REGION_TABLES
from src.app.services.evaluation_quant_local_waste import REGION_TABLES as _WASTE_REGION_TABLES
from src.app.services.evaluation_rules import (
    LOCAL_BAND_KEYS,
    LOCAL_GRADE_B,
    LOCAL_GRADE_BB,
    LOCAL_GRADE_CCC,
    LOCAL_GRADE_UPPER_A,
    LOCAL_LOWEST_GRADE_LABEL,
    LOCAL_NO_GRADE_LABEL,
    QUANT_ITEM_MANAGEMENT,
    QUANT_ITEM_PERFORMANCE,
    QUANT_ITEM_PRICE,
    QUANT_ITEM_REGION,
    QUANT_ITEM_REPUTATION,
    QUANT_LIMIT_KIND_CREDIT_GRADE,
    QUANT_LIMIT_KIND_FIXED,
    QUANT_LIMIT_KIND_PRICE,
    QUANT_LIMIT_KIND_REPUTATION,
    QUANT_LIMIT_KIND_SCORE,
    LocalCreditGrade,
    LocalQuantScoreTable,
    QuantScoreItem,
    local_quant_bands,
)
from src.app.services.evaluation_rules import (
    local_credit_grade as _grade,
)
from src.app.services.evaluation_rules import (
    local_quant_item as _item,
)
from src.app.services.evaluation_rules_core import (
    LOCAL_QUANT_GG_GENERAL,
    LOCAL_QUANT_GG_SIMPLE,
    LOCAL_QUANT_INCHEON_484,
    LOCAL_QUANT_INCHEON_488,
    LOCAL_QUANT_SEOUL,
)
from src.app.services.evaluation_rules_local import LOCAL_QUANT_TABLE_KEY_BY_RULE_ID

_PRICE_LIMITS = ("90", "70", "50", "30")

_SRC_DIR = "data/sources/qualification/files"
_SRC_GG = (
    f"{_SRC_DIR}/gg/f12fd7374e39 경기도 일반용역 적격심사 세부기준 지침(2026.04.15.) 별표, "
    "744·748호 값 동일"
)
_SRC_SEOUL = f"{_SRC_DIR}/seoul/8cf449ed49f4_seoul_general_2024_08_12.hwp 별표 1"
_SRC_INCHEON_484 = f"{_SRC_DIR}/inan/c5240fea7895 별표 1, e121b4e457e7 별표 3 (예규 484호)"
_SRC_INCHEON_488 = f"{_SRC_DIR}/inan/4ae4aff8b521 별표 1, c999ba0461f8 별표 3 (예규 488호)"

_REGION_NOTE = (
    "참여비율 40% 이상 3점, 25% 이상 2점, 10% 이상 1점, 그 미만 0점. "
    "지역제한 공고이면 공고를 확인해 3점을 입력하십시오."
)
# 인천 별표 3 의 3.나 는 합산 평가를 입찰공고에 명시하도록 해, 공동수급 불허만으로는
# 합산 여부를 알 수 없습니다.
_INCHEON_REGION_NOTE = (
    "공고에 지역업체 배점한도를 합산한다고 적혀 있으면 3점, 참여비율로 평가한다고 적혀 있으면 "
    "40% 이상 3점, 25% 이상 2점, 10% 이상 1점, 그 미만 0점을 입력하십시오."
)

# 점수 열은 2억 미만, 2억~5억, 5억~10억, 10억 이상 순서입니다.
# 서류를 내지 않으면 최저등급입니다(경기 지침 제6조 2항, 인천 별표 5).
_GG_GRADES = (
    _grade("AAA~BBB0", (*LOCAL_GRADE_UPPER_A, "BBB+", "BBB0", "BBB"), "10", "15", "20", "30"),
    _grade("BBB-", ("BBB-",), "10", "15", "20", "29.5"),
    _grade("BB+~BB0", LOCAL_GRADE_BB, "10", "14.5", "19.5", "29"),
    _grade("BB-", ("BB-",), "9", "14", "19", "28"),
    _grade("B+~B-", LOCAL_GRADE_B, "8", "13", "18", "27"),
    _grade("CCC+이하", LOCAL_GRADE_CCC, "6", "10", "15", "24"),
    _grade(LOCAL_LOWEST_GRADE_LABEL, (LOCAL_NO_GRADE_LABEL,), "6", "10", "15", "24"),
)

# 서울은 신용평가등급이 없으면 0점입니다(별표 1 등급표 '없음' 행).
_SEOUL_GRADES = (
    _grade(
        "AAA~BBB-", (*LOCAL_GRADE_UPPER_A, "BBB+", "BBB0", "BBB", "BBB-"), "10", "20", "30", "30"
    ),
    _grade("BB+~BB0", LOCAL_GRADE_BB, "9.8", "19.6", "29.4", "29.4"),
    _grade("BB-", ("BB-",), "9.6", "19.2", "28.8", "28.8"),
    _grade("B+~B-", LOCAL_GRADE_B, "9.4", "18.8", "28.2", "28.2"),
    _grade("CCC+이하", LOCAL_GRADE_CCC, "6", "16", "24", "24"),
    _grade(LOCAL_NO_GRADE_LABEL, (), "0", "0", "0", "0"),
)

_INCHEON_GRADES = (
    _grade("AAA~A-", LOCAL_GRADE_UPPER_A, "10", "15", "20", "30"),
    _grade("BBB+", ("BBB+",), "9.7", "14.7", "19.7", "29.7"),
    _grade("BBB0", ("BBB0", "BBB"), "9.4", "14.4", "19.4", "29.5"),
    _grade("BBB-", ("BBB-",), "9.1", "14.1", "19.1", "29.3"),
    _grade("BB+~BB0", LOCAL_GRADE_BB, "8.8", "13.8", "18.8", "29"),
    _grade("BB-", ("BB-",), "8.5", "13.5", "18.5", "28.5"),
    _grade("B+~B-", LOCAL_GRADE_B, "8.2", "13.2", "18.2", "28"),
    _grade("CCC+이하", LOCAL_GRADE_CCC, "5", "10", "15", "25"),
    _grade(LOCAL_LOWEST_GRADE_LABEL, (LOCAL_NO_GRADE_LABEL,), "5", "10", "15", "25"),
)

# 이행실적 비율 100% 이상, 75%, 50%, 25%, 0% 이상 순서의 점수입니다.
_LADDER_37 = "37/33/29/25/21"
_LADDER_27 = "27/24/21/18/15"
_LADDER_12 = "12/11/10/9/8"


def _table(
    *,
    attachment: str,
    table_name: str,
    source: str,
    performance: tuple[tuple[str, str] | None, ...],
    management: tuple[str, ...],
    bonus: tuple[str, ...],
    penalty: str,
    grades: tuple[LocalCreditGrade, ...],
    ability_includes_region: bool,
    region_auto: bool = True,
) -> LocalQuantScoreTable:
    """구간 순서(2억 미만부터)의 값으로 배점표를 만듭니다. 2억 미만은 이행실적·지역 항목이 없습니다."""
    items_by_band = []
    for index in range(len(LOCAL_BAND_KEYS)):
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
                    note=f"기준금액 대비 실적 100%/75%/50%/25%/0% 이상: {ladder}점.",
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
                note="재무비율로 평가받는 경우에는 정량점수 총점을 직접 입력하십시오.",
            )
        )
        if perf is not None:
            items.append(
                _item(
                    QUANT_ITEM_REGION,
                    "지역업체 참여도",
                    "3",
                    kind=QUANT_LIMIT_KIND_SCORE,
                    source=source,
                    section="지역업체 참여도",
                    note=_REGION_NOTE if region_auto else _INCHEON_REGION_NOTE,
                )
            )
        items.append(
            _item(
                QUANT_ITEM_REPUTATION,
                "신인도",
                bonus[index],
                kind=QUANT_LIMIT_KIND_REPUTATION,
                source=source,
                limit_min=penalty,
                note="가점·감점 합계를 직접 입력합니다. 가점은 수행능력 배점한도 안에서만 반영합니다.",
            )
        )
        items.append(
            _item(
                QUANT_ITEM_PRICE,
                "입찰가격",
                _PRICE_LIMITS[index],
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
        ability_includes_region=ability_includes_region,
        region_auto=region_auto,
    )


_PERF_STANDARD = (None, ("12", _LADDER_12), ("27", _LADDER_27), ("37", _LADDER_37))
_PERF_SEOUL = (None, ("7", "7/6/5/4/3"), ("17", "17/15/13/11/9"), ("37", _LADDER_37))


def _gg(attachment: str, table_name: str, bonus: tuple[str, ...]) -> LocalQuantScoreTable:
    return _table(
        attachment=attachment,
        table_name=table_name,
        source=_SRC_GG,
        performance=_PERF_STANDARD,
        management=("10", "15", "20", "30"),
        bonus=bonus,
        penalty="-5",
        grades=_GG_GRADES,
        ability_includes_region=False,
    )


def _incheon(source: str, *, ability_includes_region: bool) -> LocalQuantScoreTable:
    return _table(
        attachment="별표 1",
        table_name="인천광역시 일반용역 적격심사",
        source=source,
        performance=_PERF_STANDARD,
        management=("10", "15", "20", "30"),
        # 2억 미만은 신인도 4.25 에 특별신인도 2점을 더합니다.
        bonus=("6.25", "4.25", "4.25", "4.25"),
        penalty="-12",
        grades=_INCHEON_GRADES,
        ability_includes_region=ability_includes_region,
        region_auto=False,
    )


_TABLES_BY_KEY: dict[str, LocalQuantScoreTable] = {
    LOCAL_QUANT_GG_SIMPLE: _gg(
        "별표 1-1", "경기도 단순노무용역 적격심사", ("8.5", "6.5", "6.5", "6.5")
    ),
    LOCAL_QUANT_GG_GENERAL: _gg(
        "별표 1-6", "경기도 기타 일반용역 적격심사", ("6.5", "4.5", "4.5", "4.5")
    ),
    LOCAL_QUANT_SEOUL: _table(
        attachment="별표 1",
        table_name="서울특별시 일반용역 적격심사",
        source=_SRC_SEOUL,
        performance=_PERF_SEOUL,
        management=("10", "20", "30", "30"),
        bonus=("13.5", "13.5", "13.5", "13.5"),
        penalty="-22",
        grades=_SEOUL_GRADES,
        ability_includes_region=True,
    ),
    LOCAL_QUANT_INCHEON_484: _incheon(_SRC_INCHEON_484, ability_includes_region=True),
    LOCAL_QUANT_INCHEON_488: _incheon(_SRC_INCHEON_488, ability_includes_region=False),
}


def merge_region_tables(
    *tables: dict[str, LocalQuantScoreTable],
) -> dict[str, LocalQuantScoreTable]:
    """지역 모듈의 배점표를 합칩니다. 같은 규칙 ID 가 두 번 나오면 오류입니다."""
    merged: dict[str, LocalQuantScoreTable] = {}
    for part in tables:
        duplicated = merged.keys() & part.keys()
        if duplicated:
            raise ValueError(f"시·도 배점표 규칙 ID 중복: {', '.join(sorted(duplicated))}")
        merged.update(part)
    return merged


# 지역 모듈을 추가할 때는 위 import 와 이 목록에 REGION_TABLES 를 더합니다. 지역 모듈은
# 순환 임포트를 피하도록 이 모듈이 아니라 evaluation_rules 에서 자료형을 가져옵니다.
_REGION_TABLE_SETS: tuple[dict[str, LocalQuantScoreTable], ...] = (
    _EAST_REGION_TABLES,
    _EAST_WASTE_REGION_TABLES,
    _SOUTH_REGION_TABLES,
    _MID_REGION_TABLES,
    _JEJUCB_REGION_TABLES,
    _JBGJ_REGION_TABLES,
    _ULSGN_REGION_TABLES,
    _JNJNGJ_REGION_TABLES,
    _JNJNGJ_WASTE_REGION_TABLES,
    _REST_REGION_TABLES,
    _EQUIPMENT_REGION_TABLES,
    _CORE4_REGION_TABLES,
    _WASTE_REGION_TABLES,
)

LOCAL_QUANT_SCORE_TABLES: dict[str, LocalQuantScoreTable] = merge_region_tables(
    {rule_id: _TABLES_BY_KEY[key] for rule_id, key in LOCAL_QUANT_TABLE_KEY_BY_RULE_ID.items()},
    *_REGION_TABLE_SETS,
)


def find_local_credit_grade(
    table: LocalQuantScoreTable, text: str | None
) -> LocalCreditGrade | None:
    """등급군 표기나 등급 코드를 그 지역 등급표에서 찾습니다. 'BBB-' 는 'BBB' 와 구분합니다."""
    if not text:
        return None
    target = "".join(text.split()).upper().replace("°", "0")
    for grade in table.grades:
        if target == grade.grade_group.upper() or target in grade.grade_codes:
            return grade
    return None


def region_points_automatic(raw_data: dict[str, Any]) -> bool:
    """공고 원자료로 공동수급 불허가 확인되면 True 입니다.

    지역제한 여부는 원자료로 확정할 수 없어 사용자에게 묻습니다.
    """
    return "공동수급불허" in str(raw_data.get("cmmnSpldmdMethdNm") or "")


def apply_notice_facts(
    table: LocalQuantScoreTable, raw_data: dict[str, Any]
) -> LocalQuantScoreTable:
    """지역업체 배점이 자동인 공고는 지역 항목을 고정값으로 바꾼 배점표를 돌려줍니다."""
    if not table.region_auto or not region_points_automatic(raw_data):
        return table
    return replace(
        table,
        bands=tuple(
            replace(
                band,
                items=tuple(
                    replace(
                        item,
                        limit_kind=QUANT_LIMIT_KIND_FIXED,
                        note=f"공동수급 불허 공고라 {item.limit}점을 자동 반영합니다.",
                    )
                    if item.item_key == QUANT_ITEM_REGION
                    else item
                    for item in band.items
                ),
            )
            for band in table.bands
        ),
    )
