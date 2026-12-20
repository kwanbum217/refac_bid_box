from datetime import date

import pytest

from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts


def _judge(segments, *, notice_date=date(2026, 11, 20)):
    return judge_notice_texts(segments, notice_date=notice_date)


def _seg(file_name: str, location: str, text: str) -> TextSegment:
    return TextSegment(file_name=file_name, location=location, text=text)


@pytest.mark.parametrize(
    "clause",
    [
        "협상에의한계약 또는 2단계경쟁입찰(규격가격동시입찰 포함)에서 공동계약으로 입찰에 참여하는 경우 공동수급협정서를 입찰공고서에 명시한 제출방법으로 제출기한 내에 제출하지 않고 제안서를 공동계약 내용으로 작성하여 제출한 입찰은 무효입찰임을 알려드리오니 주의하시기 바랍니다.",
        "(계약예규) 협상에 의한 계약체결기준",
    ],
)
def test_negotiation_boilerplate_does_not_beat_qualification_citation(clause):
    verdict = _judge(
        [
            _seg(
                "입찰공고서.hwp",
                "문단 1",
                "4. 낙찰자 결정방법\n"
                "가. 적격심사 통과점수 85점 이상인 자를 낙찰자로 결정합니다.\n"
                "나. 낙찰하한율은 87.995%이며 조달청 일반용역 적격심사 세부기준 "
                "제5조 제1항 제2호(별표2 : 추정가격 5억원이상의 시설분야 용역)를 적용합니다.\n"
                + clause,
            ),
        ]
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == "SERVC_QUAL_POST_20260526_ATTACH_01"


def test_auto_draw_paragraph_does_not_beat_annex_citation():
    verdict = _judge(
        [
            _seg(
                "공고문.hwp",
                "표 1 셀 318",
                "가. 적격심사 통과점수 85점 이상인 자를 낙찰자로 결정합니다.\n"
                "나. 평가기준 : 조달청 일반용역 적격심사 세부기준 "
                "제5조 제1항 제2호(별표2 : 추정가격 5억원이상의 시설분야 용역)를 적용합니다.\n"
                "다. 협상에의한계약 또는 2단계경쟁입찰(규격가격동시입찰 포함)에서 공동계약으로 "
                "입찰에 참여하는 경우 공동수급협정서를 제출기한 내에 제출하지 않은 입찰은 "
                "무효입찰입니다.\n"
                "라. 이 입찰에서 동일가격 입찰에 대해 추첨에 의하여 낙찰자를 결정하는 경우 "
                "국가종합전자조달시스템 전자입찰특별유의서 제15조에 따라 전자조달시스템을 "
                "통해 자동으로 추첨하는 방식을 사용하여 최종 낙찰자를 선정합니다.",
            ),
        ]
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_key == "SERVC_QUAL_POST_20260526_ATTACH_01"


def test_r7_other_method_does_not_confirm_when_notice_cites_annex():
    verdict = _judge(
        [
            _seg(
                "공고문.hwp",
                "문단 1",
                "적격심사 세부기준: 조달청 일반용역 적격심사 세부기준 [별표 2] 시설분야용역",
            ),
            _seg("공고문.hwp", "문단 2", "○ (계약예규) 협상에 의한 계약체결기준"),
        ]
    )

    assert verdict.verdict == "undetermined"
    assert verdict.reason == "standard_name_only"
    assert verdict.rule_id != "R7-2_other_method"
    assert verdict.rule_key == "SERVC_QUAL_POST_20260526_ATTACH_01"


def test_submission_boilerplate_does_not_beat_annex_designation_citation():
    verdict = _judge(
        [
            _seg(
                "공고문.hwp",
                "문단 1",
                "나. 본 용역은 낙찰하한율(87.995%) 이상으로 입찰한 자 중 "
                "최저가격으로 입찰한 자 순서에 따라 적격심사를 실시하여 기준점수(85점)를 "
                "통과한 자를 계약상대자로 결정합니다.\n"
                "바. 적격심사 평가기준: 조달청 일반용역 적격심사 세부기준 [별표2] 시설분야용역",
            ),
            _seg(
                "공고문.hwp",
                "문단 2",
                "라. 적격심사서류를 기한 내 제출하지 않은 업체는 낙찰대상에서 제외됩니다.",
            ),
            _seg(
                "계약일반조건.pdf",
                "쪽 1",
                "적격심사 결과에 이의가 있는 자는 7일 이내에 이의를 제기할 수 있습니다.",
            ),
        ]
    )

    assert verdict.verdict != "not_qualification"
    assert verdict.rule_id not in {
        "N4_submission_clause",
        "negative_boilerplate_documents",
        "negative_boilerplate_contract",
    }
    assert verdict.rule_key == "SERVC_QUAL_POST_20260526_ATTACH_01"


def test_2026_606_edition_is_citation_and_boilerplate_does_not_beat_it():
    verdict = _judge(
        [
            _seg(
                "공고문.hwp",
                "문단 18",
                "∙ 적격심사 세부기준\n"
                "- 평가기준 : 조달청일반용역적격심사세부기준(조달청공고 제2026-606호, 2026.12.4) "
                "제5조 제1항 제2호(별표2 : 추정가격 5억원이상의 시설분야 용역)를 적용",
            ),
            _seg(
                "공고문.hwp",
                "문단 20",
                "- 적격심사 대상은 나라장터(G2B)로 통보하며, 대상 업체는 통보를 받은 날로부터 "
                "3일 이내 적격심사서류를 우리 원에 제출하여야 하며, 기한내에 제출하지 않은 업체는 "
                "낙찰대상에서 제외됩니다.",
            ),
        ]
    )

    assert verdict.verdict == "undetermined"
    assert verdict.reason == "standard_name_only"
    assert verdict.rule_id == "D1_standard_only"
    assert "2026-606" in (verdict.quote or "")
    assert verdict.rule_key == "SERVC_QUAL_POST_20260526_ATTACH_01"


def test_split_criteria_paragraph_and_submission_clause_keeps_standard_citation():
    verdict = _judge(
        [
            _seg(
                "입찰공고문.hwp",
                "문단 34",
                "○ 적격심사 세부기준 : 조달청 일반용역 적격심사 세부기준 제5조 제1항 제2호",
            ),
            _seg(
                "입찰공고문.hwp",
                "문단 35",
                "- 평가기준 : [별표 2] 시설분야용역 추정가격 5억원미만(종합평점 85점 이상)",
            ),
            _seg(
                "입찰공고문.hwp",
                "문단 37",
                "1. 적격심사신청서 1부(별지 제1호 서식) 2. 적격심사 자기평가 및 심사표 1부",
            ),
        ]
    )

    assert verdict.verdict == "undetermined"
    assert verdict.reason == "standard_name_only"
    assert verdict.rule_key == "SERVC_QUAL_POST_20260526_ATTACH_01"


def test_task_spec_negotiation_yields_to_notice_criteria_citation():
    verdict = _judge(
        [
            _seg(
                "붙임 1. 입찰공고문.pdf",
                "쪽 3",
                "4. 낙찰자 결정방법과 적격심사기준\n"
                "나. 낙찰자 결정은 입찰자중 예정가격이하로서 낙찰하한율(87.745%)이상 최저가격으로 "
                "입찰한자 순으로 대구광역시 일반용역 적격심사 세부기준(예규 제223호) 별표1의 "
                "추정가격 2억원 미만에 따라 심사하여 낙찰자를 결정합니다.",
            ),
            _seg(
                "붙임 2. 과업지시서.pdf",
                "쪽 3",
                "❍ 계약방식 : 제한경쟁입찰(협상에 의한 계약), 적격심사낙찰제",
            ),
        ]
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_id != "D5_mixed_system"
    assert verdict.standard_name == "기관 적격심사 세부기준"
    assert verdict.rule_key == "SERVC_INST_KAOIF_20261111_DAEGU223_SIMPLE_LABOR"


def test_true_negotiation_and_lowest_price_stay_negative():
    negotiation = _judge(
        [
            _seg(
                "공고문.hwp",
                "문단 1",
                "○ 협상에 의한 계약 : 제안서 기술능력평가 70점 이상인 자를 협상적격자로 "
                "선정한 후 협상에 의하여 낙찰자를 결정합니다.",
            )
        ]
    )

    assert negotiation.verdict == "not_qualification"
    assert negotiation.reason == "negotiation"

    lowest = _judge(
        [
            _seg(
                "공고문.hwp",
                "문단 1",
                "○ 낙찰자 결정방법: 예정가격 이하로서 최저가격으로 입찰한 자를 낙찰자로 결정합니다.",
            )
        ]
    )

    assert lowest.verdict == "not_qualification"
    assert lowest.reason == "price_only"
