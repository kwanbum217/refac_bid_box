"""조달청 기준을 명시한 청소·경비 공고에 시·도 단순노무 키가 붙던 결함의 회귀 시험."""

from __future__ import annotations

from datetime import date

import pytest

from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

FILE = "청소용역 입찰공고문.hwp"
SEOUL = "SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR"


def _restriction(region: str) -> str:
    return (
        "입찰참가자격: 국가종합전자조달시스템 입찰참가자격을 등록한 자로서 입찰공고일 전일부터 "
        f"적격심사서류 제출일까지 {region}에 주된 영업소가 있는 업체. 청소용역 업종을 신고한 업체."
    )


def _decision(rate: str, standard: str) -> str:
    return (
        f"낙찰자 결정방법: 예정가격 이하로서 낙찰하한율({rate}%) 이상 투찰자 중 최저가 입찰자 순으로 "
        f"{standard} [별표 2] 추정가격 5억원 미만의 시설분야용역 심사기준에 의거 적격심사를 하여 "
        "종합평점 85점 이상인 자를 낙찰자로 결정합니다."
    )


PPS = "조달청 일반용역 적격심사 세부기준(조달청 공고 제2016-51호, 2016.4.26.)"


TITLE = "용역명: 청사 청소 및 경비 용역"


def _judge(texts: list[str], notice_date: date):
    segments = [
        TextSegment(FILE, f"문단 {index}", text) for index, text in enumerate([TITLE, *texts])
    ]
    return judge_notice_texts(segments, notice_date=notice_date)


@pytest.mark.parametrize(
    ("region", "notice_date", "rate", "expected"),
    [
        ("서울특별시", date(2025, 1, 14), "87.995", "SERVC_QUAL_PRE_20230501_ATTACH_01"),
        ("서울특별시", date(2026, 1, 12), "87.995", "SERVC_QUAL_PRE_20250901_ATTACH_01"),
        ("전라북도", date(2026, 12, 16), "89.995", "SERVC_QUAL_POST_20260526_ATTACH_01"),
        ("부산광역시", date(2026, 8, 12), "89.995", "SERVC_QUAL_POST_20260526_ATTACH_01"),
    ],
)
def test_bid_area_restriction_does_not_replace_stated_pps_standard(
    region, notice_date, rate, expected
):
    verdict = _judge([_restriction(region), _decision(rate, PPS)], notice_date)

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == expected


def test_pps_label_before_standard_name_is_a_declaration():
    label = (
        "*적격심사평가기준: 「조달청 일반용역 적격심사 세부기준」 제5조제1항제2호 [별표2] "
        "추정가격 5억원 미만의 시설분야용역"
    )
    rate = (
        "낙찰자 결정방법: 예정가격 이하로서 낙찰하한율(87.995%) 이상 최저가 입찰자 순으로 "
        "적격심사를 하여 종합평점 85점 이상인 자를 낙찰자로 결정합니다."
    )

    verdict = _judge([_restriction("서울특별시"), rate, label], date(2026, 2, 23))

    expected = "SERVC_QUAL_PRE_20250901_ATTACH_01"
    assert verdict.rule_key == expected


@pytest.mark.parametrize(
    "extra",
    [
        "본 용역은 서울특별시 일반용역 적격심사 세부기준을 적용하여 적격심사를 합니다.",
        "서울특별시교육청 일반용역 적격심사 세부기준에 의거 심사합니다.",
    ],
)
def test_cited_local_standard_keeps_local_key(extra):
    verdict = _judge(
        [_restriction("서울특별시"), extra, _decision("87.995", PPS)], date(2026, 1, 12)
    )

    assert verdict.rule_key == SEOUL


def test_pps_name_in_reference_list_does_not_move_key():
    reference = (
        "입찰유의서, 일반용역계약 일반조건, 조달청 일반용역 적격심사 세부기준 등 관련 서류는 "
        "반드시 숙지하시기 바랍니다."
    )
    decision = (
        "낙찰자 결정방법: 예정가격 이하로서 낙찰하한율(87.995%) 이상 최저가 입찰자 순으로 "
        "적격심사를 하여 종합평점 85점 이상인 자를 낙찰자로 결정합니다."
    )

    verdict = _judge([_restriction("서울특별시"), decision, reference], date(2026, 1, 12))

    assert verdict.rule_key == SEOUL


def test_notice_without_standard_name_keeps_previous_result():
    decision = (
        "낙찰자 결정방법: 예정가격 이하로서 낙찰하한율(87.995%) 이상 최저가 입찰자 순으로 "
        "적격심사를 하여 종합평점 85점 이상인 자를 낙찰자로 결정합니다."
    )

    verdict = _judge([_restriction("서울특별시"), decision], date(2026, 1, 12))

    assert verdict.rule_key == SEOUL


def test_printed_rate_outside_edition_keeps_previous_key():
    verdict = _judge([_restriction("서울특별시"), _decision("87.745", PPS)], date(2026, 1, 12))

    assert verdict.rule_key == SEOUL


@pytest.mark.parametrize(
    "citation",
    [
        "본 용역은 서울특별시 일반용역 적격심사 낙찰자 결정 세부기준에 의거 심사합니다.",
        "서울특별시 일반용역 적격심사에 관한 세부기준을 적용합니다.",
        "서울특별시 일반용역(청소.경비) 적격심사 세부기준을 적용합니다.",
    ],
)
def test_variant_local_citation_keeps_local_key(citation):
    verdict = _judge(
        [_restriction("서울특별시"), citation, _decision("87.995", PPS)], date(2026, 1, 12)
    )

    assert verdict.rule_key == SEOUL


@pytest.mark.parametrize(
    "reference",
    [
        "관련 규정: 1) 지방계약법 시행령 2) 조달청 일반용역 적격심사 세부기준 "
        "3) 일반용역계약 일반조건. 적격심사는 [별표 2] 심사기준을 적용합니다.",
        "관련 규정: ① 지방계약법 시행령 ② 조달청 일반용역 적격심사 세부기준 "
        "③ 일반용역계약 일반조건 ④ [별표 2] 서식 적용",
        "관련 규정 1. 지방계약법 시행령 2. 조달청 일반용역 적격심사 세부기준. "
        "심사는 [별표 2]를 적용합니다.",
    ],
)
def test_pps_name_in_numbered_list_does_not_move_key(reference):
    decision = (
        "낙찰자 결정방법: 예정가격 이하로서 낙찰하한율(87.995%) 이상 최저가 입찰자 순으로 "
        "적격심사를 하여 종합평점 85점 이상인 자를 낙찰자로 결정합니다."
    )

    verdict = _judge([_restriction("서울특별시"), decision, reference], date(2026, 1, 12))

    assert verdict.rule_key == SEOUL


def test_numbered_item_that_declares_pps_standard_moves_key():
    declaration = f"7. {_decision('87.995', PPS)}"

    verdict = _judge([_restriction("서울특별시"), declaration], date(2026, 1, 12))

    expected = "SERVC_QUAL_PRE_20250901_ATTACH_01"
    assert verdict.rule_key == expected


def test_other_printed_pass_score_keeps_local_key():
    decision = _decision("87.995", PPS).replace("85점 이상", "95점 이상")

    verdict = _judge([_restriction("서울특별시"), decision], date(2026, 1, 12))

    assert verdict.rule_key == SEOUL
