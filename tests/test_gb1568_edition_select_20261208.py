"""경상북도 예규 판본 선택 회귀 시험 (2026-12-08).

경상북도는 예규 제1571호(시행 2026-01-08)가 제1568호(시행 2024-12-12)를 대체하면서
별표 번호가 가리키는 세부유형까지 바뀌었습니다. 1568호를 인용하거나 2026-01-08 이전에
공고된 건이 최신판(1571) 별표 번호로 해석되어 다른 세부유형 키를 받던 문제를 고정합니다.
판본은 공고일로 먼저 정하고, 1568 판이면 1568 별표표(1 일반, 2 단순노무, 3 정보통신,
4 폐기물)로 세부유형을 읽습니다. 1568 별표 3 정보통신은 1568 판 정보통신용역 규칙
(SERVC_LOCAL_GB_20241212_ATTACH_03) 키를 받고, 공고일이 없으면 종전 키를 그대로 둡니다.

새 심볼 import 는 시험 함수 안에서 합니다. 기준 코드에서 수집 오류가 아니라 단언
실패가 되게 하기 위해서입니다.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

GB_1568_GENERAL = "SERVC_LOCAL_GB_20241212_ATTACH_01"
GB_1568_SIMPLE = "SERVC_LOCAL_GB_20241212_ATTACH_02"
GB_1568_INFO_COMM = "SERVC_LOCAL_GB_20241212_ATTACH_03"
GB_1568_WASTE = "SERVC_LOCAL_GB_20241212_ATTACH_05"
GB_1571_SIMPLE = "SERVC_LOCAL_GB_20260108_ATTACH_01"
GB_1571_SW = "SERVC_LOCAL_GB_20260108_ATTACH_02"
GB_1571_WASTE = "SERVC_LOCAL_GB_20260108_ATTACH_03"

CITED_1568 = (
    "나. 낙찰자 결정은 「경상북도 일반용역 등 적격심사 세부기준」"
    "(경상북도 예규 제1568호, 2024.12.12.)을 적용합니다."
)
CITED_1571 = (
    "나. 낙찰자 결정은 「경상북도 일반용역 등 적격심사 세부기준」"
    "(경상북도 예규 제1571호, 2026.1.8.)을 적용합니다."
)


def _annex_sentence(annex: str, service_name: str) -> str:
    return (
        "다. 예정가격 이하로서 낙찰하한율(87.745%) 이상 최저가격으로 입찰한 자 순으로 "
        f"「경상북도 일반용역 등 적격심사 세부기준」[별표 {annex}] {service_name}"
        "(추정가격 5억원 미만)을 적용하여 종합평점이 95점 이상인 자를 낙찰자로 결정합니다."
    )


def _expect_rule_key(verdict, expected: str) -> None:
    """규칙 키를 비교합니다. gitleaks 의 key=value 오탐을 피하려고 변수로 받습니다."""
    assert verdict.rule_key == expected


def _judge(paragraphs: list[str], notice_date: date | None = None):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    segments = [
        TextSegment("입찰공고문.hwp", f"문단 {index}", paragraph)
        for index, paragraph in enumerate(paragraphs)
    ]
    return judge_notice_texts(segments, notice_date=notice_date)


def test_old_edition_simple_labor_reads_1568_annex_two() -> None:
    """1568호 인용 단순노무 공고는 1568 별표 2 키를 냅니다(1571 별표 1 이 아님)."""
    verdict = _judge(
        [CITED_1568, _annex_sentence("2", "단순노무용역 적격심사 세부기준")],
        notice_date=date(2025, 12, 15),
    )

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, GB_1568_SIMPLE)


def test_old_edition_waste_reads_1568_annex_four() -> None:
    """1568호 인용 폐기물 공고는 1568 별표 4(저장 키 접미 05) 키를 냅니다."""
    verdict = _judge(
        [CITED_1568, _annex_sentence("4", "폐기물처리(수집·운반, 처리)용역 적격심사 세부기준")],
        notice_date=date(2025, 12, 31),
    )

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, GB_1568_WASTE)


def test_old_edition_general_reads_1568_annex_one() -> None:
    """1568호 인용 일반용역 공고는 1568 별표 1 키를 냅니다(1571 별표 4 가 아님)."""
    verdict = _judge(
        [CITED_1568, _annex_sentence("1", "일반용역 적격심사 세부기준")],
        notice_date=date(2025, 12, 8),
    )

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, GB_1568_GENERAL)


def test_no_citation_before_effective_date_selects_old_edition() -> None:
    """예규 번호가 없어도 공고일이 2026-01-08 이전이면 1568 판으로 읽습니다."""
    verdict = _judge(
        [_annex_sentence("1", "일반용역 적격심사 세부기준")],
        notice_date=date(2025, 12, 15),
    )

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, GB_1568_GENERAL)


def test_after_effective_date_selects_current_edition() -> None:
    """공고일이 2026-01-08 이후면 1571 별표 번호로 세부유형을 읽습니다."""
    verdict = _judge(
        [_annex_sentence("1", "단순노무용역 적격심사 세부기준")],
        notice_date=date(2026, 2, 10),
    )

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, GB_1571_SIMPLE)


def test_old_citation_after_effective_date_keeps_current_key() -> None:
    """시행일 이후 공고는 구판 번호를 인용해도 현행 판 키를 유지합니다."""
    verdict = _judge(
        [CITED_1568, _annex_sentence("4", "폐기물처리(수집·운반, 처리)용역 적격심사 세부기준")],
        notice_date=date(2026, 1, 26),
    )

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, GB_1571_WASTE)


def test_current_citation_before_effective_date_selects_current_edition() -> None:
    """제1571호를 인용하면 공고일과 무관하게 현행 판으로 봅니다."""
    verdict = _judge(
        [CITED_1571, _annex_sentence("1", "단순노무용역 적격심사 세부기준")],
        notice_date=date(2025, 12, 15),
    )

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, GB_1571_SIMPLE)


def test_no_notice_date_keeps_previous_key() -> None:
    """공고일이 없으면 판본을 확정하지 않고 종전 키를 그대로 둡니다."""
    verdict = _judge([_annex_sentence("1", "단순노무용역 적격심사 세부기준")])

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, GB_1571_SIMPLE)


def test_old_edition_info_comm_reads_1568_annex_three() -> None:
    """1568 별표 3 정보통신은 1568 판 정보통신용역 규칙 키를 냅니다."""
    verdict = _judge(
        [CITED_1568, _annex_sentence("3", "정보통신용역 적격심사 세부기준")],
        notice_date=date(2025, 12, 8),
    )

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, GB_1568_INFO_COMM)


def test_info_comm_sentence_after_effective_date_keeps_current_key() -> None:
    """같은 정보통신 문장이라도 2026-02 공고는 1571 판 키를 유지합니다.

    1571 판 별표 3 은 폐기물이라 정보통신 표지와 맞지 않으므로, 문장의 별표 번호로
    1568 판 키를 대신 붙이지 않습니다.
    """
    verdict = _judge(
        [CITED_1568, _annex_sentence("3", "정보통신용역 적격심사 세부기준")],
        notice_date=date(2026, 2, 10),
    )

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, GB_1571_SW)


def test_info_comm_rule_bands_and_threshold_match_source() -> None:
    """1568 별표 3 정보통신 규칙의 배점·산식·통과점수·하한율이 원문과 같습니다."""
    from src.app.services.evaluation_rules import LOCAL_RULES, resolve_score_params

    rules = [item for item in LOCAL_RULES if item.rule_id == GB_1568_INFO_COMM]
    assert rules, GB_1568_INFO_COMM
    rule = rules[0]

    assert rule.service_type == "SW"
    assert rule.effective_date == "2024-12-12"
    assert rule.superseded_date == "2026-01-08"
    assert rule.lwlt_rate == Decimal("84.995")

    under = resolve_score_params(rule, Decimal("300000000"), None, None)
    assert under.max_price_score == Decimal("80")
    assert under.multiplier == Decimal("4")
    assert under.base_rate == Decimal("0.88")
    assert under.pass_threshold == Decimal("88")

    over = resolve_score_params(rule, Decimal("600000000"), None, None)
    assert over.max_price_score == Decimal("60")
    assert over.multiplier == Decimal("4")
    assert over.pass_threshold == Decimal("88")


def test_engine_adapter_passes_notice_date() -> None:
    """판정 엔진 어댑터도 같은 공고일을 받아 같은 판본 키를 냅니다."""
    from src.app.services.method_reclass_rules import (
        TextSegment,
        judge_notice_texts_engine,
        reclass_verdict_from_engine,
    )

    segments = [
        TextSegment("입찰공고문.hwp", "문단 1", CITED_1568),
        TextSegment(
            "입찰공고문.hwp", "문단 2", _annex_sentence("2", "단순노무용역 적격심사 세부기준")
        ),
    ]
    verdict = reclass_verdict_from_engine(
        judge_notice_texts_engine(segments, notice_date=date(2025, 12, 15))
    )

    _expect_rule_key(verdict, GB_1568_SIMPLE)
