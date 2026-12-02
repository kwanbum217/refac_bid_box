"""정량평가(적격심사) 기준 안내 문구 판정 시험.

새 모듈의 심볼은 시험 함수 안에서 import 합니다. 기준 코드에는 모듈이 없으므로
수집 단계가 아니라 각 시험 본문에서 실패해야 합니다.
"""

from __future__ import annotations

import pytest


def _judge(*segments: tuple[str, str, str]):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts([TextSegment(*segment) for segment in segments])


def test_qualification_positive_examples() -> None:
    examples = (
        "조달청 용역 적격심사 세부기준에 따라 평가한다.",
        "지방자치단체 입찰시 낙찰자 결정기준 [별표 2] 적용",
        "○○공사 (용역) 적격심사 기준에 의한 종합평점",
        "정량평가 배점표에 따라 평가항목별로 배점한다.",
        "적격심사 통과점수는 85점 이상으로 한다.",
    )
    for text in examples:
        verdict = _judge(("입찰공고문.pdf", "쪽 1", text))
        assert verdict.verdict == "qualification", text


def test_qualification_standard_fields() -> None:
    verdict = _judge(
        ("입찰공고문.pdf", "쪽 1", "조달청 일반용역 적격심사 세부기준에 따라 평가한다.")
    )
    assert verdict.verdict == "qualification"
    assert verdict.reason == "standard_citation"
    assert verdict.standard_name == "조달청 일반용역 적격심사 세부기준"
    assert verdict.standard_issuer == "조달청"
    assert verdict.rule_key == "SERVC_QUAL_POST_20260526_ATTACH_01"
    assert verdict.quote is not None
    assert "적격심사" in verdict.quote
    assert verdict.file_name == "입찰공고문.pdf"
    assert verdict.location == "쪽 1"
    assert verdict.rule_version == "r1-20261203"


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


def test_mixed_signals_are_undetermined() -> None:
    verdict = _judge(
        ("입찰공고문.pdf", "쪽 1", "적격심사 세부기준에 따라 종합평점을 평가한다."),
        ("입찰공고문.pdf", "쪽 2", "다만 협상에 의한 계약으로 제안서 평가를 병행한다."),
    )
    assert verdict.verdict == "undetermined"
    assert verdict.reason == "conflict"


def test_vague_mention_is_undetermined() -> None:
    verdict = _judge(("입찰공고문.pdf", "쪽 1", "적격심사 대상 여부는 추후 공지한다."))
    assert verdict.verdict == "undetermined"
    assert verdict.reason == "vague_mention"


def test_empty_input_is_undetermined() -> None:
    verdict = _judge()
    assert verdict.verdict == "undetermined"
    assert verdict.reason == "no_signal"


def test_normalization_spaced_and_broken_words() -> None:
    spaced = _judge(("입찰공고문.pdf", "쪽 1", "적 격 심 사 기 준 에 의 한 종 합 평 점"))
    assert spaced.verdict == "qualification"

    broken = _judge(("입찰공고문.pdf", "쪽 2", "조달청 용역 적격심\n사 세부기준에 따라 평가"))
    assert broken.verdict == "qualification"
    assert broken.standard_name == "조달청 일반용역 적격심사 세부기준"


def test_normalization_table_variants() -> None:
    for text in (
        "지방자치단체 입찰시 낙찰자 결정기준 [별표 2] 적용",
        "지방자치단체 입찰시 낙찰자 결정기준 별표2 적용",
        "지방자치단체 입찰시 낙찰자 결정기준 <별표 2> 적용",
    ):
        verdict = _judge(("입찰공고문.pdf", "쪽 1", text))
        assert verdict.verdict == "qualification", text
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
        [TextSegment("입찰공고문.pdf", "쪽 1", "당사 자체 적격심사 기준에 의한 종합평점")]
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
