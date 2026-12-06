"""r13 조건부 저가 낙찰 어형 회복 시험.

r11 검수지 6장 표 2 첫 행의 조건부 후보를 보류(undetermined) 문서에만
적용합니다. 저가 낙찰 어형 세 갈래 가운데 하나가 있고 문서에 적격심사 계열
어구가 없으면 아님(not_qualification)으로 회복합니다. 다만 낙찰하한율 이상
최저가격 제출자를 자격 서류 심사 순으로 낙찰자로 정하는 문장은 점수·배점이
없어도 적격심사 공고이므로 심사 예외로 막습니다. 심사 예외는 압축 텍스트에서
공백이 사라지는 점을 고려해 '심사하여'와 '심사를 하여'를 모두 잡습니다. 새
심볼은 기준 코드에서 수집 오류가 나지 않도록 시험 함수 안에서 import 합니다.
"""

from __future__ import annotations

import re

import pytest

CONDITIONAL_RULE = "R13-1_low_price_conditional"


def _judge(*segments: tuple[str, str, str]):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts([TextSegment(*segment) for segment in segments])


def test_rule_version_is_r13() -> None:
    from src.app.services.method_reclass_rules import RULE_VERSION

    assert re.fullmatch(r"r\d+-\d{8}", RULE_VERSION)


@pytest.mark.parametrize(
    ("text", "needle"),
    [
        (
            "2. 입찰방법 및 낙찰방법: 나. 낙찰방법: 예정가격 이하의 최저가를 "
            "입찰한 자를 낙찰자로 결정함.",
            "최저가",
        ),
        (
            "본 입찰은 예정가격의 88% 이상으로 최저가격으로 입찰서를 제출한 자를 "
            "계약상대자로 결정합니다.",
            "최저가격",
        ),
        (
            "3. 낙찰자 결정방법: 최저가격 제출자 순으로 계약상대자를 결정합니다.",
            "최저가격",
        ),
    ],
)
def test_low_price_forms_recover_undetermined(text: str, needle: str) -> None:
    verdict = _judge(("입찰공고문.pdf", "쪽 1", text))

    assert verdict.verdict == "not_qualification"
    assert verdict.rule_id == CONDITIONAL_RULE
    assert verdict.quote is not None
    assert needle in verdict.quote


@pytest.mark.parametrize(
    "context",
    [
        "본 입찰은 적격심사 대상 용역입니다.",
        "5. 적격심사 세부기준",
        "적격심사 결과 종합평점이 85점 이상인 자를 낙찰자로 결정합니다.",
        "낙찰자 결정은 배점 기준에 따릅니다.",
    ],
)
def test_document_guard_blocks_qualification_terms(context: str) -> None:
    verdict = _judge(
        ("입찰공고문.pdf", "쪽 1", "낙찰자 결정: 예정가격 이하 최저가 투찰업체 선정"),
        ("입찰공고문.pdf", "쪽 2", context),
    )

    assert verdict.rule_id != CONDITIONAL_RULE


def test_screening_exception_keeps_undetermined() -> None:
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "낙찰자 결정: 최저가격 제출자 순으로 입찰참가자격(등록증 관련 서류)을 "
            "심사하여 결격사유가 없는 자를 최종낙찰자로 결정합니다.",
        )
    )

    assert verdict.rule_id != CONDITIONAL_RULE
    assert verdict.verdict == "undetermined"


@pytest.mark.parametrize(
    "screening_sentence",
    [
        "입찰자격 심사를 하여 결격사유가 없는 자를 최종낙찰자로 결정합니다.",
        "입찰자격심사하여 결격사유가 없는 자를 최종낙찰자로 결정합니다.",
    ],
    ids=["separated_form", "combined_form"],
)
def test_screening_exception_covers_separated_and_combined_forms(
    screening_sentence: str,
) -> None:
    control = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "3. 낙찰자 결정방법: 최저가격 제출자 순으로 계약상대자를 결정합니다.",
        )
    )
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "낙찰자 결정: 예정가격 이하로 견적금액을 제출한 자 중 최저가격 "
            "제출자로 " + screening_sentence,
        )
    )

    assert control.rule_id == CONDITIONAL_RULE
    assert verdict.rule_id != CONDITIONAL_RULE
    assert verdict.verdict == "undetermined"


def test_screening_exception_keeps_qualification_decision() -> None:
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "본 건의 계약상대자는 낙찰하한율(88%) 이상으로 입찰서를 제출한 자 중 "
            "최저가격 제출자 순에 따라 심사하여 결격사유 및 공고상의 "
            "입찰참가자격을 모두 충족하는 자를 최종낙찰자로 결정함.",
        )
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_id != CONDITIONAL_RULE


def test_confirmed_price_only_document_keeps_existing_rule() -> None:
    verdict = _judge(("입찰공고문.pdf", "쪽 1", "낙찰자 결정은 예정가격 이하 최저가로 입찰한 자"))

    assert verdict.verdict == "not_qualification"
    assert verdict.rule_id == "R7-1_low_price"
