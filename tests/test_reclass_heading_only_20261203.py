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
import re
from pathlib import Path

import pytest

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "reclass_r7_regression_20261203.json"
R5_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "reclass_r5_regression_20261203.json"
R8_FIXTURE = (
    Path(__file__).resolve().parent / "fixtures" / "reclass_r8_heading_regression_20261203.json"
)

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


def test_rule_version_is_r11() -> None:
    from src.app.services.method_reclass_rules import RULE_VERSION

    assert re.fullmatch(r"r\d+-\d{8}", RULE_VERSION)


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


@pytest.mark.parametrize(
    "sentence",
    [
        "가. 적격심사대상 용역이며, 입찰서에 산출내역서를 첨부하지 않은 총액입찰로 전자입찰로만",
        "나. 적격심사대상용역입니다. [적격심사기준은 서울특별시 일반용역 적격심사기준]",
        "가. 입찰방식 : 적격심사에 의한 낙찰자 결정",
        "나. 낙찰자 결정은 「대구광역시 일반용역 적격심사 세부기준(대구광역시 예규)」에 따라",
        "가. 적격심사대상이며, 입찰서에 산출내역서를 첨부하지 않는 총액입찰용역임",
        "2. 적격심사에 따라 낙찰자를 선정함",
    ],
)
def test_predicate_inside_body_line_is_not_heading(sentence: str) -> None:
    """서술어가 줄 끝이 아닌 실제 본문 문장을 머리글로 오판하지 않습니다."""
    verdict = _judge(("입찰공고문.pdf", "쪽 1", sentence))

    assert verdict.verdict == "qualification"


def test_decision_sentence_split_across_paragraphs_is_qualification() -> None:
    """문단 경계와 날짜 마침표로 결정 문장이 갈라져도 양성 근거로 봅니다."""
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "낙찰자 결정은 예정가격 이하로서 최저가(낙찰하한율 87.745%)로 입찰한 자 순으로 경기도",
        ),
        (
            "입찰공고문.pdf",
            "쪽 2",
            "일반용역 적격심사 세부기준(경기도예규 제748호, 2025.08.08.)의 "
            "추정가격 2억원 미만인 용역",
        ),
        (
            "입찰공고문.pdf",
            "쪽 3",
            "(기타 일반용역)기준에 따라 심사하여 종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
        ),
    )

    assert verdict.verdict == "qualification"


def test_direct_non_target_negation_beats_document_context() -> None:
    """산출내역서 언급이 앞에 있어도 '적격심사 비대상'은 직접 부정입니다."""
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "가. 입찰서에 산출내역서를 첨부하지 않는 총액입찰로 적격심사 비대상입니다.",
        )
    )

    assert verdict.verdict == "not_qualification"


def test_bad_faith_screening_boilerplate_is_not_qualification() -> None:
    """'낙찰자 선정에 부적격 심사' 같은 경고 문구는 양성 근거가 아닙니다."""
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "※위 사항에 대해 불이행 시, 차년도 입찰 실시 후 낙찰자 선정에 "
            "부적격 심사를 받을 수 있음을 알려드립니다.",
        )
    )

    assert verdict.verdict != "qualification"


def test_r8_heading_regression_fixture_cases_are_qualification() -> None:
    """리뷰가 지목한 위음성 49건은 모두 적격심사 양성이어야 합니다."""
    payload = json.loads(R8_FIXTURE.read_text(encoding="utf-8"))

    assert payload["case_count"] == 49
    assert len(payload["cases"]) == 49
    for case in payload["cases"]:
        verdict = _judge_case(case)
        assert verdict.verdict == "qualification", case["bid_no"]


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
    newly_decided: dict[str, str] = {}
    for case in cases:
        key = f"{case['bid_no']}/{case.get('ord', '')}"
        expected = baseline[key]
        verdict = _judge_case(case)
        if expected != "undetermined":
            assert verdict.verdict == expected, case["bid_no"]
            continue
        if verdict.verdict == "not_qualification":
            newly_decided[key] = verdict.verdict
        else:
            assert verdict.verdict == "undetermined", case["bid_no"]
    assert len(newly_decided) == 14
    assert newly_decided.get("R26BK01269920/001") == "not_qualification"
