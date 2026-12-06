"""정량평가(적격심사) 기준 안내 문구 판정 시험.

새 모듈의 심볼은 시험 함수 안에서 import 합니다. 기준 코드에는 모듈이 없으므로
수집 단계가 아니라 각 시험 본문에서 실패해야 합니다.
"""

from __future__ import annotations

import re

import pytest


def _judge(*segments: tuple[str, str, str]):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts([TextSegment(*segment) for segment in segments])


def test_rule_version_is_r11() -> None:
    from src.app.services.method_reclass_rules import RULE_VERSION

    assert re.fullmatch(r"r\d+-\d{8}", RULE_VERSION)


@pytest.mark.parametrize(
    ("text", "rule_id"),
    [
        (
            "적격심사 결과 종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
            "P1_screening_composite_score",
        ),
        ("적격심사를 거쳐 낙찰자를 결정합니다.", "P1_lock_decision_context"),
        ("적격심사 통과점수는 85점 이상으로 한다.", "P1_pass_threshold"),
        ("본 입찰은 적격심사 대상 용역입니다.", "P2_target_declaration"),
        ("계약방법 : 적격심사에 의한 계약", "P3_contract_method"),
        (
            "낙찰하한율 88% 이상 최저가 입찰자에 대한 심사결과 "
            "종합평점이 85점 이상이면 낙찰자로 결정함.",
            "P4_lower_limit_screening",
        ),
        (
            "Ⅱ. 점검비용별 적격심사 항목 및 배점기준 사업수행능력 50점, 입찰가격 50점, 합계 100점",
            "P5_score_table",
        ),
        (
            "안전점검 수행기관 지정은 적격심사 결과 종합평점이 가장 높은 입찰자를 지정한다.",
            "P6_designation_screening",
        ),
    ],
)
def test_positive_rules_p1_to_p6(text: str, rule_id: str) -> None:
    verdict = _judge(("입찰공고문.pdf", "쪽 1", text))
    assert verdict.verdict == "qualification", text
    assert verdict.rule_id == rule_id, text


@pytest.mark.parametrize(
    ("text", "rule_id"),
    [
        ("본 용역은 적격심사 비대상입니다.", "N1_explicit_negation"),
        ("소액견적 대상이므로 적격심사는 하지 않습니다.", "N1_explicit_negation"),
        ("2.1. 적격심사 제외대상 용역입니다.", "N1_explicit_negation"),
        (
            "제38조(적격심사관련사항 이행) 계약상대자는 적격심사 당시 "
            "제출한 내용대로 이행하여야 한다.",
            "N2_contract_boilerplate",
        ),
        ("협상에 의한 계약으로 제안서 기술평가와 정량평가를 실시한다.", "N3_negotiation_tech_eval"),
        (
            "적격심사 대상자는 적격심사서류 제출일까지 본점소재지를 두어야 한다.",
            "N4_submission_clause",
        ),
        ("낙찰자가 없는 경우에는 기준에 따라 재공고 입찰을 진행합니다.", "N5_guide_listing"),
        ("계약 완료 후 적격심사 성과평가를 실시한다.", "N6_post_contract_evaluation"),
    ],
)
def test_negative_rules_n1_to_n6(text: str, rule_id: str) -> None:
    verdict = _judge(("입찰공고문.pdf", "쪽 1", text))
    assert verdict.verdict == "not_qualification", text
    assert verdict.rule_id == rule_id, text


def test_n1_negation_beats_weak_mention() -> None:
    verdict = _judge(
        ("입찰공고문.pdf", "쪽 1", "본 입찰은 적격심사 대상이 아닙니다."),
        ("입찰공고문.pdf", "쪽 2", "적격심사 관련 서류는 추후 안내합니다."),
    )
    assert verdict.verdict == "not_qualification"
    assert verdict.reason == "explicit_negation"


def test_d1_standard_name_only_is_undetermined() -> None:
    verdict = _judge(("입찰공고문.pdf", "쪽 1", "조달청 일반용역 적격심사 세부기준에 따른다."))
    assert verdict.verdict == "undetermined"
    assert verdict.reason == "standard_name_only"
    assert verdict.rule_id == "D1_standard_only"
    assert verdict.standard_name == "조달청 일반용역 적격심사 세부기준"
    # 별표를 하나로 확정할 세부유형·별표 근거가 없으므로 rule_key 를 추정하지 않습니다.
    assert verdict.rule_key is None


def test_d2_no_text_is_undetermined() -> None:
    verdict = _judge()
    assert verdict.verdict == "undetermined"
    assert verdict.reason == "no_signal"
    assert verdict.rule_id == "D2_no_signal"


def test_d3_duplicate_paragraph_keeps_notice_copy() -> None:
    sentence = "적격심사 결과 종합평점이 95점 이상인 자를 낙찰자로 결정합니다."
    verdict = _judge(
        ("과업지시서.hwp", "문단 1", sentence),
        ("입찰공고문.pdf", "쪽 1", sentence),
        ("과업지시서.hwp", "문단 2", sentence),
    )
    assert verdict.verdict == "qualification"
    assert verdict.file_name == "입찰공고문.pdf"


def test_d4_strong_subject_negation_wins_over_positive() -> None:
    verdict = _judge(
        ("입찰공고문.pdf", "쪽 1", "본 입찰은 적격심사 비대상입니다."),
        ("입찰공고문.pdf", "쪽 2", "적격심사를 거쳐 낙찰자를 결정합니다."),
    )
    assert verdict.verdict == "not_qualification"
    assert verdict.reason == "explicit_negation"
    assert verdict.rule_id == "N1_explicit_negation"


def test_d5_negotiation_only_is_not_qualification() -> None:
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "협상에 의한 계약으로 제안서 평가를 실시하며 "
            "조달청 일반용역 적격심사 세부기준을 적용한다.",
        )
    )
    assert verdict.verdict == "not_qualification"
    assert verdict.reason == "negotiation"
    assert verdict.rule_id == "N3_negotiation_tech_eval"


def test_d5_positive_and_negotiation_in_same_paragraph_is_undetermined() -> None:
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "협상에 의한 계약으로 제안서 평가를 실시하되 적격심사를 거쳐 낙찰자를 결정합니다.",
        )
    )
    assert verdict.verdict == "undetermined"
    assert verdict.reason == "conflict"
    assert verdict.rule_id == "D5_mixed_system"


def test_n1_paragraph_negation_is_not_qualification() -> None:
    verdict = _judge(("입찰공고문.pdf", "쪽 1", "적격심사는 이번 공고에는 미적용입니다."))
    assert verdict.verdict == "not_qualification"
    assert verdict.reason == "explicit_negation"
    assert verdict.rule_id == "N1_explicit_negation"


def test_n1_paragraph_negation_does_not_override_decision_paragraph() -> None:
    verdict = _judge(
        ("입찰공고문.pdf", "쪽 1", "적격심사서류 제출을 생략합니다."),
        ("입찰공고문.pdf", "쪽 2", "적격심사를 거쳐 낙찰자를 결정합니다."),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_id == "P1_lock_decision_context"


def test_boilerplate_document_is_not_positive_evidence() -> None:
    verdict = _judge(
        ("용역계약일반조건_23.12.29.hwp", "문단 1", "적격심사 통과점수는 85점 이상으로 한다."),
    )
    assert verdict.verdict != "qualification"


def test_standard_fields_are_filled() -> None:
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "조달청 일반용역 적격심사 세부기준에 따라 적격심사를 거쳐 낙찰자를 결정한다.",
        )
    )
    assert verdict.verdict == "qualification"
    assert verdict.standard_name == "조달청 일반용역 적격심사 세부기준"
    assert verdict.standard_issuer == "조달청"
    # 문구만 있고 세부유형·별표 근거가 없으면 rule_key 를 비웁니다(수동 평가 유지).
    assert verdict.rule_key is None
    assert verdict.quote is not None
    assert "적격심사" in verdict.quote
    assert verdict.file_name == "입찰공고문.pdf"
    assert verdict.location == "쪽 1"
    assert verdict.rule_version == _current_rule_version()


def test_boilerplate_mentions_are_not_qualification() -> None:
    examples = (
        "적격심사 결과 부적격 판정을 받은 자는 입찰에 참가할 수 없다.",
        "적격심사 서류 제출 기한은 개찰일부터 3일 이내이다.",
        "계약일반조건 제5조에 따라 적격심사 결과에 이의를 제기할 수 있다.",
        "입찰참가자격을 갖춘 자로서 적격심사 대상에서 제외한다.",
        "적격심사 탈락 시 입찰보증금은 반환한다.",
    )
    for text in examples:
        verdict = _judge(("입찰공고문.pdf", "쪽 1", text))
        assert verdict.verdict == "not_qualification", text
        assert verdict.reason == "boilerplate", text


def test_negotiation_contract_is_not_qualification() -> None:
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 2",
            "협상에 의한 계약으로 기술능력평가 및 제안서 평가 배점표에 따라 협상적격자를 결정한다.",
        )
    )
    assert verdict.verdict == "not_qualification"
    assert verdict.reason == "negotiation"


def test_lowest_price_is_not_qualification() -> None:
    verdict = _judge(("입찰공고문.pdf", "쪽 1", "예정가격 이하 최저가격으로 낙찰자를 결정한다."))
    assert verdict.verdict == "not_qualification"
    assert verdict.reason == "price_only"


def test_positive_decision_wins_over_negotiation_mention() -> None:
    verdict = _judge(
        ("입찰공고문.pdf", "쪽 1", "적격심사 세부기준에 따라 종합평점을 평가한다."),
        ("입찰공고문.pdf", "쪽 2", "다만 협상에 의한 계약으로 제안서 평가를 병행한다."),
        ("입찰공고문.pdf", "쪽 3", "적격심사를 거쳐 낙찰자를 결정합니다."),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_id == "P1_lock_decision_context"


def test_vague_mention_is_undetermined() -> None:
    verdict = _judge(("입찰공고문.pdf", "쪽 1", "적격심사 대상 여부는 추후 공지한다."))
    assert verdict.verdict == "undetermined"
    assert verdict.reason == "vague_mention"


def test_normalization_spaced_and_broken_words() -> None:
    spaced = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "적 격 심 사 하 여 종 합 평 점 이 95점 이 상 인 자 를 낙 찰 자 로 결 정 한 다.",
        )
    )
    assert spaced.verdict == "qualification"

    broken = _judge(("입찰공고문.pdf", "쪽 2", "조달청 용역 적격심\n사 세부기준에 따라 평가"))
    assert broken.verdict == "undetermined"
    assert broken.standard_name == "조달청 일반용역 적격심사 세부기준"


def test_normalization_table_variants() -> None:
    for text in (
        "지방자치단체 입찰시 낙찰자 결정기준 [별표 2] 적용",
        "지방자치단체 입찰시 낙찰자 결정기준 별표2 적용",
        "지방자치단체 입찰시 낙찰자 결정기준 <별표 2> 적용",
    ):
        verdict = _judge(("입찰공고문.pdf", "쪽 1", text))
        assert verdict.verdict == "undetermined", text
        assert verdict.reason == "standard_name_only", text
        assert verdict.standard_ref == "별표 2", text


def test_pass_score_extraction() -> None:
    verdict = _judge(("입찰공고문.pdf", "쪽 1", "적격심사 통과점수는 85점 이상으로 한다."))
    assert verdict.pass_score == 85
    assert verdict.reason == "pass_threshold"


def test_notice_file_quote_wins_over_task_file() -> None:
    verdict = _judge(
        ("과업지시서.hwp", "문단 3", "적격심사 통과점수는 85점 이상으로 한다."),
        ("입찰공고문.pdf", "쪽 1", "적격심사 통과점수는 90점 이상으로 한다."),
    )
    assert verdict.verdict == "qualification"
    assert verdict.file_name == "입찰공고문.pdf"
    assert verdict.pass_score == 90


def test_rule_key_mapping_matches_registry() -> None:
    from src.app.services.evaluation_rules import (
        INSTITUTION_RULES,
        MOIS_TECH_BAND_RULES,
        POST_20260526_RULES,
    )
    from src.app.services.method_reclass_rules import (
        STANDARD_RULES,
        TextSegment,
        judge_notice_texts,
    )

    rules = {
        rule.rule_id: rule
        for rule in (*POST_20260526_RULES, *MOIS_TECH_BAND_RULES, *INSTITUTION_RULES)
    }
    mapped = [rule for rule in STANDARD_RULES if rule.rule_key is not None]
    assert mapped
    for rule in mapped:
        assert rule.rule_key in rules, rule.key
        assert rule.registry_source is not None
        assert rule.registry_source in rules[rule.rule_key].source, rule.key

    unknown = judge_notice_texts(
        [
            TextSegment(
                "입찰공고문.pdf",
                "쪽 1",
                "당사 자체 적격심사 기준에 의한 종합평점이 90점 이상인 자를 낙찰자로 결정한다.",
            )
        ]
    )
    assert unknown.verdict == "qualification"
    assert unknown.rule_key is None


def test_segments_from_extraction_adapter() -> None:
    from src.app.services.attachments.extract import TextUnit
    from src.app.services.method_reclass_rules import (
        judge_notice_texts,
        segments_from_extraction,
    )

    units = (
        TextUnit("page", 1, "적격심사 통과점수는 90점 이상으로 한다."),
        TextUnit("cell", 2, "표 안의 문단", table_index=2, cell_index=3),
    )
    segments = segments_from_extraction("입찰공고문.pdf", units)
    assert len(segments) == 2
    assert segments[0].location == "쪽 1"
    assert segments[1].location == "표 2 셀 3"
    verdict = judge_notice_texts(segments)
    assert verdict.verdict == "qualification"
    assert verdict.pass_score == 90


@pytest.mark.parametrize(
    "text",
    [
        "적격심사 세부기준에 따라 평가한다.",
        "정량평가 배점표",
        "적격심사 통과점수 90점 이상",
    ],
)
def test_pure_function_input_is_not_mutated(text: str) -> None:
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    segments = [TextSegment("입찰공고문.pdf", "쪽 1", text)]
    before = [segment.text for segment in segments]
    judge_notice_texts(segments)
    assert [segment.text for segment in segments] == before


def _current_rule_version() -> str:
    from src.app.services.method_reclass_rules import RULE_VERSION

    return RULE_VERSION
