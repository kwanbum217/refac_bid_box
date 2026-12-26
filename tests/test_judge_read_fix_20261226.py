"""공고문 오판 네 가지(2026-12-26)의 고쳐야 할 문장과 바뀌면 안 되는 반대 예를 시험합니다."""

from __future__ import annotations

from datetime import date

import pytest

from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

PPS_FACILITY_KEY = "SERVC_QUAL_POST_20260526_ATTACH_01"

PPS_REVIEW = (
    "본 용역은 「조달청 일반용역 적격심사 세부기준」(조달청공고 제2025-257, 2025.6.26, 이하 "
    "'세부기준'이라 한다) 제5조제1항제2호 시설분야용역 평가기준(별표2 추정가격 5억원 이상)에 "
    "따라 적격심사 대상업체 중 최저가격으로 입찰한 업체 순으로 계약이행능력을 심사하여 "
    "결정합니다."
)
# 머리글 줄로 읽히는 상용구입니다. 양성 근거가 아니므로 음성 상용구 판정만 남습니다.
BOND_LINE = "※ 입찰보증금 미납부시 입찰은 무효(적격심사, 낙찰자 결정 등에서 제외)"
ULSAN_SENTENCE = (
    "입찰가격을 예정가격으로 나눈 결과 최저낙찰하한율(86.745%)이상 투찰자 중 최저가격으로 "
    "투찰한 자 순으로 울산광역시 일반용역 적격심사 세부기준(울산광역시 공고 제2022-1100호, "
    "2022.7.21.) <별표 1> 3. 추정가격 5억원 미만 2억원 이상인 일반용역 평가기준에 따라 "
    "평가한 결과, 종합 평점이 95점 이상인 자를 낙찰자로 결정합니다."
)
# 기술 업무 용역명이 함께 있으면 문장만으로는 행을 가르지 못해 키가 빠졌습니다.
ULSAN_TITLE = "가. 용 역 명 : 2027년 군청사 기계설비 유지관리 용역"
INCHEON_INTERLEAVED = (
    "라. 적격심사 기준 :「인천광역시 일반용역 적격심사 세부기준」(인천광역시 예규 제484호) "
    "제23조의2 각호에 따른 단순노무용역의 경우에는 기초금액 산정 시 적용된 [별표 1] "
    "4.추정가격이 5억원 미만 2억원 이상인 일반용역의 평가기준에 의하여 보험료에 낙찰률을 "
    "곱한 금액을 기준으로 반영할 수 있습니다. 심사합니다."
)


def _judge(*texts: str, notice_date: date = date(2026, 1, 23)):
    segments = [
        TextSegment(file_name="공고문.pdf", location=f"쪽 {index}", text=text)
        for index, text in enumerate(texts, start=1)
    ]
    return judge_notice_texts(segments, notice_date=notice_date)


def test_bond_boilerplate_does_not_override_contract_capability_review():
    verdict = _judge(PPS_REVIEW, BOND_LINE)

    assert (verdict.verdict, verdict.rule_key) == ("qualification", PPS_FACILITY_KEY)


def test_bond_boilerplate_alone_is_not_an_exclusion():
    verdict = _judge(BOND_LINE)

    assert verdict.verdict != "not_qualification"


@pytest.mark.parametrize(
    "sentence",
    [
        "본 용역은 적격심사 면제 대상입니다.",
        "본 용역은 적격심사를 면제합니다.",
        "이 용역은 적격심사 및 이행능력 평가에서 제외합니다",
    ],
)
def test_real_exemption_stays_negative(sentence):
    assert _judge(sentence).verdict == "not_qualification"


def test_standard_based_contract_capability_review_is_qualification():
    verdict = _judge(
        "낙찰자는 예정가격 이하로서 낙찰하한율 이상 최저가격으로 입찰한 자의 순으로 "
        "「조달청 일반용역 적격심사 세부기준」(조달청 공고 제2026-260호, 2026.5.22.)에서 "
        "정하는 바에 따라 계약이행능력을 심사하여 결정합니다.",
        "적격심사의 배점기준 및 평가기준은 적격심사 세부기준 제5조 제1항 제2호 "
        "([별표2] 추정가격 5억원 이상의 시설분야용역)을 적용합니다.",
        notice_date=date(2026, 6, 10),
    )

    assert (verdict.verdict, verdict.rule_key) == (
        "qualification",
        "SERVC_QUAL_POST_20260526_ATTACH_01",
    )


def test_smpp_capability_review_standard_is_not_read_as_qualification_review():
    verdict = _judge(
        "「중소기업자간 경쟁제품 중 용역에 대한 계약이행능력심사 세부기준」에 따라 "
        "계약이행능력을 심사하여 결정합니다."
    )

    assert verdict.verdict != "qualification"


def test_annex_item_general_service_gets_ulsan_key():
    verdict = _judge(ULSAN_TITLE, ULSAN_SENTENCE, notice_date=date(2026, 12, 15))

    assert (verdict.verdict, verdict.rule_key) == (
        "qualification",
        "SERVC_LOCAL_ULSAN_20220810_ATTACH_01",
    )


def test_annex_item_of_another_service_is_not_read_as_general():
    verdict = _judge(
        ULSAN_TITLE,
        ULSAN_SENTENCE.replace("이상인 일반용역", "이상인 폐기물처리용역"),
        notice_date=date(2026, 12, 15),
    )

    assert verdict.rule_key != "SERVC_LOCAL_ULSAN_20220810_ATTACH_01"


def test_interleaved_insurance_clause_does_not_make_simple_labor():
    verdict = _judge(
        "적격심사를 실시하여 종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
        INCHEON_INTERLEAVED,
        notice_date=date(2026, 12, 15),
    )

    assert (verdict.verdict, verdict.rule_key) == (
        "qualification",
        "SERVC_LOCAL_INCHEON_20241204_ATTACH_01",
    )


def test_stated_simple_labor_annex_item_stays_simple_labor():
    verdict = _judge(
        "「인천광역시 일반용역 적격심사 세부기준」(인천광역시 예규 제484호) [별표 1] "
        "4.추정가격이 5억원 미만 2억원 이상인 단순노무용역 평가기준에 따라 적격심사를 "
        "실시하여 종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
        notice_date=date(2026, 12, 15),
    )

    assert verdict.rule_key == "SERVC_LOCAL_INCHEON_20241204_SIMPLE_LABOR"


def test_annex_item_with_simple_labor_rate_gets_no_general_key():
    verdict = _judge(
        ULSAN_TITLE,
        ULSAN_SENTENCE.replace("86.745", "87.745"),
        notice_date=date(2026, 12, 15),
    )

    assert verdict.rule_key != "SERVC_LOCAL_ULSAN_20220810_ATTACH_01"
