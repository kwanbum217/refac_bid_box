"""R8-B1 저가 어형 안전 확장 시험.

조사 문서 6.1절 표 11 이 현재 qualification 반례 0건으로 확인한 좁은 어형 다섯
개만 보류(undetermined) 문서에서 not_qualification 으로 회복하는지 확인합니다.
문서 어디든 적격심사 계열 어구가 있으면 적용하지 않고, '예정가격 이하 최저가'
단독이나 '제한적 최저가' 단독처럼 넓은 어형은 R8-B1 이 잡지 않습니다. 넓은
어형은 r13 조건부 규칙이 별도 가드와 심사 예외로 처리합니다. 새 심볼은 기준
코드에서 수집 오류가 나지 않도록 시험 함수 안에서 import 합니다.
"""

from __future__ import annotations

import re

import pytest

SAFE_RULE = "R8-B1_low_price_safe"


def _judge(*segments: tuple[str, str, str]):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts([TextSegment(*segment) for segment in segments])


def test_rule_version_is_r11() -> None:
    from src.app.services.method_reclass_rules import RULE_VERSION

    assert re.fullmatch(r"r\d+-\d{8}", RULE_VERSION)


@pytest.mark.parametrize(
    ("text", "needle"),
    [
        (
            "가. 낙찰자 결정은 예정가격 이하 낙찰 하한율(88%) 이상 투찰자중 "
            "직상위자를 낙찰자로 결정합니다.",
            "직상위자",
        ),
        (
            "2. 입찰 및 낙찰업체 선정: 경쟁입찰 o 예정가격 이하 최저가 제시업체 선정",
            "제시업체",
        ),
        ("2. 입찰방법: 일반경쟁, 총액-최저가, 전자입찰", "총액-최저가"),
        (
            "가. 낙찰자 결정 근거: 최저입찰대상자를 낙찰자로 선정",
            "최저입찰대상자",
        ),
        (
            "나) 정량적 평가 시 점수가 동일한 경우에는 최저가 공사비 업체로 선정",
            "최저가 공사비",
        ),
    ],
)
def test_safe_low_price_forms_recover_undetermined(text: str, needle: str) -> None:
    verdict = _judge(("입찰공고문.pdf", "쪽 1", text))

    assert verdict.verdict == "not_qualification"
    assert verdict.rule_id == SAFE_RULE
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
        ("입찰공고문.pdf", "쪽 1", "최저입찰대상자를 낙찰자로 선정"),
        ("입찰공고문.pdf", "쪽 2", context),
    )

    assert verdict.rule_id != SAFE_RULE


def test_broad_low_price_form_is_conditional_recovery() -> None:
    verdict = _judge(("입찰공고문.pdf", "쪽 1", "입찰방법: 예정가격 이하 최저가"))

    # '예정가격 이하 최저가' 단독은 R8-B1 어형이 아니지만, r13 조건부 규칙이
    # 적격심사 계열 어구가 없는 보류 문서로 회복합니다.
    assert verdict.rule_id != SAFE_RULE
    assert verdict.rule_id == "R13-1_low_price_conditional"
    assert verdict.verdict == "not_qualification"


def test_broad_lowest_offer_clause_keeps_existing_rule() -> None:
    verdict = _judge(("입찰공고문.pdf", "쪽 1", "낙찰자 결정은 예정가격 이하 최저가로 입찰한 자"))

    assert verdict.verdict == "not_qualification"
    assert verdict.rule_id == "R7-1_low_price"


def test_limited_lowest_is_only_existing_r7_rule() -> None:
    verdict = _judge(("입찰공고문.pdf", "쪽 1", "라. 낙찰방법: 제한적 최저가"))

    assert verdict.verdict == "not_qualification"
    assert verdict.rule_id == "R7-1_low_price"
