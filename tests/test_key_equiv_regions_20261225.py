"""울산·전북·부산의 2억원 미만 두 행 동치 확대(사용자 결정 2026-12-25) 시험입니다."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from src.app.services import method_reclass_rules as rules
from src.app.services.evaluation_rules import LOCAL_RULES

_NOTICE_DATE = date(2025, 9, 1)
_CASES = (
    ("울산광역시", "SERVC_LOCAL_ULSAN_20220810_ATTACH_01"),
    ("전북특별자치도", "SERVC_LOCAL_JEONBUK_20240118_ATTACH_01"),
    ("부산광역시", "SERVC_LOCAL_BUSAN_20250626_ATTACH_01"),
)
_BASIS = "두 행 동치"


def _judge(
    region: str,
    *,
    amount: str = "2억원 미만",
    rate: str = "87.745",
    extra: str = "",
) -> rules.ReclassVerdict:
    lines = (
        "용역명 : 2026년 청사 시설물 위탁관리 용역",
        f"※ 적격심사는 「{region} 일반용역 적격심사 세부기준」을 적용합니다.",
        f"가. 「{region} 일반용역 적격심사 세부기준」(추정가격 {amount} 기준 적용)에 따라 "
        f"예정가격 이하로서 낙찰하한율({rate}%) 금액 이상으로 최저가격 입찰자 순으로 "
        "적격심사를 하여 종합평점 95점 이상인 자를 낙찰자로 결정합니다.",
        extra,
    )
    segments = [
        rules.TextSegment(file_name="입찰공고문.hwp", location=f"문단 {index}", text=line)
        for index, line in enumerate(lines, start=1)
        if line
    ]
    return rules.judge_notice_texts(segments, notice_date=_NOTICE_DATE)


@pytest.mark.parametrize(("region", "expected"), _CASES)
def test_unnamed_row_gets_general_key(region: str, expected: str) -> None:
    verdict = _judge(region)

    assert verdict.verdict == rules.VERDICT_QUALIFICATION
    assert verdict.rule_key == expected
    assert verdict.quote_basis == _BASIS


@pytest.mark.parametrize(("region", "expected"), _CASES)
def test_declared_simple_labor_row_keeps_simple_key(region: str, expected: str) -> None:
    assert _judge(region).rule_key == expected

    verdict = _judge(region, extra="본 용역은 단순노무용역을 적용합니다.")

    assert verdict.rule_key == expected.replace("ATTACH_01", "SIMPLE_LABOR")


@pytest.mark.parametrize(("region", "expected"), _CASES)
def test_band_over_two_hundred_million_is_not_equivalent(region: str, expected: str) -> None:
    assert _judge(region).rule_key == expected

    verdict = _judge(region, amount="5억원 미만 2억원 이상", rate="86.745")

    assert verdict.quote_basis != _BASIS


@pytest.mark.parametrize(("region", "expected"), _CASES)
def test_other_lower_rate_gets_no_equivalent_key(region: str, expected: str) -> None:
    assert _judge(region).rule_key == expected

    verdict = _judge(region, rate="88.000")

    assert verdict.rule_key != expected
    assert verdict.quote_basis != _BASIS


@pytest.mark.parametrize(("region", "expected"), _CASES)
def test_band_table_rates_in_standard_attachment_do_not_block(region: str, expected: str) -> None:
    def judge(notice_extra: str) -> rules.ReclassVerdict:
        lines = (
            ("입찰공고문.hwp", "용역명 : 2026년 청사 용역"),
            (
                "입찰공고문.hwp",
                f"적격심사 평가기준은 「{region} 일반용역 적격심사 세부기준」(추정가격 2억원 미만)을 "
                "적용하여, 낙찰자는 낙찰하한율 이상 투찰자 중 최저가 투찰자 순으로 적격심사 95점 이상인 자",
            ),
            ("입찰공고문.hwp", notice_extra),
            ("적격 심사 기준.hwp", "86.745%"),
        )
        segments = [
            rules.TextSegment(file_name=name, location=f"문단 {index}", text=line)
            for index, (name, line) in enumerate(lines, start=1)
            if line
        ]
        return rules.judge_notice_texts(
            segments, notice_date=_NOTICE_DATE, estimated_price=38_000_000
        )

    verdict = judge("")

    assert verdict.rule_key == expected
    assert verdict.quote_basis == _BASIS
    assert judge("참고 86.745%").quote_basis != _BASIS


@pytest.mark.parametrize(
    ("region", "general", "annex"),
    [
        ("전북특별자치도", "SERVC_LOCAL_JEONBUK_20240118_ATTACH_01", "3"),
        ("울산광역시", "SERVC_LOCAL_ULSAN_20220810_ATTACH_01", "2"),
    ],
)
def test_cited_waste_annex_gets_no_general_key(region: str, general: str, annex: str) -> None:
    def judge(cited: str) -> rules.ReclassVerdict:
        line = (
            f"적격심사는 「{region} 일반용역 적격심사 세부기준」 [별표{cited}](추정가격 2억원 미만)에 "
            "따라 낙찰하한율(87.745%) 이상 최저가 입찰자 순으로 적격심사를 하여 종합평점 95점 "
            "이상인 자를 낙찰자로 결정합니다."
        )
        segments = [rules.TextSegment(file_name="입찰공고문.hwp", location="문단 1", text=line)]
        return rules.judge_notice_texts(segments, notice_date=_NOTICE_DATE)

    assert judge("1").rule_key == general
    assert judge(annex).rule_key != general


def test_other_regions_are_not_widened() -> None:
    for region, _expected in _CASES:
        assert region in rules._ROWIMPL_EQUIVALENT_RATE_REGIONS

    for region in ("충청남도", "경기도", "대구광역시"):
        assert _judge(region).quote_basis != _BASIS


@pytest.mark.parametrize(("region", "expected"), _CASES)
def test_registered_editions_keep_two_rows_identical(region: str, expected: str) -> None:
    assert region in rules._ROWIMPL_EQUIVALENT_RATE_REGIONS
    registry = {rule.rule_id: rule for rule in LOCAL_RULES}
    bound = Decimal("200000000")

    def values(rule_id: str) -> tuple[object, ...]:
        rule = registry[rule_id]
        band = next(item for item in rule.price_bands if item.upper_bound == bound)
        threshold = next(
            item
            for item in rule.threshold_bands
            if item.upper_bound is None or item.upper_bound >= bound
        )
        return (
            band.lwlt_rate if band.lwlt_rate is not None else rule.lwlt_rate,
            band.max_price_score,
            band.multiplier,
            band.base_rate if band.base_rate is not None else rule.base_rate,
            threshold.pass_threshold,
        )

    editions = rules._local_rule_editions()
    general = editions[(region, "GENERAL")]
    simple = editions[(region, "SIMPLE_LABOR")]

    assert expected in {edition.rule_id for edition in general}
    assert [item.effective_date for item in general] == [item.effective_date for item in simple]
    for left, right in zip(general, simple, strict=True):
        assert values(left.rule_id) == values(right.rule_id)
