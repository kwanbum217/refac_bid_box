"""판정 규칙 빌더 2026-12-05 승인 후보 검증 시험.

R-21 승인 후보 두 문구를 r15 규칙 표에 반영하고, 적용 가능성과 부작용 회귀를 확인한다.
"""

from __future__ import annotations

from src.app.services.judge.plugins.method_reclass import TextSegment
from src.app.services.method_reclass_rules import (
    RULE_VERSION,
    VERDICT_NOT_QUALIFICATION,
    VERDICT_QUALIFICATION,
    judge_notice_texts,
)


def _segments(
    text: str, file_name: str = "공고문.pdf", location: str = "문단 1"
) -> list[TextSegment]:
    return [TextSegment(file_name=file_name, location=location, text=text)]


def test_r15_negative_performance_eval_omitted_matches() -> None:
    """별도의 이행능력 평가는 실시하지 않습니다 → not_qualification."""
    text = "본 입찰은 별도의 이행능력 평가는 실시하지 않습니다."
    verdict = judge_notice_texts(_segments(text))
    assert verdict.verdict == VERDICT_NOT_QUALIFICATION
    assert verdict.rule_id == "negative_performance_eval_omitted"
    assert verdict.reason == "explicit_negation"
    assert "이행능력 평가는 실시하지 않습니다" in (verdict.quote or "")


def test_r15_negative_performance_eval_omitted_priority_over_qualification() -> None:
    """명시 부정 문구는 적격심사 양성 문구보다 우선한다(설계 5.5절 2번)."""
    text = "적격심사 종합평점 95점 이상인 자를 낙찰자로 결정합니다. 별도의 이행능력 평가는 실시하지 않습니다."
    verdict = judge_notice_texts(_segments(text))
    # 명시 부정(N1 계열)이 양성(P1 계열)보다 우선하여 not_qualification 판정
    assert verdict.verdict == VERDICT_NOT_QUALIFICATION
    assert verdict.rule_id == "negative_performance_eval_omitted"


def test_r15_positive_qualification_lowest_price_priority_negotiation_matches() -> None:
    """(적격심사)최저가 업체 우선협상 → qualification."""
    text = "낙찰자 결정 방법: (적격심사)최저가 업체 우선협상"
    verdict = judge_notice_texts(_segments(text))
    assert verdict.verdict == VERDICT_QUALIFICATION
    assert verdict.rule_id == "positive_qualification_lowest_price_priority_negotiation"
    assert verdict.reason == "qualification_decision"
    assert "(적격심사)최저가 업체 우선협상" in (verdict.quote or "")


def test_r15_positive_qualification_lowest_price_priority_negotiation_no_false_positive() -> None:
    """적격심사 없는 '최저가 업체 우선협상'만으로는 양성으로 보지 않는다."""
    text = "낙찰자 결정 방법: 최저가 업체 우선협상"
    verdict = judge_notice_texts(_segments(text))
    # 적격심사 접두사 없으면 양성 규칙이 매치되지 않아야 함
    assert (
        verdict.verdict != VERDICT_QUALIFICATION
        or verdict.rule_id != "positive_qualification_lowest_price_priority_negotiation"
    )


def test_r15_rule_version_updated() -> None:
    """규칙 버전이 r15 이후로 갱신되었는지 확인(승격마다 올라간다)."""
    assert int(RULE_VERSION.split("-")[0][1:]) >= 15


def test_r15_new_rules_in_pattern_specs() -> None:
    """새 규칙이 PATTERN_SPECS에 등록되었는지 확인."""
    from src.app.services.judge.plugins.method_reclass import PATTERN_SPECS

    rule_ids = {spec.rule_id for spec in PATTERN_SPECS}
    assert "negative_performance_eval_omitted" in rule_ids
    assert "positive_qualification_lowest_price_priority_negotiation" in rule_ids

    # 새 규칙의 version 이 현재 RULE_VERSION 과 일치하는지 확인
    for spec in PATTERN_SPECS:
        if spec.rule_id in {
            "negative_performance_eval_omitted",
            "positive_qualification_lowest_price_priority_negotiation",
        }:
            assert spec.version == RULE_VERSION


def test_r15_negative_performance_eval_omitted_pattern_exact() -> None:
    """패턴이 공백 제거된 정규화 텍스트에 정확히 매치되는지 확인."""
    from src.app.services.judge.plugins.method_reclass import _normalize

    text = "별도의 이행능력 평가는 실시하지 않습니다."
    normalized = _normalize(text)
    # 공백 제거 후 패턴과 정확히 일치해야 함
    assert "별도의이행능력평가는실시하지않습니다" in normalized.compact


def test_r15_positive_qualification_lowest_price_priority_negotiation_pattern_exact() -> None:
    """패턴이 공백 제거된 정규화 텍스트에 정확히 매치되는지 확인."""
    from src.app.services.judge.plugins.method_reclass import _normalize

    text = "(적격심사)최저가 업체 우선협상"
    normalized = _normalize(text)
    # 공백 제거 후 패턴과 정확히 일치해야 함
    assert "(적격심사)최저가업체우선협상" in normalized.compact


def test_r15_negative_method_selection_highest_score_matches() -> None:
    """최고점수를 받은 자를 공법선정자로 선정한다 → not_qualification."""
    text = "최고점수를 받은 자를 공법선정자로 선정한다."
    verdict = judge_notice_texts(_segments(text))
    assert verdict.verdict == VERDICT_NOT_QUALIFICATION
    assert verdict.rule_id == "negative_method_selection_highest_score"
    assert verdict.reason == "explicit_negation"
    assert "최고점수를 받은 자를 공법선정자로 선정한다" in (verdict.quote or "")


def test_r15_negative_method_selection_highest_score_short_matches() -> None:
    """최고점을 획득한 공법 선정 → not_qualification."""
    text = "낙찰자 결정: 최고점을 획득한 공법 선정"
    verdict = judge_notice_texts(_segments(text))
    assert verdict.verdict == VERDICT_NOT_QUALIFICATION
    assert verdict.rule_id == "negative_method_selection_highest_score_short"
    assert verdict.reason == "explicit_negation"
    assert "최고점을 획득한 공법 선정" in (verdict.quote or "")


def test_r15_negative_price_evaluation_lowest_proposal_matches() -> None:
    """- 가격평가 : 제안 최저가 평가 방식 → not_qualification."""
    text = "- 가격평가 : 제안 최저가 평가 방식"
    verdict = judge_notice_texts(_segments(text))
    assert verdict.verdict == VERDICT_NOT_QUALIFICATION
    assert verdict.rule_id == "negative_price_evaluation_lowest_proposal"
    assert verdict.reason == "explicit_negation"
    assert "가격평가 : 제안 최저가 평가 방식" in (verdict.quote or "")


def test_r15_new_rules_in_pattern_specs_extended() -> None:
    """새 규칙 3개가 PATTERN_SPECS에 등록되었는지 확인."""
    from src.app.services.judge.plugins.method_reclass import PATTERN_SPECS

    rule_ids = {spec.rule_id for spec in PATTERN_SPECS}
    assert "negative_method_selection_highest_score" in rule_ids
    assert "negative_method_selection_highest_score_short" in rule_ids
    assert "negative_price_evaluation_lowest_proposal" in rule_ids

    # 새 규칙의 version 이 현재 RULE_VERSION 과 일치하는지 확인
    for spec in PATTERN_SPECS:
        if spec.rule_id in {
            "negative_method_selection_highest_score",
            "negative_method_selection_highest_score_short",
            "negative_price_evaluation_lowest_proposal",
        }:
            assert spec.version == RULE_VERSION


def test_r15_negative_method_selection_highest_score_pattern_exact() -> None:
    """패턴이 공백 제거된 정규화 텍스트에 정확히 매치되는지 확인."""
    from src.app.services.judge.plugins.method_reclass import _normalize

    text = "최고점수를 받은 자를 공법선정자로 선정한다."
    normalized = _normalize(text)
    # 공백 제거 후 패턴과 정확히 일치해야 함
    assert "최고점수를받은자를공법선정자로선정한다" in normalized.compact


def test_r15_negative_method_selection_highest_score_short_pattern_exact() -> None:
    """패턴이 공백 제거된 정규화 텍스트에 정확히 매치되는지 확인."""
    from src.app.services.judge.plugins.method_reclass import _normalize

    text = "최고점을 획득한 공법 선정"
    normalized = _normalize(text)
    # 공백 제거 후 패턴과 정확히 일치해야 함
    assert "최고점을획득한공법선정" in normalized.compact


def test_r15_negative_price_evaluation_lowest_proposal_pattern_exact() -> None:
    """패턴이 공백 제거된 정규화 텍스트에 정확히 매치되는지 확인."""
    from src.app.services.judge.plugins.method_reclass import _normalize

    text = "- 가격평가 : 제안 최저가 평가 방식"
    normalized = _normalize(text)
    # 공백 제거 후 패턴과 정확히 일치해야 함
    assert "-가격평가:제안최저가평가방식" in normalized.compact


def test_r18_negative_heading_decision_method_is_not_registered() -> None:
    """'낙찰자 결정방법' 절 제목 규칙은 오탐 때문에 등록하지 않는다."""
    from src.app.services.judge.plugins.method_reclass import PATTERN_SPECS

    rule_ids = {spec.rule_id for spec in PATTERN_SPECS}
    assert "negative_heading_decision_method" not in rule_ids


def test_r18_negative_heading_decision_method_heading_alone_not_negation() -> None:
    """.낙찰자결정방법 제목 한 줄은 부정 근거가 아니다."""
    text = "5. 낙찰자 결정방법"
    verdict = judge_notice_texts(_segments(text))
    assert verdict.verdict != VERDICT_NOT_QUALIFICATION
    assert verdict.rule_id != "negative_heading_decision_method"


def test_r18_negative_price_lowest_bidder_under_estimated_matches() -> None:
    """가.낙찰자결정은예정가격(단일예가)이하최저가투찰자로합니다 → not_qualification."""
    text = "가. 낙찰자 결정은 예정가격(단일예가) 이하 최저가 투찰자로 합니다."
    verdict = judge_notice_texts(_segments(text))
    assert verdict.verdict == VERDICT_NOT_QUALIFICATION
    assert verdict.rule_id == "negative_price_lowest_bidder_under_estimated"
    assert verdict.reason == "price_only"
    assert "낙찰자 결정은 예정가격(단일예가) 이하 최저가 투찰자로 합니다" in (verdict.quote or "")


def test_r18_negative_price_lowest_bidder_under_estimated_pattern_exact() -> None:
    """패턴이 공백 제거된 정규화 텍스트에 정확히 매치되는지 확인."""
    from src.app.services.judge.plugins.method_reclass import _normalize

    text = "가. 낙찰자 결정은 예정가격(단일예가) 이하 최저가 투찰자로 합니다."
    normalized = _normalize(text)
    # 공백 제거 후 패턴과 정확히 일치해야 함
    assert "가.낙찰자결정은예정가격(단일예가)이하최저가투찰자로합니다" in normalized.compact


def test_r18_negative_price_lowest_proposer_selected_matches() -> None:
    """가.최저가가격제안사개선정 → not_qualification."""
    text = "가. 최저가 가격 제안사 1개 선정"
    verdict = judge_notice_texts(_segments(text))
    assert verdict.verdict == VERDICT_NOT_QUALIFICATION
    assert verdict.rule_id == "negative_price_lowest_proposer_selected"
    assert verdict.reason == "price_only"
    assert "최저가 가격 제안사 1개 선정" in (verdict.quote or "")


def test_r18_negative_price_lowest_proposer_selected_pattern_exact() -> None:
    """패턴이 공백 제거된 정규화 텍스트에 정확히 매치되는지 확인."""
    from src.app.services.judge.plugins.method_reclass import _normalize

    text = "가. 최저가 가격 제안사 1개 선정"
    normalized = _normalize(text)
    # 공백 제거 후 패턴과 정확히 일치해야 함
    assert "가.최저가가격제안사1개선정" in normalized.compact


def test_r18_new_rules_in_pattern_specs() -> None:
    """후보에서 살린 규칙 2건이 PATTERN_SPECS에 등록되었는지 확인."""
    from src.app.services.judge.plugins.method_reclass import PATTERN_SPECS

    rule_ids = {spec.rule_id for spec in PATTERN_SPECS}
    kept = {
        "negative_price_lowest_bidder_under_estimated",
        "negative_price_lowest_proposer_selected",
    }
    assert kept <= rule_ids

    # 새 규칙의 version 이 현재 RULE_VERSION 과 일치하는지 확인
    for spec in PATTERN_SPECS:
        if spec.rule_id in kept:
            assert spec.version == RULE_VERSION


def test_r18_rule_version_updated() -> None:
    """규칙 버전이 r18로 갱신되었는지 확인."""
    assert int(RULE_VERSION.split("-")[0][1:]) >= 18


def test_r21_positive_method_field_qualification_target_matches() -> None:
    """입찰방법의 적격심사 대상 표기 → qualification."""
    text = "입찰방법 : 총액입찰, 제한경쟁, 적격심사 대상"
    verdict = judge_notice_texts(_segments(text))
    assert verdict.verdict == VERDICT_QUALIFICATION
    assert verdict.rule_id == "positive_method_field_qualification_target"
    assert verdict.reason == "target_declaration"
    assert "입찰방법" in (verdict.quote or "")


def test_r21_positive_method_field_qualification_target_pattern_exact() -> None:
    """패턴이 공백 제거된 정규화 텍스트에 매치되는지 확인."""
    from src.app.services.judge.plugins.method_reclass import _normalize

    text = "입찰방법 : 총액입찰, 제한경쟁, 적격심사 대상"
    normalized = _normalize(text)
    assert "입찰방법:총액입찰,제한경쟁,적격심사대상" in normalized.compact


def test_r21_negative_qualification_non_target_sentence_matches() -> None:
    """적격심사 비대상입니다 → not_qualification."""
    from src.app.services.judge.plugins.method_reclass import PATTERN_SPECS

    text = "적격심사 비대상입니다"
    verdict = judge_notice_texts(_segments(text))
    assert verdict.verdict == VERDICT_NOT_QUALIFICATION
    assert "negative_qualification_non_target_sentence" in {spec.rule_id for spec in PATTERN_SPECS}
    assert verdict.reason == "explicit_negation"
    assert "적격심사 비대상입니다" in (verdict.quote or "")


def test_r21_negative_quantitative_qualitative_evaluation_matches() -> None:
    """정량적·정성적 평가 배점 문구 → not_qualification."""
    text = "정량적 평가(20점)+정성적 평가(80점)"
    verdict = judge_notice_texts(_segments(text))
    assert verdict.verdict == VERDICT_NOT_QUALIFICATION
    assert verdict.rule_id == "negative_quantitative_qualitative_evaluation"
    assert verdict.reason == "negotiation"


def test_r21_quantitative_qualitative_requires_both_score_terms() -> None:
    """한쪽 평가 항목만 있거나 연결 표기가 다르면 후보 규칙을 쓰지 않는다."""
    for text in (
        "정량적 평가(20점)",
        "정성적 평가(80점)",
        "정량적 평가(20점)와 정성적 평가(80점)",
    ):
        verdict = judge_notice_texts(_segments(text))
        assert verdict.rule_id != "negative_quantitative_qualitative_evaluation"


def test_r21_method_field_qualification_target_no_false_positive_for_non_target() -> None:
    """같은 입찰방법 표기라도 비대상이면 양성 규칙이 걸리지 않는다."""
    text = "입찰방법 : 총액입찰, 제한경쟁, 적격심사 비대상입니다"
    verdict = judge_notice_texts(_segments(text))
    assert verdict.verdict == VERDICT_NOT_QUALIFICATION
    assert verdict.rule_id != "positive_method_field_qualification_target"


def test_r21_qualification_target_without_method_field_stays_generic() -> None:
    """입찰방법 표기가 없는 적격심사 대상 문장은 기존 규칙을 유지한다."""
    text = "적격심사 대상입니다"
    verdict = judge_notice_texts(_segments(text))
    assert verdict.verdict == VERDICT_QUALIFICATION
    assert verdict.rule_id == "P2_target_declaration"


def test_r21_new_rules_in_pattern_specs() -> None:
    """승인 후보 3건이 PATTERN_SPECS에 등록되었는지 확인."""
    from src.app.services.judge.plugins.method_reclass import PATTERN_SPECS

    rule_ids = {spec.rule_id for spec in PATTERN_SPECS}
    added = {
        "positive_method_field_qualification_target",
        "negative_qualification_non_target_sentence",
        "negative_quantitative_qualitative_evaluation",
    }
    assert added <= rule_ids
    for spec in PATTERN_SPECS:
        if spec.rule_id in added:
            assert spec.version == RULE_VERSION


def test_r21_rule_version_updated() -> None:
    """규칙 버전이 r20 이후로 단조 증가했는지 확인."""
    assert int(RULE_VERSION.split("-")[0][1:]) >= 21
