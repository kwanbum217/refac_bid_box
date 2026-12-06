"""r14 사용자 검수 문구 규칙 시험.

2026-12-04 사용자 검수 정답에서 확인한 두 문구 유형을 좁게 단언합니다.

- (가) 낙찰자 결정 맥락에서 국가계약법 시행령 제42조와 조달청 일반용역 적격심사
  세부기준을 함께 인용한 항목은 적격심사로 확정합니다. 참가자격·서류 제출
  맥락의 인용이나 한쪽만 있는 인용은 확정하지 않습니다.
- (나) 낙찰하한율 이상 최저가격 낙찰(제한적 최저가) 어형은 종합평점·배점 같은
  적격심사 배점 신호가 없을 때 아님으로 확정합니다. 배점 신호가 함께 있거나
  낙찰 방식 맥락이 아니면 확정하지 않습니다.

새 심볼은 기준 코드에서 수집 오류가 나지 않도록 시험 함수 안에서 import 합니다.
"""

from __future__ import annotations

import re

import pytest

CONTRACT_RULE = "R14-1_contract_article_decision"
LIMITED_PRICE_RULE = "R14-2_limited_low_price"


def _judge(*segments: tuple[str, str, str]):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    return judge_notice_texts([TextSegment(*segment) for segment in segments])


def test_rule_version_is_r14() -> None:
    from src.app.services.method_reclass_rules import RULE_VERSION

    assert re.fullmatch(r"r\d+-\d{8}", RULE_VERSION)


@pytest.mark.parametrize(
    "segments",
    [
        (
            ("입찰공고문.hwp", "문단 21", "5. 예정가격 및 낙찰자 결정방법"),
            (
                "입찰공고문.hwp",
                "문단 25",
                "나. 국가를 당사자로 하는 계약에 관한 법률 시행령 제42조 및 "
                "조달청 일반용역 적격심사 세부기준",
            ),
        ),
        (
            (
                "공고문.pdf",
                "쪽 1",
                "라. 낙찰자 결정 기준은 「국가를 당사자로 하는 계약에 관한 법률 "
                "시행령」 제42조 및 조달청 일반용역 적격심사 세부기준을 따릅니다.",
            ),
        ),
        (
            ("공고문.pdf", "쪽 2", "8. 계약상대자 결정"),
            (
                "공고문.pdf",
                "쪽 3",
                "가. 국가를 당사자로 하는 계약에 관한 법률 제42조 및 "
                "조달청 일반용역 적격심사 세부기준을 적용합니다.",
            ),
        ),
    ],
)
def test_contract_article_decision_recovers_qualification(
    segments: tuple[tuple[str, str, str], ...],
) -> None:
    verdict = _judge(*segments)

    assert verdict.verdict == "qualification"
    assert verdict.rule_id == CONTRACT_RULE
    assert verdict.quote is not None
    assert "제42조" in verdict.quote


@pytest.mark.parametrize(
    "segments",
    [
        (
            ("공고문.pdf", "쪽 1", "6. 입찰참가자격"),
            (
                "공고문.pdf",
                "쪽 2",
                "가. 국가를 당사자로 하는 계약에 관한 법률 시행령 제42조 및 "
                "조달청 일반용역 적격심사 세부기준에 따른 자격을 갖춘 자",
            ),
        ),
        (
            (
                "공고문.pdf",
                "쪽 1",
                "제출서류: 국가를 당사자로 하는 계약에 관한 법률 제42조 및 "
                "조달청 일반용역 적격심사 세부기준 사본 1부",
            ),
        ),
        (
            ("공고문.pdf", "쪽 1", "5. 예정가격 및 낙찰자 결정방법"),
            (
                "공고문.pdf",
                "쪽 2",
                "나. 국가를 당사자로 하는 계약에 관한 법률 시행령 제42조에 따릅니다.",
            ),
        ),
    ],
)
def test_contract_article_decision_skips_non_decision_context(
    segments: tuple[tuple[str, str, str], ...],
) -> None:
    verdict = _judge(*segments)

    assert verdict.rule_id != CONTRACT_RULE


@pytest.mark.parametrize(
    "segments",
    [
        (
            ("공고문.pdf", "쪽 1", "본 용역은 적격심사를 실시합니다."),
            (
                "공고문.pdf",
                "쪽 2",
                "다. 낙찰자 결정은 예정가격 이하로서 제한최저가(낙찰하한율 87.745% "
                "적용)로 입찰한 자 순으로 결정합니다.",
            ),
        ),
        (
            (
                "입찰공고문.hwp",
                "문단 23",
                "나. 본 입찰은 조달청 일반용역 적격심사 세부기준에 의하여 87.995% "
                "이상으로 입찰서를 제출한 자 중 최저가격으로 제출한 자를 낙찰자로 "
                "선정합니다.",
            ),
        ),
        (
            ("공고문.pdf", "쪽 1", "본 용역은 적격심사를 실시합니다."),
            (
                "공고문.pdf",
                "쪽 2",
                "나. 낙찰자의 결정은 예정가격 이하로써 낙찰하한율(87.995%) 이상 "
                "최저가격으로 입찰한 낙찰자가 됩니다.",
            ),
        ),
    ],
)
def test_limited_low_price_recovers_not_qualification(
    segments: tuple[tuple[str, str, str], ...],
) -> None:
    verdict = _judge(*segments)

    assert verdict.verdict == "not_qualification"
    assert verdict.rule_id == LIMITED_PRICE_RULE
    assert verdict.quote is not None


@pytest.mark.parametrize(
    "segments",
    [
        (
            (
                "공고문.pdf",
                "쪽 1",
                "낙찰하한율 87% 이상 최저가격으로 입찰한 자 중 종합평점이 85점 "
                "이상인 자를 낙찰자로 결정합니다.",
            ),
        ),
        (
            ("공고문.pdf", "쪽 1", "6. 입찰참가자격"),
            (
                "공고문.pdf",
                "쪽 2",
                "라. 본 입찰은 적격심사 세부기준에 따라 87.995% 이상으로 입찰서를 "
                "제출한 자 중 최저가격으로 제출한 자가 참가할 수 있습니다.",
            ),
        ),
        (
            ("공고문.pdf", "쪽 1", "2. 입찰에 부치는 사항"),
            (
                "공고문.pdf",
                "쪽 2",
                "라. 본 입찰은 적격심사 세부기준에 따라 87.995% 이상 최저가격으로 "
                "제출한 자를 대상으로 합니다.",
            ),
        ),
    ],
)
def test_limited_low_price_skips_scoring_or_non_decision_context(
    segments: tuple[tuple[str, str, str], ...],
) -> None:
    verdict = _judge(*segments)

    assert verdict.rule_id != LIMITED_PRICE_RULE
