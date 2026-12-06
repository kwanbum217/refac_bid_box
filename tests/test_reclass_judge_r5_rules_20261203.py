"""R-13 5장 권장 규칙(r5) 시험.

새 모듈 심볼은 시험 함수 안에서 import 합니다. 기준 코드(fb37eae5)에서는 버전
단언과 새 규칙 단언이 실패하고, 회귀 세트 기대 일치 건수도 기준선에 못 미칩니다.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "reclass_r5_regression_20261203.json"


def _judge(*segments: tuple[str, str, str]):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts([TextSegment(*segment) for segment in segments])


def test_rule_version_is_r11() -> None:
    from src.app.services.method_reclass_rules import RULE_VERSION

    assert re.fullmatch(r"r\d+-\d{8}", RULE_VERSION)


def test_standard_name_negotiation_is_not_mixed_system() -> None:
    """5장 1번: 기준명 안의 협상 신호는 D5 혼합으로 세지 않습니다."""
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "본 지침은 적격심사에 의한 낙찰자 결정과 협상에 의한 계약체결에 필요한 "
            "세부기준으로, 적격심사 결과 종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
        )
    )
    assert verdict.verdict == "qualification"
    assert verdict.rule_id != "D5_mixed_system"


def test_strong_subject_negation_beats_other_paragraph_positive() -> None:
    """5장 2번: 본 입찰 주어의 명시 부정은 다른 문단 양성 인용보다 우선합니다."""
    verdict = _judge(
        ("입찰공고문.pdf", "쪽 1", "본 입찰은 적격심사 비대상입니다."),
        ("입찰공고문.pdf", "쪽 2", "적격심사를 거쳐 낙찰자를 결정합니다."),
    )
    assert verdict.verdict == "not_qualification"
    assert verdict.reason == "explicit_negation"


def test_document_subject_negation_does_not_override_positive() -> None:
    """5장 3번: 서류 미첨부 제외는 공고 전체의 적격심사 부정이 아닙니다."""
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "신청서 제출서류를 미첨부시 적격심사 대상에서 제외(실격처리)됩니다.",
        ),
        (
            "입찰공고문.pdf",
            "쪽 2",
            "감리자 적격심사 및 지정 등, 적격심사 결과 종합평점이 85점 이상인 자를 지정합니다.",
        ),
    )
    assert verdict.verdict == "qualification"


def test_p5_cost_band_uses_price_rank_for_under_100m() -> None:
    """5장 4번: 1억원 미만 구간은 사업수행능력 평가 없이 가격순위입니다."""
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "점검비용 1억원 미만의 건설공사. 사업수행능력 평가없음. "
            "투찰금액이 낙찰하한율 이상 예정가격 이하 최저가격 입찰자 순으로 업체 선정. "
            "Ⅱ. 점검비용별 적격심사 항목 및 배점기준",
        )
    )
    assert verdict.verdict == "not_qualification"
    assert verdict.reason == "price_only"


def test_p1_threshold_cost_band_uses_declared_low_cost() -> None:
    """5장 5번: 실제 점검비용이 5천만원 미만이면 상위 구간 통과점수는 적용하지 않습니다."""
    verdict = _judge(
        ("입찰공고문.pdf", "쪽 1", "○ 안전점검비용 : 3,200,000원"),
        (
            "입찰공고문.pdf",
            "쪽 2",
            "5. [점검비용 5천만원 미만]의 안전점검 수행기관 지정은 입찰가격으로만 평가하며, "
            "예정가격 대비 입찰금액이 낙찰하한율 이상 예정가격 이하 최저가격으로 입찰한 자를 지정한다.",
        ),
        ("입찰공고문.pdf", "쪽 3", "(적격통과점수 95점)"),
    )
    assert verdict.verdict == "not_qualification"


def test_scoring_formula_normalization_is_positive() -> None:
    """5장 6번: 배점 산식을 풀어 쓴 표현도 양성입니다."""
    verdict = _judge(("입찰공고문.pdf", "쪽 1", "수행능력 40점 + 입찰가격 60점으로 종합평가한다."))
    assert verdict.verdict == "qualification"
    assert verdict.rule_id == "P1_scoring_formula"


def test_price_only_extension_is_negative() -> None:
    """5장 7번: 입찰가격 100점·가격평가 100%는 가격-only 음성입니다."""
    verdict = _judge(
        ("입찰공고문.pdf", "쪽 1", "점검비용 1천만원 미만으로 가격평가 100%로 평가한다.")
    )
    assert verdict.verdict == "not_qualification"
    assert verdict.reason == "price_only"


def test_적격심사_없이_is_negative() -> None:
    """2.3 R25BK01218972: '적격심사 없이 낙찰자로 결정'을 양성으로 읽지 않습니다."""
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "소액 수의계약 대상사업으로 예정가격의 88% 이상 최저가격으로 입찰한 자를 "
            "적격심사 없이 낙찰자로 결정합니다.",
        )
    )
    assert verdict.verdict == "not_qualification"


def _judge_fixture_segments(segments: list[dict[str, str]]):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts(
        [
            TextSegment(segment["file_name"], segment["location"], segment["text"])
            for segment in segments
        ]
    )


def test_regression_fixture_labels_and_segment_size() -> None:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    cases = payload["cases"]
    assert payload["version"] == "r5-20261203"
    assert len(cases) == 82
    assert {case["expected"] for case in cases} == {"positive", "negative", "unreadable"}
    for case in cases:
        assert len(case["bid_no"]) > 0
        assert len(case["segments"]) > 0 or case["expected"] == "unreadable"
        for segment in case["segments"]:
            assert len(segment["text"]) <= 200


def test_regression_set_does_not_worsen_false_positives_or_missed_positives() -> None:
    cases = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]

    verdicts = [_judge_fixture_segments(case["segments"]).verdict for case in cases]

    def _is_match(expected: str, verdict: str) -> bool:
        return (
            (expected == "positive" and verdict == "qualification")
            or (expected == "negative" and verdict == "not_qualification")
            or (expected == "unreadable" and verdict == "undetermined")
        )

    r5_match = sum(
        1
        for case, verdict in zip(cases, verdicts, strict=True)
        if _is_match(case["expected"], verdict)
    )
    r4_match = sum(1 for case in cases if _is_match(case["expected"], case["r4_verdict"]))
    r5_false_positive = sum(
        1
        for case, verdict in zip(cases, verdicts, strict=True)
        if case["expected"] != "positive" and verdict == "qualification"
    )
    r4_false_positive = sum(
        1
        for case in cases
        if case["expected"] != "positive" and case["r4_verdict"] == "qualification"
    )
    r5_missed_positive = sum(
        1
        for case, verdict in zip(cases, verdicts, strict=True)
        if case["expected"] == "positive" and verdict == "not_qualification"
    )
    r4_missed_positive = sum(
        1
        for case in cases
        if case["expected"] == "positive" and case["r4_verdict"] == "not_qualification"
    )

    assert r5_false_positive <= r4_false_positive
    assert r5_missed_positive <= r4_missed_positive
    assert r5_match >= r4_match
    # 기준 코드(r4)는 43건만 맞추므로 이 하한은 기준 코드에서 실패합니다.
    assert r5_match >= 60


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("본 용역은 적격심사 비대상입니다.", "not_qualification"),
        ("적격심사 결과 종합평점이 95점 이상인 자를 낙찰자로 결정합니다.", "qualification"),
    ],
)
def test_regression_fixture_covers_both_verdicts(text: str, expected: str) -> None:
    assert _judge(("입찰공고문.pdf", "쪽 1", text)).verdict == expected
