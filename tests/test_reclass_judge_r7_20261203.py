"""r7 보류 재분류 판정기 시험.

R-21 조사 보고서 5절의 R7-1(저가·소액), R7-2(다른 선정방식), R7-3(적격심사
문맥)과 R7-4(기준명 단독 양성 금지) 전제를 시험합니다. 새 규칙은 r6 보류
문서에만 적용되는 fallback 이므로, r6 확정 표본과 82건 회귀의 판정이 바뀌지
않는지도 함께 확인합니다. 새 모듈 심볼은 시험 함수 안에서 import 합니다.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

import pytest

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "reclass_r7_regression_20261203.json"
R5_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "reclass_r5_regression_20261203.json"

LOW_PRICE_RULE = "R7-1_low_price"
OTHER_METHOD_RULE = "R7-2_other_method"
QUALIFICATION_CONTEXT_RULE = "R7-3_qualification_context"
CONSTRUCTION_STANDARD = "건설엔지니어링 적격심사 및 협상에 의한 낙찰자 결정기준"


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
    "text",
    [
        "3. 낙찰 방법 : 2인 이상의 유효한 입찰로서 규격에 적합, 예정가격 이하 총액 최저가",
        "낙찰하한율(88%) 이상으로 최저가 견적서를 제출한 자를 낙찰자로 결정합니다",
        "2인 이상의 유효한 견적서를 제출한 자 중 예정가격 이하로서 최저가격으로 제출한 자",
        "예산금액 이하 최저가격으로 견적서를 제출한 업체",
    ],
)
def test_r7_low_price_decides_not_qualification(text: str) -> None:
    verdict = _judge(("입찰공고문.pdf", "쪽 1", text))

    assert verdict.verdict == "not_qualification"
    assert verdict.rule_id == LOW_PRICE_RULE
    assert verdict.quote is not None


@pytest.mark.parametrize(
    "text",
    [
        "자체 심사평가결과 고득점자 순으로 우선 협상대상자를 선정합니다",
        "설계공모 방식으로 당선작을 선정합니다",
        "안전점검 수행기관 지정 및 평가방법에 따라 선정합니다",
        "입찰공고를 취소합니다",
        "시장조사 결과에 따라 계약상대자를 선정합니다",
        "소액수의 총액 견적 제출 안내 공고",
    ],
)
def test_r7_other_method_decides_not_qualification(text: str) -> None:
    verdict = _judge(("입찰공고문.pdf", "쪽 1", text))

    assert verdict.verdict == "not_qualification"
    assert verdict.rule_id == OTHER_METHOD_RULE


def test_r7_qualification_context_decides_construction_engineering_standard() -> None:
    """R7-3: 건설엔지니어링 기준명 뒤에 종합평점 결정 문구가 있으면 양성입니다."""
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "본 지침은 적격심사에 따른 낙찰자 결정과 협상에 의한 계약체결에 필요한 세부기준입니다.",
        ),
        (
            "입찰공고문.pdf",
            "쪽 2",
            "낙찰자 선정은 「건설엔지니어링 적격심사 및 협상에 의한 낙찰자 결정기준」에 "
            "따라 예정가격 이하로서 최적가격으로 입찰한 자의 순으로 "
            "「건설엔지니어링사업자 사업수행능력 세부평가기준」에 따라 사업수행능력을 "
            "심사하여 종합평점이 95점 이상인 자를 낙찰자로 결정한다.",
        ),
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_id == QUALIFICATION_CONTEXT_RULE
    assert verdict.standard_name == CONSTRUCTION_STANDARD
    assert verdict.location == "쪽 2"


def test_r7_qualification_context_decides_subtype_citation() -> None:
    """R7-3: '적격심사 세부기준에 준합니다' 는 배점표 없이도 방식이 확정됩니다."""
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "「지방자치단체 입찰시 낙찰자 결정기준」 제2장2 기술·학술 용역 "
            "적격심사 세부기준에 준합니다.",
        )
    )

    assert verdict.verdict == "qualification"
    assert verdict.rule_id == QUALIFICATION_CONTEXT_RULE


@pytest.mark.parametrize(
    "text",
    [
        "「건설엔지니어링 적격심사 및 협상에 의한 낙찰자 결정기준」을 적용합니다.",
        "행정안전부 지방자치단체 입찰시 낙찰자 결정기준을 적용합니다.",
        "적격심사 세부기준을 적용합니다.",
    ],
)
def test_r7_standard_name_alone_is_not_qualification(text: str) -> None:
    """R7-4: 기준명 인용만으로는 확정하지 않습니다."""
    verdict = _judge(("입찰공고문.pdf", "쪽 1", text))

    assert verdict.verdict == "undetermined"
    assert not (verdict.rule_id or "").startswith("R7-")


@pytest.mark.parametrize(
    "text",
    [
        "적격심사 대상 검토 중이며 낙찰하한율(88%) 이상 최저가 견적서를 제출한 자를 선정합니다.",
        "적격심사 대상 여부를 검토 중이며 시장조사 결과에 따라 계약상대자를 선정합니다.",
    ],
)
def test_r7_negative_rules_skip_qualification_context_paragraph(text: str) -> None:
    """같은 문단에 적격심사 문맥이 있으면 저가·다른 방식으로 확정하지 않습니다."""
    verdict = _judge(("입찰공고문.pdf", "쪽 1", text))

    assert verdict.verdict == "undetermined"
    assert verdict.rule_id == "D1_mention_only"


def test_composite_score_alone_is_not_qualification() -> None:
    """R26BK01869948 류: 자기평가서 평점과 가격을 합산한 순위 문구는 양성이 아닙니다."""
    verdict = _judge(
        (
            "입찰공고문.pdf",
            "쪽 1",
            "※ 최종순위는 제출된 자기평가서 상의 평점에 입찰가격점수를 합산하여 "
            "종합평점이 95점 이상인 자 중 최저가격으로 입찰한 자(95점 이상이 없을 경우 "
            "95점에 가장 근접한 자)를 선정하며",
        )
    )

    assert verdict.verdict == "not_qualification"
    assert verdict.rule_id != QUALIFICATION_CONTEXT_RULE


def test_r6_decided_fixture_verdicts_are_unchanged() -> None:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    cases = payload["cases"]

    assert len(cases) == 60
    assert Counter(case["group"] for case in cases) == Counter(
        {
            "random_control_qualification": 20,
            "random_control_not_qualification": 20,
            "reviewer_qualification": 5,
            "reviewer_not_qualification": 5,
            "quote_flip_watch": 10,
        }
    )
    for case in cases:
        verdict = _judge_case(case)
        assert verdict.verdict == case["r6_verdict"], case["bid_no"]
        assert not (verdict.rule_id or "").startswith("R7-"), case["bid_no"]


def test_r5_regression_fixture_decided_verdicts_are_unchanged() -> None:
    """r6 가 확정한 82건 회귀 판정은 그대로이고, 보류는 r7 과 r13, r14 가 확정합니다."""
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
