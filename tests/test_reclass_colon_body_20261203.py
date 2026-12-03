"""r9 라벨·콜론 본문 판정 시험.

r8 의 머리글 판정은 "낙찰자 선정방법 : 예정가격 최저가로 입찰한자를 낙찰자로
결정"처럼 라벨 뒤에 낙찰 방식이 붙은 한 줄 전체를 머리글로 보아 본문 근거를
버렸습니다. r7 에서 not_qualification 이던 29건이 r8 에서 undetermined 로
바뀐 회귀를 픽스처로 고정합니다. 새 규칙 심볼은 시험 함수 안에서 import 합니다.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "reclass_r8_colon_regression_20261203.json"


def _judge(*segments: tuple[str, str, str]):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts([TextSegment(*segment) for segment in segments])


def _judge_case(case: dict):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts(
        [
            TextSegment(segment["file_name"], segment["location"], segment["text"])
            for segment in case["segments"]
        ]
    )


def test_rule_version_is_r9() -> None:
    from src.app.services.method_reclass_rules import RULE_VERSION

    assert RULE_VERSION == "r9-20261203"


@pytest.mark.parametrize(
    "line",
    [
        "가. 낙찰자 선정방법 : 예정가격 최저가로 입찰한자를 낙찰자로 결정",
        "라. 낙찰업체 결정: 예정가격이하 최저가격 입찰업체",
        "4. 낙찰방법: 예정가격 이하 최저가격",
        "3. 우선협상대상자 통보 : 구매심의위원회 일정에 따름",
    ],
)
def test_label_colon_decision_body_is_not_heading(line: str) -> None:
    """라벨 뒤에 낙찰 방식이 붙은 한 줄은 머리글이 아니라 본문 근거입니다."""
    verdict = _judge(("입찰공고문.pdf", "쪽 1", line))

    assert verdict.verdict == "not_qualification"
    assert verdict.quote is not None


@pytest.mark.parametrize(
    "line",
    [
        "3. 낙찰자 결정 및 적격심사 방법:",
        "2. 적격심사 방법 :",
        "3. 낙찰자 결정 방법:",
        "4. 예정가격 및 낙찰자 결정",
        "4. 낙찰자 결정방법",
        "1. 적격심사",
    ],
)
def test_label_without_decision_body_stays_heading(line: str) -> None:
    """콜론 뒤가 비었거나 결정 표현이 없으면 기존처럼 머리글입니다."""
    verdict = _judge(("입찰공고문.pdf", "쪽 1", line))

    assert verdict.verdict == "undetermined"


def test_heading_mentioning_no_screening_is_not_positive() -> None:
    """'적격심사미실시'가 함께 있는 줄은 양성 근거가 아닙니다."""
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 3",
            "○ 입찰(계약)방법 : 전자/일반총액/최저가낙찰자결정/적격심사미실시",
        )
    )

    assert verdict.verdict != "qualification"


def test_heading_label_is_not_positive_evidence() -> None:
    """콜론 앞 라벨의 적격심사 표현은 양성 근거로 되살아나지 않습니다."""
    verdict = _judge(("입찰공고문.pdf", "쪽 1", "3. 낙찰자 결정 및 적격심사 방법 : 최저가"))

    assert verdict.verdict != "qualification"


def test_r8_colon_regression_fixture_cases_are_not_qualification() -> None:
    """r8 에서 보류로 바뀐 29건은 모두 적격심사 아님으로 돌아와야 합니다."""
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))

    assert payload["case_count"] == 29
    assert len(payload["cases"]) == 29
    for case in payload["cases"]:
        verdict = _judge_case(case)
        assert verdict.verdict == case["verdict"], (
            case["bid_no"],
            verdict.verdict,
            verdict.quote,
        )
