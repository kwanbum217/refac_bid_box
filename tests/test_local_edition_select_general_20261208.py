"""시·도 판본 선택 회귀 시험 (2026-12-08).

경상남도·광주광역시·대구광역시·대전광역시·충청남도는 판본이 둘 이상 등록됐지만
종전에는 최신판 키만 냈습니다. 인용 예규·공고 번호나 공고일로 판본을 먼저 정하고
그 판본의 같은 세부유형 키를 내도록 바꾼 동작을 고정합니다. 공고일이 없으면 종전
동작(최신판)을 유지합니다.

새 심볼 import 는 시험 함수 안에서 합니다. 기준 코드에서 수집 오류가 아니라 단언
실패가 되게 하기 위해서입니다.
"""

from __future__ import annotations

from datetime import date

GN_GENERAL = "SERVC_LOCAL_GN_20230105_ATTACH_01"
GN_BUILDING_MANAGEMENT = "SERVC_LOCAL_GN_20230130_ATTACH_01"
GWANGJU_WASTE_CURRENT = "SERVC_LOCAL_GWANGJU_20221115_ATTACH_1_3_METRO_350"
DAEGU_SIMPLE_OLD = "SERVC_LOCAL_DAEGU_20220930_ATTACH_01"
DAEGU_SIMPLE_NEW = "SERVC_LOCAL_DAEGU_20260511_ATTACH_01"
DAEGU_WASTE_OLD = "SERVC_LOCAL_DAEGU_20220930_ATTACH_04"
DAEGU_WASTE_NEW = "SERVC_LOCAL_DAEGU_20260511_ATTACH_04"
DAEJEON_WASTE_OLD = "SERVC_LOCAL_DAEJEON_20240120_ATTACH_1_3"
DAEJEON_WASTE_NEW = "SERVC_LOCAL_DAEJEON_20260101_ATTACH_1_3"
CHUNGNAM_FACILITY_OLD = "SERVC_LOCAL_CHUNGNAM_20200201_ATTACH_01"
CHUNGNAM_FACILITY_NEW = "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01"
CHUNGNAM_WASTE_OLD = "SERVC_LOCAL_CHUNGNAM_20200201_ATTACH_03"

GN_BUILDING_MANAGEMENT_SENTENCE = (
    "나. 낙찰자 결정은 「경상남도 청사관리용역 적격심사 세부기준」 [별표 1] "
    "청사관리용역 적격심사 세부기준에 의합니다."
)


def _judge(paragraphs: list[str], notice_date: date | None = None):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    segments = [
        TextSegment("입찰공고문.hwp", f"문단 {index}", paragraph)
        for index, paragraph in enumerate(paragraphs)
    ]
    return judge_notice_texts(segments, notice_date=notice_date)


def _expect_rule_key(verdict, expected: str | None) -> None:
    """규칙 키를 비교합니다. gitleaks 의 key=value 오탐을 피하려고 변수로 받습니다."""
    assert verdict.rule_key == expected


def _chungnam(annex: str, service_name: str, citation: str = "") -> str:
    basis = f"「충청남도 일반용역 적격심사 세부기준」{citation}"
    return f"나. 낙찰자 결정은 {basis} [별표 {annex}] {service_name} 적격심사 세부기준에 의합니다."


def _daegu(annex: str, service_name: str, citation: str = "") -> str:
    basis = f"「대구광역시 일반용역 적격심사 세부기준」{citation}"
    return f"나. 낙찰자 결정은 {basis} [별표 {annex}] {service_name} 적격심사 세부기준에 의합니다."


def _daejeon(annex: str, service_name: str, citation: str = "") -> str:
    basis = f"「대전광역시 일반용역 적격심사 세부기준」{citation}"
    return f"나. 낙찰자 결정은 {basis} [별표 {annex}] {service_name} 적격심사 세부기준에 의합니다."


def _gwangju(annex: str, service_name: str, citation: str = "") -> str:
    basis = f"「광주광역시 일반용역 적격심사 세부기준」{citation}"
    return f"나. 낙찰자 결정은 {basis} [별표 {annex}] {service_name} 적격심사 세부기준에 의합니다."


def test_gyeongnam_old_period_reads_general_annex_one() -> None:
    """청사관리 세부기준 시행 전 공고는 일반용역 별표 1(2023-01-05)로 읽습니다."""
    verdict = _judge([GN_BUILDING_MANAGEMENT_SENTENCE], notice_date=date(2023, 1, 15))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, GN_GENERAL)


def test_gyeongnam_new_period_reads_building_management() -> None:
    """청사관리 세부기준 시행 후 공고는 청사관리 판본 키를 냅니다."""
    verdict = _judge([GN_BUILDING_MANAGEMENT_SENTENCE], notice_date=date(2025, 12, 15))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, GN_BUILDING_MANAGEMENT)


def test_gyeongnam_no_notice_date_keeps_latest() -> None:
    """공고일이 없으면 종전처럼 최신판 키를 유지합니다."""
    verdict = _judge([GN_BUILDING_MANAGEMENT_SENTENCE])

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, GN_BUILDING_MANAGEMENT)


def test_gwangju_old_period_keeps_current_key_due_to_amount_bands() -> None:
    """광주 구판은 같은 별표에 본청·자치구 규칙이 둘이라 현행 금액 선택 키를 유지합니다."""
    verdict = _judge(
        [
            _gwangju(
                "1-3",
                "폐기물처리용역",
                "(광주광역시 예규 제377호, 2022. 11. 15. 시행)",
            )
        ],
        notice_date=date(2023, 6, 1),
    )

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, GWANGJU_WASTE_CURRENT)


def test_gwangju_new_period_matches_old_period_key() -> None:
    """광주 신판 공고도 같은 현행 키를 냅니다(구판과 신판 키가 같음)."""
    verdict = _judge([_gwangju("1-3", "폐기물처리용역")], notice_date=date(2025, 6, 1))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, GWANGJU_WASTE_CURRENT)


def test_gwangju_no_notice_date_keeps_latest() -> None:
    """공고일이 없으면 종전처럼 최신판 키를 유지합니다."""
    verdict = _judge([_gwangju("1-3", "폐기물처리용역")])

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, GWANGJU_WASTE_CURRENT)


def test_daegu_old_period_reads_old_simple_labor_key() -> None:
    """2026-05-11 이전 공고는 2022-09-30 판 단순노무 키를 냅니다."""
    verdict = _judge([_daegu("1", "단순노무용역")], notice_date=date(2025, 12, 15))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, DAEGU_SIMPLE_OLD)


def test_daegu_old_citation_selects_old_edition() -> None:
    """시행일 이후 공고라도 예규 제223호를 인용하면 구판 키를 냅니다."""
    verdict = _judge(
        [
            _daegu(
                "1",
                "단순노무용역",
                "(대구광역시 예규 제223호, 2022. 9. 30. 시행)",
            )
        ],
        notice_date=date(2026, 6, 1),
    )

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, DAEGU_SIMPLE_OLD)


def test_daegu_new_period_reads_new_simple_labor_key() -> None:
    """시행일 이후 공고는 신판 단순노무 키를 냅니다."""
    verdict = _judge([_daegu("1", "단순노무용역")], notice_date=date(2026, 6, 1))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, DAEGU_SIMPLE_NEW)


def test_daegu_new_citation_selects_new_edition() -> None:
    """시행일 이전 공고라도 예규 제238호를 인용하면 신판 키를 냅니다."""
    verdict = _judge(
        [
            _daegu(
                "1",
                "단순노무용역",
                "(대구광역시 예규 제238호, 2026. 5. 11. 시행)",
            )
        ],
        notice_date=date(2025, 12, 15),
    )

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, DAEGU_SIMPLE_NEW)


def test_daegu_old_period_reads_old_waste_key() -> None:
    """구판 폐기물 별표 4 는 같은 판본의 폐기물 키로 읽습니다."""
    verdict = _judge([_daegu("4", "폐기물처리용역")], notice_date=date(2025, 12, 15))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, DAEGU_WASTE_OLD)


def test_daegu_no_notice_date_keeps_latest() -> None:
    """공고일이 없으면 종전처럼 최신판 키를 유지합니다."""
    verdict = _judge([_daegu("1", "단순노무용역")])

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, DAEGU_SIMPLE_NEW)


def test_daejeon_old_period_reads_old_waste_key() -> None:
    """2026-01-01 이전 공고는 2024-01-20 판 폐기물 키를 냅니다."""
    verdict = _judge([_daejeon("1-3", "폐기물처리용역")], notice_date=date(2025, 6, 1))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, DAEJEON_WASTE_OLD)


def test_daejeon_old_citation_selects_old_edition() -> None:
    """시행일 이후 공고라도 공고 제2024-2호를 인용하면 구판 키를 냅니다."""
    verdict = _judge(
        [
            _daejeon(
                "1-3",
                "폐기물처리용역",
                "(대전광역시 공고 제2024-2호, 2024. 1. 20. 시행)",
            )
        ],
        notice_date=date(2026, 3, 1),
    )

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, DAEJEON_WASTE_OLD)


def test_daejeon_new_period_reads_new_waste_key() -> None:
    """시행일 이후 공고는 신판 폐기물 키를 냅니다."""
    verdict = _judge([_daejeon("1-3", "폐기물처리용역")], notice_date=date(2026, 2, 1))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, DAEJEON_WASTE_NEW)


def test_daejeon_new_citation_selects_new_edition() -> None:
    """시행일 이전 공고라도 공고 제2025-9528호를 인용하면 신판 키를 냅니다."""
    verdict = _judge(
        [
            _daejeon(
                "1-3",
                "폐기물처리용역",
                "(대전광역시 공고 제2025-9528호, 2026. 1. 1. 시행)",
            )
        ],
        notice_date=date(2025, 6, 1),
    )

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, DAEJEON_WASTE_NEW)


def test_daejeon_no_notice_date_keeps_latest() -> None:
    """공고일이 없으면 종전처럼 최신판 키를 유지합니다."""
    verdict = _judge([_daejeon("1-3", "폐기물처리용역")])

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, DAEJEON_WASTE_NEW)


def test_chungnam_old_period_reads_old_facility_key() -> None:
    """2026-07-13 이전 공고는 2020-02-01 판 시설분야 키를 냅니다."""
    verdict = _judge([_chungnam("1", "시설분야용역")], notice_date=date(2025, 12, 15))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, CHUNGNAM_FACILITY_OLD)


def test_chungnam_old_citation_selects_old_edition() -> None:
    """시행일 이후 공고라도 공고 제2019-2047호를 인용하면 구판 키를 냅니다."""
    verdict = _judge(
        [
            _chungnam(
                "1",
                "시설분야용역",
                "(충청남도 공고 제2019-2047호, 2020. 2. 1. 시행)",
            )
        ],
        notice_date=date(2026, 9, 1),
    )

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, CHUNGNAM_FACILITY_OLD)


def test_chungnam_new_period_reads_new_facility_key() -> None:
    """시행일 이후 공고는 신판 시설분야 키를 냅니다."""
    verdict = _judge([_chungnam("1", "시설분야용역")], notice_date=date(2026, 8, 1))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, CHUNGNAM_FACILITY_NEW)


def test_chungnam_new_citation_selects_new_edition() -> None:
    """시행일 이전 공고라도 공고 제2026-1235호를 인용하면 신판 키를 냅니다."""
    verdict = _judge(
        [
            _chungnam(
                "1",
                "시설분야용역",
                "(충청남도 공고 제2026-1235호, 2026. 7. 13. 시행)",
            )
        ],
        notice_date=date(2025, 12, 15),
    )

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, CHUNGNAM_FACILITY_NEW)


def test_chungnam_old_period_reads_old_waste_key() -> None:
    """구판 폐기물 별표 3 은 같은 판본의 폐기물 키로 읽습니다."""
    verdict = _judge([_chungnam("3", "폐기물처리용역")], notice_date=date(2025, 12, 15))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, CHUNGNAM_WASTE_OLD)


def test_chungnam_old_period_clears_new_only_service_key() -> None:
    """구판에 없는 정보통신용역은 다른 판 키를 붙이지 않고 키를 비웁니다."""
    verdict = _judge([_chungnam("2", "정보통신용역")], notice_date=date(2025, 12, 15))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, None)


def test_chungnam_no_notice_date_keeps_latest() -> None:
    """공고일이 없으면 종전처럼 최신판 키를 유지합니다."""
    verdict = _judge([_chungnam("1", "시설분야용역")])

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, CHUNGNAM_FACILITY_NEW)
