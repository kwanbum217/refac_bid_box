"""경남 생활폐기물·단순노무와 충남 판 E 규칙 등록 회귀 시험 (2026-12-12).

정본 근거:
 - docs/analysis/core4_src_gn_cn_20261212.md·.tsv (브랜치 kwanbum217/src-gn-cn)
 - data/sources/qualification/files/gn_household/
   bd9be9f67975_경상남도생활폐기물수집운반대행용역적격심사세부기준.txt:20·60·328·600·871
 - data/sources/qualification/files/gn/
   e80eaaa80030_경상남도일반용역등적격심사세부기준(23.1.30.시행).txt
 - data/sources/qualification/files/chungnam/0ff04a71bb3c_chungnam_2021_1670_hwp.txt:116·169

새 심볼 import 는 시험 함수 안에서 합니다. 기준 코드에서 수집 오류가 아니라 단언
실패가 되게 하기 위해서입니다.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

GN_HOUSEHOLD = "SERVC_LOCAL_GN_20240101_HOUSEHOLD"
GN_GENERAL = "SERVC_LOCAL_GN_20230105_ATTACH_01"
CHUNGNAM_PREVIOUS = "SERVC_LOCAL_CHUNGNAM_20200201_ATTACH_01"
CHUNGNAM_2021 = "SERVC_LOCAL_CHUNGNAM_20211201_ATTACH_01"

HOUSEHOLD_PARAGRAPH = (
    "나. 낙찰자결정은 예정가격 이하로서 낙찰하한율(87.745%) 이상의 최저가격으로 "
    "입찰한 자 순으로 「경상남도 생활폐기물 수집·운반대행 용역 적격심사 세부기준」의 "
    "[별표1] 1.〈추정가격 10억 원 이상인 용역(단순노무 용역)〉에 따라 적격심사하여 "
    "종합평점이 95점 이상인 자를 낙찰자로 결정합니다."
)
SIMPLE_LABOR_SPLIT_PARAGRAPH = (
    "4.2 경상남도 일반용역 등 적격심사 세부기준(경상남도 공고 제2023-23호), 4. "
    "추정가격 2억원 미만인 일반용역 평가기준에 따라 예정가격 이하로서 "
    "낙찰하한율(87.745%) 이상 최저가격으로 입찰한 자의 순으로 적격심사하여 "
    "종합평점이 95점 이상인 자를 낙찰자로 결정합니다."
)
SIMPLE_LABOR_BAND_PARAGRAPH = (
    "나. 「경상남도 일반용역 적격심사 세부기준 추정가격 2억미만인 용역」에 따라 "
    "심사, 평가하여 종합평점이 95점 이상인 자를 낙찰자로 결정합니다."
)
CHUNGNAM_FACILITY_PARAGRAPH = (
    "나. 예정가격 이하로서 낙찰하한율(87.995%) 이상으로 최저가격을 입찰한 자 순으로 "
    "적격심사를 진행하며, 충청남도 일반용역 적격심사 세부기준 [별표1] '5억원 미만' "
    "기준을 적용하여 종합평점 85점 이상인 자를 낙찰자로 결정합니다."
)


def _judge(paragraph: str, notice_date: date | None = None):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    segments = [TextSegment("입찰공고문.hwp", "문단 1", paragraph)]
    return judge_notice_texts(segments, notice_date=notice_date)


def _expect_rule_key(verdict, expected: str) -> None:
    """규칙 키를 비교합니다. gitleaks 의 key=value 오탐을 피하려고 변수로 받습니다."""
    assert verdict.rule_key == expected


def test_gyeongnam_household_citation_reads_waste_household_rule() -> None:
    """생활폐기물 기준 인용은 2024-01-01 시행 판의 별표1 키를 냅니다."""
    verdict = _judge(HOUSEHOLD_PARAGRAPH, notice_date=date(2026, 11, 24))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, GN_HOUSEHOLD)


def test_gyeongnam_household_before_effective_date_has_no_key() -> None:
    """2024-01-01 시행 전 공고에는 같은 인용이라도 생활폐기물 키를 주지 않습니다."""
    from src.app.services.evaluation_rules import LOCAL_RULES

    rules = [item for item in LOCAL_RULES if item.rule_id == GN_HOUSEHOLD]
    assert len(rules) == 1
    rule = rules[0]
    assert rule.effective_date == "2024-01-01"
    verdict = _judge(HOUSEHOLD_PARAGRAPH, notice_date=date(2023, 6, 1))

    assert verdict.verdict == "qualification"
    assert verdict.rule_key is None


def test_gyeongnam_household_rule_values_match_source() -> None:
    """별표1 4구간 배점한도·계수·평탄점과 통과점수·하한율을 원문 값으로 둡니다."""
    from src.app.services.evaluation_rules import LOCAL_RULES

    rules = [item for item in LOCAL_RULES if item.rule_id == GN_HOUSEHOLD]
    assert len(rules) == 1
    rule = rules[0]
    assert rule.region_code == "48"
    assert rule.service_type == "WASTE_HOUSEHOLD"
    assert rule.superseded_date is None
    assert rule.lwlt_rate == Decimal("87.745")
    assert [band.upper_bound for band in rule.price_bands] == [
        Decimal("200000000"),
        Decimal("500000000"),
        Decimal("1000000000"),
        None,
    ]
    assert [band.max_price_score for band in rule.price_bands] == [
        Decimal("70"),
        Decimal("60"),
        Decimal("50"),
        Decimal("30"),
    ]
    assert [band.multiplier for band in rule.price_bands] == [
        Decimal("20"),
        Decimal("4"),
        Decimal("2"),
        Decimal("1"),
    ]
    assert [band.flat_ratio for band in rule.price_bands] == [
        Decimal("0.8825"),
        Decimal("0.8925"),
        Decimal("0.905"),
        Decimal("0.98"),
    ]
    assert [band.flat_score for band in rule.price_bands] == [
        Decimal("65"),
        Decimal("55"),
        Decimal("45"),
        Decimal("20"),
    ]
    assert [(band.pass_threshold, band.upper_bound) for band in rule.threshold_bands] == [
        (Decimal("95"), Decimal("1000000000")),
        (Decimal("90"), Decimal("3000000000")),
        (Decimal("85"), None),
    ]


def test_gyeongnam_simple_labor_split_citation_reads_general_annex() -> None:
    """기준 이름과 금액 구간이 문장 경계로 끊긴 경남 단순노무 인용은 일반용역 별표1 키를 냅니다."""
    verdict = _judge(SIMPLE_LABOR_SPLIT_PARAGRAPH, notice_date=date(2026, 5, 27))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, GN_GENERAL)


def test_gyeongnam_simple_labor_with_stated_band_reads_general_annex() -> None:
    """공고명 업무 낱말이 단순노무여도 경남에는 전용 별표가 없어 일반용역 별표1 로 읽습니다."""
    verdict = _judge(SIMPLE_LABOR_BAND_PARAGRAPH, notice_date=date(2026, 3, 16))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, GN_GENERAL)


def test_gyeongnam_registry_has_no_duplicate_simple_labor_rule() -> None:
    """판 B 는 기존 일반용역 규칙과 값이 같아 새 단순노무 규칙 ID 를 만들지 않습니다."""
    from src.app.services.evaluation_rules import LOCAL_RULES

    types = {rule.service_type for rule in LOCAL_RULES if rule.region_name == "경상남도"}
    assert types == {"GENERAL", "BUILDING_MANAGEMENT", "WASTE_HOUSEHOLD"}


def test_chungnam_2021_edition_reads_registered_rule() -> None:
    """충남 시설분야 별표1 '5억원 미만' 인용은 2021-12-01 시행 판 키를 냅니다."""
    verdict = _judge(CHUNGNAM_FACILITY_PARAGRAPH, notice_date=date(2025, 12, 12))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, CHUNGNAM_2021)


def test_chungnam_before_2021_edition_keeps_previous_rule() -> None:
    """2021-12-01 시행 전 공고는 같은 인용이라도 직전 판 키를 냅니다."""
    verdict = _judge(CHUNGNAM_FACILITY_PARAGRAPH, notice_date=date(2021, 6, 1))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, CHUNGNAM_PREVIOUS)


def test_chungnam_edition_windows_and_values_match_source() -> None:
    """판 E 시행 구간과 별표1 배점·계수·평탄점·하한율을 원문 값으로 둡니다."""
    from src.app.services.evaluation_rules import LOCAL_RULES

    previous_rules = [item for item in LOCAL_RULES if item.rule_id == CHUNGNAM_PREVIOUS]
    assert len(previous_rules) == 1
    assert previous_rules[0].superseded_date == "2021-12-01"
    rules = [item for item in LOCAL_RULES if item.rule_id == CHUNGNAM_2021]
    assert len(rules) == 1
    rule = rules[0]
    assert rule.region_code == "44"
    assert rule.service_type == "FACILITY"
    assert rule.effective_date == "2021-12-01"
    assert rule.superseded_date == "2026-07-13"
    assert rule.lwlt_rate == Decimal("87.995")
    assert [band.upper_bound for band in rule.price_bands] == [Decimal("500000000"), None]
    assert [band.max_price_score for band in rule.price_bands] == [
        Decimal("70"),
        Decimal("60"),
    ]
    assert [band.multiplier for band in rule.price_bands] == [Decimal("5"), Decimal("5")]
    assert [band.base_rate for band in rule.price_bands] == [
        Decimal("0.91"),
        Decimal("0.91"),
    ]
    assert [band.flat_ratio for band in rule.price_bands] == [
        Decimal("0.94"),
        Decimal("0.94"),
    ]
    assert [band.flat_score for band in rule.price_bands] == [Decimal("55"), Decimal("45")]
    assert [(band.pass_threshold, band.upper_bound) for band in rule.threshold_bands] == [
        (Decimal("85"), None)
    ]
