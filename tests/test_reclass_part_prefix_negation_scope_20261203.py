"""r10 편·부 번호 접두와 공고 수준 비대상 회귀 시험.

Q-26 리뷰 관찰 1 은 P1_lock_decision_context 의 `(?<!부)` 가 '부적격'뿐 아니라
'제2부' 같은 편·부 번호 표기 뒤의 적격심사까지 막는 위음성을 지적했습니다.
r10 은 숫자 뒤에 붙은 부 번호는 부정 접두로 보지 않습니다.

업체·자 주어 조건문 안의 '비대상'을 문서 수준 부정에서 빼던 조건문 예외는
r10b·r10c 리뷰에서 공고 수준 비대상을 뒤집는 반례가 반복되어 제거했습니다.
공고 수준 '비대상'은 조건절이 앞서 나오더라도 종전처럼 음성입니다.
"""

from __future__ import annotations

import re

import pytest

DECISION_SENTENCE = "적격심사 기준에 따라 종합평점이 85점 이상인 자를 낙찰자로 결정합니다."


def _judge(*segments: tuple[str, str, str]):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts([TextSegment(*segment) for segment in segments])


def test_rule_version_is_r10() -> None:
    from src.app.services.method_reclass_rules import RULE_VERSION

    assert re.fullmatch(r"r\d+-\d{8}", RULE_VERSION)


@pytest.mark.parametrize(
    "line",
    [
        "제2부 적격심사에 따라 낙찰자를 결정한다",
        "제 2 부 적격심사에 따라 낙찰자를 결정한다",
        "2부 적격심사 기준에 따라 낙찰자를 결정한다",
        "제10부 적격심사에 따라 낙찰자를 결정한다",
        "제2부\n적격심사에 따라 낙찰자를 결정한다",
    ],
)
def test_part_number_prefix_keeps_qualification(line: str) -> None:
    """편·부 번호 뒤의 적격심사 결정 문장은 양성으로 남습니다."""
    verdict = _judge(("입찰공고문.pdf", "쪽 1", line))

    assert verdict.verdict == "qualification"
    assert verdict.rule_id == "P1_lock_decision_context"


@pytest.mark.parametrize(
    "line",
    [
        "부적격심사에 따라 낙찰자를 결정한다",
        "부적격 업체는 낙찰자로 결정하지 않습니다",
    ],
)
def test_ineligible_prefix_still_blocks_decision(line: str) -> None:
    """'부적격'은 여전히 적격심사 결정 문장으로 세지 않습니다."""
    verdict = _judge(("입찰공고문.pdf", "쪽 1", line))

    assert verdict.verdict != "qualification"


def test_ineligible_exclusion_stays_negative() -> None:
    """부적격 판정 제외 문장은 종전처럼 음성입니다."""
    verdict = _judge(
        ("입찰공고문.pdf", "쪽 1", "적격심사 결과 부적격 판정을 받은 업체는 낙찰자에서 제외합니다.")
    )

    assert verdict.verdict == "not_qualification"


@pytest.mark.parametrize(
    "line",
    [
        "본 입찰은 적격심사 비대상입니다.",
        "본 용역은 적격심사 대상이 아닙니다.",
        "적격심사 비대상입니다.",
        "제출서류를 비치하지 않은 업체는 적격심사 비대상입니다.",
        "적격심사 비대상 업체는 입찰에 참여할 수 없습니다.",
    ],
)
def test_notice_level_ineligible_stays_negative(line: str) -> None:
    """공고 수준 비대상 표기는 조건문 표현과 무관하게 종전처럼 음성입니다."""
    verdict = _judge(
        ("입찰공고문.pdf", "문단 1", line),
        ("입찰공고문.pdf", "문단 2", DECISION_SENTENCE),
    )

    assert verdict.verdict == "not_qualification"
    assert verdict.rule_id == "N1_explicit_negation"


# q28·q28b·q28c 리뷰 반례. 업체 조건절이 앞서도 뒤의 공고 수준 '비대상'은
# 결정 양성과 함께 있어도 음성으로 남아야 합니다.
CONDITIONAL_PREFIX_NOTICE_LEVEL_NEGATION = [
    "사전등록을 하지 않은 업체는 참가가 제한되며 본 입찰은 적격심사 비대상입니다.",
    "중소기업이 아닌 업체는 참가할 수 없으며 본 공고는 적격심사 비대상입니다.",
    "사전등록을 하지 않은 업체는 참가가 제한되므로 본 입찰은 적격심사 비대상입니다.",
    "제출서류를 비치하지 않은 업체에 한하여 본 입찰은 적격심사 비대상으로 합니다.",
    "사전등록을 하지 않은 업체는 참가가 제한되니 본 입찰은 적격심사 비대상입니다.",
    "사전등록을 하지 않은 업체는 참가를 제한하므로 본 입찰은 적격심사 비대상입니다.",
    "사전등록을 하지 않은 업체는 참가가 제한되므로 본 입찰 공고는 적격심사 비대상입니다.",
    "본 입찰은 사전등록을 하지 않은 업체에 한하여 적격심사 비대상으로 합니다.",
    "사전등록을 하지 않은 업체는 참가가 제한되고 본 공고는 적격심사 비대상입니다.",
    "사전등록을 하지 않은 업체는 참가가 제한되어 해당 용역은 적격심사 비대상입니다.",
]


@pytest.mark.parametrize("line", CONDITIONAL_PREFIX_NOTICE_LEVEL_NEGATION)
def test_conditional_prefix_does_not_absorb_notice_level_negation(line: str) -> None:
    """업체 조건절이 앞서도 공고 수준 비대상은 결정 양성을 이기지 못합니다."""
    verdict = _judge(
        ("입찰공고문.pdf", "문단 1", line),
        ("입찰공고문.pdf", "문단 2", DECISION_SENTENCE),
    )

    assert verdict.verdict == "not_qualification"
    assert verdict.rule_id == "N1_explicit_negation"
