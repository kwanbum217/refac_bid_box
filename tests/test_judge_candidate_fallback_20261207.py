from __future__ import annotations

from types import SimpleNamespace


def _segments(*texts: str) -> list[SimpleNamespace]:
    return [
        SimpleNamespace(file_name="공고서.hwp", location=f"문단 {i + 1}", text=text)
        for i, text in enumerate(texts)
    ]


def _verdict() -> SimpleNamespace:
    return SimpleNamespace(
        verdict="undetermined", reason="stored_rule_result", rule_id=None, quote=""
    )


def test_hold_without_qualification_mention_gets_award_method_paragraphs() -> None:
    from src.app.services.judge.llm_review import method_reclass_candidates

    segments = _segments(
        "1. 과업 개요: 청사 청소",
        "가. 낙찰자 결정은 예정가격 이하 최저가 투찰자로 합니다.",
        "나. 대금 지급은 월 단위로 한다.",
        "라. 낙찰방법 : 최저가(총액) 낙찰제",
    )

    candidates = method_reclass_candidates(segments, _verdict())

    # 2026-12-06 자동 고리 수집에서 보류 100건 중 73건이 후보 0건이라 검토가 안 됐다.
    assert [c.text for c in candidates] == [
        "가. 낙찰자 결정은 예정가격 이하 최저가 투찰자로 합니다.",
        "라. 낙찰방법 : 최저가(총액) 낙찰제",
    ]
    assert all(c.rule_ids == ("keyword_fallback",) for c in candidates)


def test_fallback_is_not_used_when_rule_evidence_exists() -> None:
    from src.app.services.judge.llm_review import method_reclass_candidates

    segments = _segments(
        "조달청 일반용역 적격심사 세부기준에 따른다.",
        "가. 낙찰자 결정은 예정가격 이하 최저가 투찰자로 합니다.",
    )

    candidates = method_reclass_candidates(segments, _verdict())

    assert all("keyword_fallback" not in c.rule_ids for c in candidates)


def test_paragraph_without_award_words_is_not_a_candidate() -> None:
    from src.app.services.judge.llm_review import method_reclass_candidates

    segments = _segments("1. 과업 개요: 청사 청소", "2. 계약방법: 제한경쟁")

    # 계약방법(2점)만으로는 문턱(4점)에 못 미친다.
    assert method_reclass_candidates(segments, _verdict()) == ()
