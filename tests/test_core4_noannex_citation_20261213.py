"""시·도 기준명만 인용한 공고의 별표 1 행 선택 시험 (2026-12-13).

4개 업종 적격심사 공고 가운데 시·도 기준명만 인용하고 별표 번호·세부유형 표기가 없어
rule_key 가 비어 있던 공고를 고정합니다. 인용 문장만으로는 '단순노무' 행과 '단순노무 외'
행을 가를 수 없으므로, 과업 업무 목록이 청소·경비·검침·순찰뿐이고 설비 운전·정비나
기술 자격자 배치가 없을 때만 단순노무 행 키를 냅니다. 목록이 전문·특수 용역이거나
기술 업무가 섞이면 키를 내지 않습니다.

기준 코드(`a90361c8`)에서는 같은 문단이 키를 내지 못하므로, 아래 단순노무 행 기대값
시험은 기준 코드에서 실패하고 이 브랜치에서 통과합니다.
"""

from __future__ import annotations

from datetime import date

import pytest

from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

SEOUL_SIMPLE_ID = "SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR"
SEOUL_GENERAL_ID = "SERVC_LOCAL_SEOUL_20240812_ATTACH_01"
GANGWON_SIMPLE_ID = "SERVC_LOCAL_GANGWON_20230611_SIMPLE_LABOR"
INCEON_OLD_SIMPLE_ID = "SERVC_LOCAL_INCHEON_20241204_SIMPLE_LABOR"
INCEON_CURRENT_SIMPLE_ID = "SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR"
INCEON_OLD_GENERAL_ID = "SERVC_LOCAL_INCHEON_20241204_ATTACH_01"


def _judge(notice_date: date, segments: tuple[tuple[str, str, str], ...]) -> object:
    return judge_notice_texts(
        [TextSegment(*segment) for segment in segments], notice_date=notice_date
    )


# 공고명 낱말이 단순노무로만 읽히지 않아('보안 대행'의 '대행') 종전 판정이 행을 고르지
# 못한 공고입니다. 기준명만 인용한 문장이라 문장만으로는 행을 정할 수 없고, 과업 목록이
# 청소·미화뿐이므로 단순노무 행을 고릅니다.
SEOUL_WORK_TITLE = (
    ("입찰공고문.hwp", "문단 0", "가. 용 역 명 : 2026년 양재역환승주차장 청소 및 보안 대행용역"),
    (
        "입찰공고문.hwp",
        "문단 1",
        "다.본입찰은적격심사대상으로「서울특별시일반용역적격심사세부기준」(2024.7.)을적용하여"
        "적격심사대상자중예정가격이하로서낙찰하한율87.745%이상최저가격으로입찰한순으로"
        "적격심사를실시합니다.",
    ),
    ("과업지시서.hwp", "문단 0", "가. 청소 업무: 주차장 및 화장실 청소, 미화"),
    ("입찰공고문.hwp", "문단 2", "본 입찰은 적격심사 대상 용역입니다."),
)

# 공고명(파일 이름)에 업무 낱말이 없는 공고입니다. 본문 용역명 줄이 공중화장실 청소
# 위탁관리라고 밝히고 과업 목록도 청소·미화뿐이므로 단순노무 행을 고릅니다.
GANGWON_SERVICE_NAME = (
    (
        "공고문.pdf",
        "문단 0",
        "※강원특별자치도일반용역적격심사세부기준 참고(입찰서 제출 시 확인)",
    ),
    (
        "공고문.pdf",
        "문단 1",
        "용역명2027년공중화장실청소위탁관리용역 용역현장 낙산C지구 백사장 공중화장실 외 53개소",
    ),
    ("과업지시서.hwpx", "문단 0", "청소관리용역 과업지시서: 공중화장실 청소 및 미화"),
    ("공고문.pdf", "문단 2", "본 입찰은 적격심사 대상 용역입니다."),
)

# 실제 강원 공고처럼 기준 줄이 적용 어구 없이 끊기고(모양 검사 미통과), 세부유형
# 표기와 인용 시·도가 서로 다른 문단에 흩어진 경우입니다. 문서 전체에서 시·도가 하나로
# 정해지고 업무 목록이 청소뿐이므로 문서 단위 보충으로 단순노무 행을 고릅니다.
GANGWON_DOCUMENT_LEVEL = (
    ("공고문.pdf", "문단 0", "m강원특별자치도일반용역적격심사4."),
    (
        "공고문.pdf",
        "문단 1",
        "추정가격2억원미만인일반용역(단순노무용역)[별표1]을적용하며,예정가격이하로서"
        "낙찰하한율【87.745%】이상최저가입찰자순으로적격심사하여종합평점이95점이상인자를"
        "낙찰자로결정합니다.",
    ),
    (
        "공고문.pdf",
        "문단 2",
        "1입찰에부치는사항용역명2027년공중화장실청소위탁관리용역 용역현장 낙산C지구",
    ),
    ("공고문.pdf", "문단 3", "본 입찰은 적격심사 대상 용역입니다."),
)

# 시·도가 둘 이상 섞인 문서는 문서 단위 보충으로도 하나를 고르지 않습니다.
MULTI_REGION = (
    (
        "공고문.pdf",
        "문단 0",
        "※서울특별시일반용역적격심사세부기준 참고, 부산광역시일반용역적격심사세부기준 참고",
    ),
    ("공고문.pdf", "문단 1", "용역명2027년청사청소용역"),
    ("공고문.pdf", "문단 2", "본 입찰은 적격심사 대상 용역입니다."),
)

# 과업 목록에 방재실 운영·기계설비 유지관리가 섞이면 설비 운전관리 업무이므로 행을
# 확정하지 않습니다. 제목에 청소가 있어도 키를 내지 않습니다.
SEOUL_TECHNICAL_WORK = (
    ("입찰공고문.hwp", "문단 0", "가. 용 역 명 : 2026년 청사 시설물 관리 용역"),
    (
        "입찰공고문.hwp",
        "문단 1",
        "나.본용역은적격심사대상으로「서울특별시일반용역적격심사세부기준」을적용합니다.",
    ),
    ("과업지시서.hwp", "문단 0", "가. 청소 업무: 사무실 청소"),
    ("과업지시서.hwp", "문단 1", "나. 방재실 운영관리 및 기계설비 유지관리"),
    ("입찰공고문.hwp", "문단 2", "본 입찰은 적격심사 대상 용역입니다."),
)

# 방역소독처럼 별도 업무 분야가 제목에 있으면 대상 시설 청소가 목록에 섞여도
# 단순노무 행으로 보지 않습니다.
SEOUL_SPECIALIST_SERVICE = (
    ("입찰공고문.hwp", "문단 0", "가. 용 역 명 : 2026년 방역소독관리대행 용역"),
    (
        "입찰공고문.hwp",
        "문단 1",
        "다.적격심사는「서울특별시일반용역적격심사세부기준」을적용합니다.",
    ),
    ("과업지시서.hwp", "문단 0", "용역명2026년방역소독관리대행용역(대상 시설 청소 포함)"),
    ("입찰공고문.hwp", "문단 2", "본 입찰은 적격심사 대상 용역입니다."),
)

# 인천은 같은 세부유형에 판본이 둘이라 공고일로 판본을 고릅니다. 공고명은 업무 낱말이
# 없고 본문 용역명 줄이 청소 용역이라고 밝힙니다.
INCEON_EDITION = (
    ("입찰공고문.hwp", "문단 0", "가. 용 역 명 : 2026년 청사 관리 용역"),
    (
        "입찰공고문.hwp",
        "문단 1",
        "가.본용역은적격심사대상으로「인천광역시일반용역적격심사세부기준」을적용합니다.",
    ),
    ("과업지시서.hwp", "문단 0", "용역명2026년청사청소용역"),
    ("입찰공고문.hwp", "문단 2", "본 입찰은 적격심사 대상 용역입니다."),
)

# 별표 1 인용 문장이 일반용역(단순노무 외) 행 키를 이미 확정한 공고입니다. 같은 문서의
# 다른 문장(인건비 기준 안내)에 업무 목록 보충이 붙어도 확정 키를 지우지 않습니다.
INCEON_CONFIRMED_ANNEX = (
    ("입찰공고문.hwp", "문단 0", "가. 용 역 명 : 공고문(남동구 공공체육시설 관리용역)"),
    (
        "입찰공고문.hwp",
        "문단 1",
        "라.적격심사기준:「인천광역시일반용역적격심사세부기준」(인천광역시예규제484호,"
        "2024.12.04.시행)」[별표1]4.추정가격10억원미만5억원이상인일반용역에의하여심사합니다.",
    ),
    (
        "입찰공고문.hwp",
        "문단 2",
        "인건비는인천광역시일반용역적격심사세부기준에따라“예정가격산정시적용한노임에"
        "낙찰률을곱한수준이상의임금”을지급하겠습니다.",
    ),
    ("과업지시서.hwp", "문단 0", "용역명2026년청사청소용역"),
    ("입찰공고문.hwp", "문단 3", "본 입찰은 적격심사 대상 용역입니다."),
)


def test_standard_name_only_with_simple_work_title_gets_simple_row() -> None:
    """기준명만 인용한 서울 공고도 과업 목록이 청소·미화뿐이면 단순노무 행입니다."""
    verdict = _judge(date(2025, 12, 10), SEOUL_WORK_TITLE)
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == SEOUL_SIMPLE_ID


def test_standard_name_only_with_service_name_line_gets_simple_row() -> None:
    """공고명에 업무 낱말이 없어도 용역명 줄이 청소 용역이면 단순노무 행입니다."""
    verdict = _judge(date(2026, 11, 24), GANGWON_SERVICE_NAME)
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == GANGWON_SIMPLE_ID


def test_standard_name_only_split_across_paragraphs_gets_simple_row() -> None:
    """기준 줄과 세부유형 표기가 다른 문단에 흩어져도 시·도가 하나면 행을 고릅니다."""
    verdict = _judge(date(2026, 12, 1), GANGWON_DOCUMENT_LEVEL)
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == GANGWON_SIMPLE_ID


def test_standard_name_only_with_two_regions_gets_no_row() -> None:
    """시·도가 둘 이상 섞인 문서는 문서 단위 보충으로 하나를 고르지 않습니다."""
    verdict = _judge(date(2026, 12, 1), MULTI_REGION)
    assert verdict.rule_key is None


@pytest.mark.parametrize(
    ("name", "segments"),
    [
        ("technical", SEOUL_TECHNICAL_WORK),
        ("specialist", SEOUL_SPECIALIST_SERVICE),
    ],
)
def test_standard_name_only_without_simple_work_list_gets_no_row(
    name: str, segments: tuple[tuple[str, str, str], ...]
) -> None:
    """설비 운전·기술 자격이나 전문 업무가 섞이면 행을 확정하지 않습니다."""
    verdict = _judge(date(2026, 2, 10), segments)
    assert verdict.verdict == "qualification", name
    assert verdict.rule_key is None, name


@pytest.mark.parametrize(
    ("notice_date", "expected"),
    [
        (date(2025, 6, 2), INCEON_OLD_SIMPLE_ID),
        (date(2026, 1, 26), INCEON_CURRENT_SIMPLE_ID),
    ],
)
def test_standard_name_only_row_follows_notice_edition(notice_date: date, expected: str) -> None:
    """업무 목록으로 고른 행도 공고일이 속한 판본의 키를 씁니다."""
    verdict = _judge(notice_date, INCEON_EDITION)
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == expected


def test_standard_name_only_rescue_keeps_confirmed_annex_key() -> None:
    """업무 목록 보충은 문서가 이미 확정한 별표 1 행 키를 덮지 않습니다."""
    verdict = _judge(date(2025, 6, 2), INCEON_CONFIRMED_ANNEX)
    assert verdict.verdict == "qualification"
    assert verdict.rule_key == INCEON_OLD_GENERAL_ID
