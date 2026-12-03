"""r10 편·부 번호 접두와 조건문 비대상 범위 시험.

Q-26 리뷰 관찰 1·2 는 r9 판정기의 위음성 두 경로를 지적했습니다. 첫째,
P1_lock_decision_context 의 `(?<!부)` 가 '부적격'뿐 아니라 '제2부' 같은 편·부
번호 표기 뒤의 적격심사까지 막았습니다. 둘째, 업체 조건문 안의 '적격심사
비대상'이 같은 문서의 결정 양성보다 먼저 문서 수준 부정으로 확정됐습니다.

r10 은 숫자 뒤에 붙은 부 번호는 부정 접두로 보지 않고, 업체·자·입찰자 주어의
조건문 안 '비대상'은 같은 문서에 결정 양성이 있을 때만 문서 수준 부정에서
제외합니다. 공고 수준 '비대상'과 '부적격' 문맥은 그대로 둡니다.
"""

from __future__ import annotations

import pytest

CONDITIONAL_PACKAGE = "제출서류를 비치하지 않은 업체는 적격심사 비대상입니다."
DECISION_SENTENCE = "적격심사 기준에 따라 종합평점이 85점 이상인 자를 낙찰자로 결정합니다."


def _judge(*segments: tuple[str, str, str]):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts([TextSegment(*segment) for segment in segments])


def test_rule_version_is_r10() -> None:
    from src.app.services.method_reclass_rules import RULE_VERSION

    assert RULE_VERSION == "r10-20261203"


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


def test_conditional_ineligible_does_not_override_decision_in_same_paragraph() -> None:
    """한 문단 안 업체 조건문 비대상은 같은 문단의 결정 양성을 이기지 않습니다."""
    verdict = _judge(("입찰공고문.pdf", "문단 1", f"{CONDITIONAL_PACKAGE} {DECISION_SENTENCE}"))

    assert verdict.verdict == "qualification"
    assert "종합평점" in (verdict.quote or "")


def test_conditional_ineligible_does_not_override_decision_in_other_paragraph() -> None:
    """다른 문단의 결정 양성도 문서 수준 비대상보다 우선합니다."""
    verdict = _judge(
        ("입찰공고문.pdf", "문단 1", CONDITIONAL_PACKAGE),
        ("입찰공고문.pdf", "문단 2", DECISION_SENTENCE),
    )

    assert verdict.verdict == "qualification"
    assert verdict.location == "문단 2"


def test_conditional_ineligible_alone_stays_negative() -> None:
    """결정 양성이 없는 조건문 비대상은 그대로 음성입니다."""
    verdict = _judge(("입찰공고문.pdf", "문단 1", CONDITIONAL_PACKAGE))

    assert verdict.verdict == "not_qualification"
    assert verdict.rule_id == "N1_explicit_negation"


@pytest.mark.parametrize(
    "line",
    [
        "본 입찰은 적격심사 비대상입니다.",
        "본 용역은 적격심사 대상이 아닙니다.",
        "적격심사 비대상입니다.",
    ],
)
def test_notice_level_ineligible_stays_negative(line: str) -> None:
    """공고 수준 비대상 표기는 종전처럼 음성입니다."""
    verdict = _judge(("입찰공고문.pdf", "쪽 1", line))

    assert verdict.verdict == "not_qualification"


def test_notice_level_ineligible_still_beats_decision_sentence() -> None:
    """공고 수준 비대상은 결정 양성 문장이 있어도 음성입니다."""
    verdict = _judge(
        ("입찰공고문.pdf", "문단 1", "본 입찰은 적격심사 비대상입니다."),
        ("입찰공고문.pdf", "문단 2", DECISION_SENTENCE),
    )

    assert verdict.verdict == "not_qualification"


def test_price_only_decision_does_not_revive_conditional_package() -> None:
    """가격-only 결정은 결정 양성이 아니므로 조건문 비대상이 음성으로 남습니다."""
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "문단 1",
            f"{CONDITIONAL_PACKAGE} 낙찰하한율 88% 이상 최저가로 입찰한 자를 낙찰자로 결정합니다.",
        )
    )

    assert verdict.verdict == "not_qualification"


# r10b: 조건절은 조건 마커 뒤 연결어미·쉼표 앞까지만 봅니다. 같은 문장 앞쪽의
# 무관한 '않은 업체' 조건이 뒤의 공고 수준 비대상 선언을 흡수하면 안 됩니다.
NOTICE_LEVEL_AFTER_CONDITION = (
    "사전등록을 하지 않은 업체는 참가가 제한되며 본 입찰은 적격심사 비대상입니다."
)


@pytest.mark.parametrize(
    "line",
    [
        NOTICE_LEVEL_AFTER_CONDITION,
        "사전등록을 하지 않은 업체는 참가가 제한되고 본 공고는 적격심사 비대상입니다.",
        "사전등록을 하지 않은 업체는 참가가 제한되며, 적격심사 비대상입니다.",
        "사전등록을 하지 않은 업체는 참가가 제한되고, 적격심사 비대상입니다.",
    ],
)
def test_conditional_clause_does_not_absorb_notice_level_negation(line: str) -> None:
    """조건절 뒤 공고 수준 비대상은 결정 양성이 있어도 음성을 유지합니다."""
    verdict = _judge(
        ("입찰공고문.pdf", "문단 1", line),
        ("입찰공고문.pdf", "문단 2", DECISION_SENTENCE),
    )

    assert verdict.verdict == "not_qualification"
    assert verdict.rule_id == "N1_explicit_negation"


def test_notice_level_negation_after_non_marker_condition_stays_negative() -> None:
    """'아닌 업체' 조건 뒤 공고 수준 비대상도 결정 양성을 이기지 못합니다."""
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "문단 1",
            "중소기업이 아닌 업체는 참가할 수 없으며 본 공고는 적격심사 비대상입니다.",
        ),
        ("입찰공고문.pdf", "문단 2", DECISION_SENTENCE),
    )

    assert verdict.verdict == "not_qualification"
    assert verdict.rule_id == "N1_explicit_negation"


# r10c: 연결어미 목록에 없는 종결에서도 부정 어구의 주어가 공고 수준이면
# 앞선 업체 조건절이 그 부정을 흡수하지 못합니다.
NOTICE_LEVEL_AFTER_UNLISTED_CONNECTIVE = (
    "사전등록을 하지 않은 업체는 참가가 제한되므로 본 입찰은 적격심사 비대상입니다."
)


@pytest.mark.parametrize(
    "line",
    [
        NOTICE_LEVEL_AFTER_UNLISTED_CONNECTIVE,
        "제출서류를 비치하지 않은 업체에 한하여 본 입찰은 적격심사 비대상으로 합니다.",
        "사전등록을 하지 않은 업체는 참가가 제한되니 본 입찰은 적격심사 비대상입니다.",
        "사전등록을 하지 않은 업체는 참가가 제한됨을 사유로 하므로 본 입찰은 적격심사 비대상입니다.",
        "사전등록을 하지 않은 업체는 참가가 제한되어 본 입찰은 적격심사 비대상입니다.",
        "사전등록을 하지 않은 업체는 참가 대상이 아니므로 본 입찰은 적격심사 비대상입니다.",
        "사전등록을 하지 않은 업체는 참가가 제한된 관계로 본 입찰은 적격심사 비대상입니다.",
        "사전등록을 하지 않은 업체는 참가를 제한하는 바 본 입찰은 적격심사 비대상입니다.",
    ],
)
def test_notice_level_subject_negation_beats_unlisted_connective(line: str) -> None:
    """부정 어구의 주어가 공고 수준이면 연결어미와 무관하게 음성입니다."""
    verdict = _judge(
        ("입찰공고문.pdf", "문단 1", line),
        ("입찰공고문.pdf", "문단 2", DECISION_SENTENCE),
    )

    assert verdict.verdict == "not_qualification"
    assert verdict.rule_id == "N1_explicit_negation"


@pytest.mark.parametrize(
    "line",
    [
        "본 입찰 공고문을 확인하지 않은 업체는 적격심사 비대상입니다.",
        "현장설명에 참석하지 않은 업체는 적격심사 비대상입니다.",
    ],
)
def test_company_subject_condition_remains_conditional(line: str) -> None:
    """부정 어구의 주어가 업체면 종전처럼 조건문 비대상입니다."""
    verdict = _judge(
        ("입찰공고문.pdf", "문단 1", line),
        ("입찰공고문.pdf", "문단 2", DECISION_SENTENCE),
    )

    assert verdict.verdict == "qualification"
    assert "종합평점" in (verdict.quote or "")
