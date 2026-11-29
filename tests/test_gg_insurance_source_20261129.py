"""경기도 보험용역(별표 1-5) 하한율 출처 표기 근거 시험.

별표 1-5 인쇄본에는 낙찰하한율 열이 없고, 47.995 는 공고문 관행값입니다.
출처 문자열이 그 근거를 밝히는지, 값은 그대로인지 확인합니다.
"""

from decimal import Decimal

RULE_ID = "SERVC_LOCAL_GG_20250808_ATTACH_1_5"


def _rule():
    from src.app.services.evaluation_rules import LOCAL_RULES

    match = next((rule for rule in LOCAL_RULES if rule.rule_id == RULE_ID), None)
    assert match is not None, RULE_ID
    return match


def test_source_states_unprinted_rate_and_notice_practice() -> None:
    source = _rule().source
    assert "미인쇄" in source
    assert "관행값" in source
    assert "R26BK01630778" in source


def test_lwlt_rate_value_is_unchanged() -> None:
    assert _rule().lwlt_rate == Decimal("47.995")
