from __future__ import annotations

import pytest


def _judge_segments(*segments: tuple[str, str]) -> object:
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts(
        [
            TextSegment(file_name=file_name, location=f"문단 {index + 1}", text=text)
            for index, (file_name, text) in enumerate(segments)
        ]
    )


@pytest.mark.parametrize(
    "standard_name",
    [
        "적격심사에 의한 낙찰자 결정과 협상에 의한 계약 체결에 필요한 세부기준",
        "기술용역 적격심사 및 협상에 의한 낙찰자 결정기준",
    ],
)
def test_p1_lock_filter_drops_standard_name_head_match_with_negative_signal(
    standard_name: str,
) -> None:
    verdict = _judge_segments(
        (
            "입찰공고문.hwp",
            f"라. 낙찰자 결정은 「{standard_name}」에 따릅니다.",
        ),
        (
            "입찰공고문.hwp",
            "마. 예정가격 이하 최저가격으로 낙찰자를 결정합니다.",
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.reason == "qualification_decision"
    assert verdict.rule_id == "P1_lock_decision_context"


@pytest.mark.parametrize(
    "standard_name",
    [
        "적격심사에 의한 낙찰자 결정과 협상에 의한 계약 체결에 필요한 세부기준",
        "기술용역 적격심사 및 협상에 의한 낙찰자 결정기준",
    ],
)
def test_p1_lock_standard_name_head_match_without_negative_signal_stays_qualification(
    standard_name: str,
) -> None:
    verdict = _judge_segments(
        (
            "입찰공고문.hwp",
            f"라. 낙찰자 결정은 「{standard_name}」에 따릅니다.",
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_id == "P1_lock_decision_context"


def test_p1_lock_filter_keeps_decision_phrase_after_standard_name() -> None:
    verdict = _judge_segments(
        (
            "입찰공고문.hwp",
            "「건설엔지니어링 적격심사 및 협상에 의한 낙찰자 결정기준」에 의거 "
            "적격심사를 거쳐 낙찰자를 결정합니다.",
        ),
        (
            "입찰공고문.hwp",
            "마. 예정가격 이하 최저가격으로 낙찰자를 결정합니다.",
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_id == "P1_lock_decision_context"


@pytest.mark.parametrize(
    "file_name",
    [
        "카탈로그계약 안내.hwp",
        "디지털서비스 카탈로그평가서.pdf",
        "수의계약 안내.hwp",
        "전자시담 공고.hwp",
    ],
)
def test_d3_filename_catalog_patterns_make_negative_without_body_text(
    file_name: str,
) -> None:
    verdict = _judge_segments((file_name, ""))
    assert verdict.verdict == "not_qualification"
    assert verdict.reason == "negotiation"
    assert verdict.rule_id.startswith("D3_other_method_filename_")


@pytest.mark.parametrize(
    "method_text",
    [
        "입찰방법: 2단계 경쟁(규격-가격 분리 동시입찰)",
        "입찰방법: 수의계약",
        "평가서: 카탈로그평가서 제출",
        "평점이 고득점자 순으로 선정합니다.",
    ],
)
def test_positive_signal_wins_over_d3_phrase_in_same_document(
    method_text: str,
) -> None:
    verdict = _judge_segments(
        (
            "입찰공고문.hwp",
            "종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
        ),
        (
            "입찰공고문.hwp",
            method_text,
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_id == "P1_composite_acceptance"


@pytest.mark.parametrize(
    "method_text",
    [
        "입찰방법: 2단계 경쟁(규격-가격 분리 동시입찰)",
        "입찰방법: 수의계약",
        "평점이 고득점자 순으로 선정합니다.",
    ],
)
def test_d3_phrase_alone_is_negative(method_text: str) -> None:
    verdict = _judge_segments(("입찰공고문.hwp", method_text))
    assert verdict.verdict == "not_qualification"
    assert verdict.reason == "negotiation"
    assert verdict.rule_id.startswith("D3_other_method_")


def test_catalog_eval_phrase_alone_stays_undetermined() -> None:
    verdict = _judge_segments(("입찰공고문.hwp", "평가서: 카탈로그평가서 제출"))
    assert verdict.verdict == "undetermined"


def test_positive_signal_wins_over_d3_phrase_in_same_paragraph() -> None:
    verdict = _judge_segments(
        (
            "입찰공고문.hwp",
            "종합평점이 95점 이상인 자를 낙찰자로 결정합니다. 입찰방법: 수의계약",
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_id == "P1_composite_acceptance"


def test_positive_signal_wins_over_d3_filename_pattern() -> None:
    verdict = _judge_segments(
        (
            "수의계약 안내.hwp",
            "종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
        ),
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_id == "P1_composite_acceptance"
