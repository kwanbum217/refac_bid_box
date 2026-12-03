"""r8 머리글 단독 양성 차단 시험.

R-20 조사(docs/analysis/reclass_other_method_codes_20261203.md 3.2·5절)는
R26BK01875292 에서 "낙찰자 결정 및 적격심사 방법" 머리글만 보고 적격심사로
판정한 오탐을 확인했습니다. 머리글 뒤 본문이 최저가 결정뿐이면 음성, 본문이
없으면 보류, 본문에 적격심사 기준이 있으면 양성을 유지해야 합니다. Q-23 이
관찰한 R7-3 꼬리의 배점표 언급 위양성도 합성 문장으로 확인합니다. 새 규칙
심볼은 시험 함수 안에서 import 합니다.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "reclass_r7_regression_20261203.json"
R5_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "reclass_r5_regression_20261203.json"

LOW_PRICE_BODY = "낙찰하한율은 88% 이상 최저가로 입찰한 자를 낙찰자로 결정합니다."
QUALIFICATION_BODY = "적격심사 결과 종합평점이 95점 이상인 자를 낙찰자로 결정합니다."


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


def test_rule_version_is_r8() -> None:
    from src.app.services.method_reclass_rules import RULE_VERSION

    assert RULE_VERSION == "r8-20261203"


@pytest.mark.parametrize(
    "heading",
    [
        "3. 낙찰자 결정 및 적격심사 방법",
        "3) 낙찰자 결정 및 적격심사 방법",
        "□ 낙찰자 결정 및 적격심사 방법",
        "① 적격심사 방법",
        "가. 낙찰자 결정 기준",
    ],
)
def test_heading_with_lowest_price_body_is_not_qualification(heading: str) -> None:
    """R26BK01875292 류: 머리글만 있고 본문이 최저가 결정이면 양성이 아닙니다."""
    verdict = _judge(
        ("입찰공고문.pdf", "쪽 1", heading),
        ("입찰공고문.pdf", "쪽 2", LOW_PRICE_BODY),
    )

    assert verdict.verdict == "not_qualification"
    assert "낙찰하한율" in (verdict.quote or "")


def test_heading_and_price_body_in_same_paragraph_is_not_qualification() -> None:
    """한 문단 안에서 머리글 다음 줄이 최저가 결정이어도 양성이 아닙니다."""
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "3. 낙찰자 결정 및 적격심사 방법\n" + LOW_PRICE_BODY,
        )
    )

    assert verdict.verdict == "not_qualification"
    assert "낙찰하한율" in (verdict.quote or "")


def test_heading_with_qualification_body_stays_qualification() -> None:
    """머리글 뒤 본문에 적격심사 기준 문장이 있으면 기존 양성을 유지합니다."""
    verdict = _judge(
        ("입찰공고문.pdf", "쪽 1", "3. 낙찰자 결정 및 적격심사 방법"),
        ("입찰공고문.pdf", "쪽 2", QUALIFICATION_BODY),
    )

    assert verdict.verdict == "qualification"
    assert "종합평점" in (verdict.quote or "")


@pytest.mark.parametrize(
    "heading",
    [
        "3. 낙찰자 결정 및 적격심사 방법",
        "3) 낙찰자 결정 및 적격심사 방법",
        "□ 적격심사 방법",
        "1. 적격심사",
        "2. 낙찰자 선정방법",
        "가. 낙찰자 결정 기준",
        "① 적격심사 절차",
        "- 적격심사 기준",
        "※ 적격심사 안내",
        "4. 입찰참가자격",
    ],
)
def test_heading_only_is_undetermined(heading: str) -> None:
    """머리글만 있고 본문 근거가 없으면 보류로 둡니다."""
    verdict = _judge(("입찰공고문.pdf", "쪽 1", heading))

    assert verdict.verdict == "undetermined"


@pytest.mark.parametrize(
    "sentence",
    [
        "2. 적격심사 기준에 따라 낙찰자를 결정한다.",
        "3. 적격심사 결과 종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
        "1) 적격심사를 실시하여 낙찰자를 선정한다.",
        "5. 적격심사 통과점수는 95점입니다.",
        "8. 적격심사는 종합평점 85점 이상을 기준으로 한다.",
        "9. 적격심사 대상 용역입니다.",
        "10. 적격심사 기준에 따라 평가하여 낙찰자를 선정합니다.",
        "2. 낙찰자는 적격심사 결과 종합평점이 90점 이상인 자로 결정한다.",
        "4. 적격심사 결과에 따라 낙찰자를 결정하며 종합평점 85점 이상이어야 한다.",
        "7. 적격심사 결과 종합평점 95점 이상인 자를 낙찰자로 선정합니다.",
    ],
)
def test_numbered_criteria_sentence_is_not_heading(sentence: str) -> None:
    """번호로 시작해도 서술어로 끝나는 실제 기준 문장은 머리글로 보지 않습니다."""
    verdict = _judge(("입찰공고문.pdf", "쪽 1", sentence))

    assert verdict.verdict != "undetermined"


def test_r7_standard_table_mention_is_not_qualification() -> None:
    """Q-23 관찰: 기준명 뒤 배점표 언급만으로는 양성이 아닙니다."""
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "「건설엔지니어링 적격심사 및 협상에 의한 낙찰자 결정기준」의 "
            "배점표에 따라 평가합니다.",
        )
    )

    assert verdict.verdict == "undetermined"


def test_r7_standard_decision_context_stays_qualification() -> None:
    """기준명 뒤에 종합평점 기준선과 낙찰자 결정이 있으면 양성을 유지합니다."""
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "본 지침은 적격심사에 따른 낙찰자 결정과 협상에 의한 계약체결에 필요한 세부기준입니다.",
        ),
        (
            "입찰공고문.pdf",
            "쪽 2",
            "낙찰자 선정은 「건설엔지니어링 적격심사 및 협상에 의한 낙찰자 "
            "결정기준」에 따라 사업수행능력을 심사하여 종합평점이 95점 이상인 "
            "자를 낙찰자로 결정한다.",
        ),
    )

    assert verdict.verdict == "qualification"
    assert verdict.standard_name == "건설엔지니어링 적격심사 및 협상에 의한 낙찰자 결정기준"


def test_r7_regression_fixture_verdicts_are_unchanged() -> None:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    cases = payload["cases"]

    assert len(cases) == 60
    for case in cases:
        verdict = _judge_case(case)
        assert verdict.verdict == case["r6_verdict"], case["bid_no"]


def test_r5_regression_fixture_decided_verdicts_are_unchanged() -> None:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    baseline = payload["r5_regression_baseline"]
    cases = json.loads(R5_FIXTURE.read_text(encoding="utf-8"))["cases"]

    assert len(cases) == 82
    newly_decided = 0
    for case in cases:
        key = f"{case['bid_no']}/{case.get('ord', '')}"
        expected = baseline[key]
        verdict = _judge_case(case)
        if expected != "undetermined":
            assert verdict.verdict == expected, case["bid_no"]
            continue
        if verdict.verdict == "not_qualification":
            newly_decided += 1
        else:
            assert verdict.verdict == "undetermined", case["bid_no"]
    assert newly_decided == 11
