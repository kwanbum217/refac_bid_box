"""판정 규칙 r18 후보 수정 시험(2026-12-16).

r18 후보가 넣은 ``negative_heading_decision_method`` 는 '낙찰자 결정방법' 절 제목만으로
부정 결론을 내 다른 판정을 덮었습니다. 제목 규칙을 빼고, 후보가 겨냥한 공고의 부정
판정은 남은 문장 규칙(``negative_price_only``·``N1_explicit_negation``)과 후보의 좁은
문장 규칙 두 건이 그대로 낸다는 것을 확인합니다.
"""

from __future__ import annotations

from src.app.services.judge.plugins.method_reclass import TextSegment
from src.app.services.method_reclass_rules import (
    RULE_VERSION,
    VERDICT_NOT_QUALIFICATION,
    VERDICT_QUALIFICATION,
    judge_notice_texts,
)

HEADING_RULE_ID = "negative_heading_decision_method"
UNDER_ESTIMATED_RULE_ID = "negative_price_lowest_bidder_under_estimated"
LOWEST_PROPOSER_RULE_ID = "negative_price_lowest_proposer_selected"

HEADING_ONLY = "5. 낙찰자 결정방법"
QUALIFICATION_WITH_HEADING = (
    "3. 낙찰자 결정방법\n적격심사 세부기준에 따라 종합평점 95점 이상인 자를 낙찰자로 결정합니다."
)
TARGET_NOTICE_WITHOUT_ESTIMATED_PRICE = (
    "10. 낙찰자 결정 방법 : 예정가격 이하 최저가 입찰자를 낙찰자로 결정함."
)
TARGET_NOTICE_LOWEST_BIDDER = "가. 낙찰자 결정은 예정가격(단일예가) 이하 최저가 투찰자로 합니다."
TARGET_NOTICE_LOWEST_PROPOSER = "가. 최저가 가격 제안사 1개 선정"


def _segments(
    text: str, file_name: str = "공고문.pdf", location: str = "문단 1"
) -> list[TextSegment]:
    return [TextSegment(file_name=file_name, location=location, text=text)]


def _pattern_rule_ids() -> set[str]:
    from src.app.services.judge.plugins.method_reclass import PATTERN_SPECS

    return {spec.rule_id for spec in PATTERN_SPECS}


def test_rule_version_stays_r18() -> None:
    """후보 버전 r18-20261214 를 유지한다."""
    assert int(RULE_VERSION.split("-")[0][1:]) >= 18


def test_decision_method_heading_rule_is_gone() -> None:
    """'낙찰자 결정방법' 절 제목만으로 부정을 내는 규칙은 남기지 않는다."""
    assert HEADING_RULE_ID not in _pattern_rule_ids()


def test_decision_method_heading_alone_is_not_negation() -> None:
    """제목 한 줄만으로는 부정 결론을 내지 않는다."""
    verdict = judge_notice_texts(_segments(HEADING_ONLY))
    assert verdict.verdict != VERDICT_NOT_QUALIFICATION
    assert verdict.rule_id != HEADING_RULE_ID


def test_qualification_notice_with_heading_keeps_qualification() -> None:
    """절 제목이 있어도 본문이 적격심사면 적격 판정을 유지한다."""
    verdict = judge_notice_texts(_segments(QUALIFICATION_WITH_HEADING))
    assert verdict.verdict == VERDICT_QUALIFICATION
    assert verdict.rule_id != HEADING_RULE_ID


def test_target_notice_without_estimated_price_still_not_qualification() -> None:
    """제목 규칙을 뺀 뒤에도 겨냥 공고(예정가격 이하 최저가)는 부정으로 남는다."""
    verdict = judge_notice_texts(_segments(TARGET_NOTICE_WITHOUT_ESTIMATED_PRICE))
    assert verdict.verdict == VERDICT_NOT_QUALIFICATION


def test_target_notice_lowest_bidder_under_estimated_keeps_rule() -> None:
    """후보의 좁은 문장 규칙이 겨냥 공고를 그대로 부정으로 판정한다."""
    verdict = judge_notice_texts(_segments(TARGET_NOTICE_LOWEST_BIDDER))
    assert verdict.verdict == VERDICT_NOT_QUALIFICATION
    assert verdict.rule_id == UNDER_ESTIMATED_RULE_ID


def test_target_notice_lowest_proposer_selected_keeps_rule() -> None:
    """가격제안사 1개 선정 문구도 좁은 문장 규칙이 부정으로 판정한다."""
    verdict = judge_notice_texts(_segments(TARGET_NOTICE_LOWEST_PROPOSER))
    assert verdict.verdict == VERDICT_NOT_QUALIFICATION
    assert verdict.rule_id == LOWEST_PROPOSER_RULE_ID
