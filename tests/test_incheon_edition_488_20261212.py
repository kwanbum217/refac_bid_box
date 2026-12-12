"""인천광역시 일반용역 적격심사 세부기준 후속 판(예규 제488호) 별표 판본 회귀 시험 (2026-12-12).

정본 원문:
 - data/sources/qualification/files/inan/8934a201b7fb_[별표 2] 폐기물처리용역 적격심사
   세부기준.hwp ([별표 2] <개정 2025.12.8.>)
 - data/sources/qualification/files/inan/4bbef5312883_[별표 2] 폐기물처리용역 적격심사
   세부기준.hwp ([별표 2] <개정 2024.11.18.>)
 - data/sources/qualification/files/inan/4e46dc57c1b0_elis_inan_008.txt:144
   ([시행 2025.12.24] 예규 제488호 제5조①)

별표 2 폐기물처리용역은 제488호 판의 입찰가격 평점산식·고정 상한·최저평점이 제484호와
같아 새 규칙 ID 를 만들지 않았고, 별표 1 은 일반용역·단순노무 규칙을 공고일과 인용
예규 번호로 고릅니다. 새 심볼 import 는 시험 함수 안에서 합니다.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

INCHEON_OLD_GENERAL = "SERVC_LOCAL_INCHEON_20241204_ATTACH_01"
INCHEON_GENERAL = "SERVC_LOCAL_INCHEON_20251224_ATTACH_01"
INCHEON_OLD_SIMPLE = "SERVC_LOCAL_INCHEON_20241204_SIMPLE_LABOR"
INCHEON_SIMPLE = "SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR"
INCHEON_WASTE = "SERVC_LOCAL_INCHEON_20241204_ATTACH_02"

GENERAL_NO_CITATION = (
    "나. 예정가격 이하로서 낙찰하한율(87.745%) 이상 최저가격으로 입찰한 자의 순으로 "
    "「인천광역시 일반용역 적격심사 세부기준」 [별표 1] 일반용역 적격심사 세부기준 "
    "2. 추정가격 10억원 미만 5억원 이상인 일반용역 평가기준을 적용하여 "
    "종합평점이 90점 이상인 자를 낙찰자로 결정합니다."
)
GENERAL_484 = (
    "나. 인천광역시 예규 제484호(2024.12.04. 시행)에 따라 "
    "「인천광역시 일반용역 적격심사 세부기준」 [별표 1] 일반용역 적격심사 세부기준 "
    "2. 추정가격 10억원 미만 5억원 이상인 일반용역 평가기준을 적용하여 "
    "종합평점이 90점 이상인 자를 낙찰자로 결정합니다."
)
GENERAL_488 = (
    "나. 인천광역시 예규 제488호(2025.12.24. 시행)에 따라 "
    "「인천광역시 일반용역 적격심사 세부기준」 [별표 1] 일반용역 적격심사 세부기준 "
    "2. 추정가격 10억원 미만 5억원 이상인 일반용역 평가기준을 적용하여 "
    "종합평점이 90점 이상인 자를 낙찰자로 결정합니다."
)
GENERAL_DUAL = (
    "나. 인천광역시 예규 제484호(2024.12.04. 시행) 및 제488호(2025.12.24. 시행)에 "
    "따라 「인천광역시 일반용역 적격심사 세부기준」 [별표 1] 일반용역 적격심사 "
    "세부기준 2. 추정가격 10억원 미만 5억원 이상인 일반용역 평가기준을 적용하여 "
    "종합평점이 90점 이상인 자를 낙찰자로 결정합니다."
)
WASTE_NO_CITATION = (
    "나. 예정가격 이하로서 낙찰하한율(87.745%) 이상 최저가격으로 입찰한 자의 순으로 "
    "「인천광역시 일반용역 적격심사 세부기준」 [별표 2] 폐기물처리용역 적격심사 "
    "세부기준 1. 추정가격 10억원 이상인 폐기물처리용역 평가기준을 적용하여 "
    "종합평점이 85점 이상인 자를 낙찰자로 결정합니다."
)
WASTE_488 = (
    "나. 인천광역시 예규 제488호(2025.12.24. 시행)에 따라 "
    "「인천광역시 일반용역 적격심사 세부기준」 [별표 2] 폐기물처리용역 적격심사 "
    "세부기준 1. 추정가격 10억원 이상인 폐기물처리용역 평가기준을 적용하여 "
    "종합평점이 85점 이상인 자를 낙찰자로 결정합니다."
)
WASTE_DUAL = (
    "나. 인천광역시 예규 제484호(2024.12.04. 시행) 및 제488호(2025.12.24. 시행)에 "
    "따라 「인천광역시 일반용역 적격심사 세부기준」 [별표 2] 폐기물처리용역 "
    "적격심사 세부기준 1. 추정가격 10억원 이상인 폐기물처리용역 평가기준을 적용하여 "
    "종합평점이 85점 이상인 자를 낙찰자로 결정합니다."
)
SIMPLE_DUAL = (
    "나. 인천광역시 예규 제484호(2024.12.04. 시행) 및 제488호(2025.12.24. 시행)에 "
    "따라 「인천광역시 일반용역 적격심사 세부기준」 [별표 1] 일반용역 적격심사 "
    "세부기준 2. 추정가격 10억원 미만 5억원 이상인 일반용역(단순노무용역 적용)의 "
    "평가기준을 적용하여 종합평점이 95점 이상인 자를 낙찰자로 결정합니다."
)


def _judge(paragraph: str, notice_date: date | None = None):
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    segments = [TextSegment("입찰공고문.hwp", "문단 1", paragraph)]
    return judge_notice_texts(segments, notice_date=notice_date)


def _expect_rule_key(verdict, expected: str) -> None:
    """규칙 키를 비교합니다. gitleaks 의 key=value 오탐을 피하려고 변수로 받습니다."""
    assert verdict.rule_key == expected


def test_waste_488_edition_reuses_484_rule_id() -> None:
    """별표 2 후속 판은 값이 같아 새 규칙 ID 없이 제484호 규칙 하나만 남습니다."""
    from src.app.services.evaluation_rules import LOCAL_RULES

    waste = [
        rule for rule in LOCAL_RULES if rule.region_code == "28" and rule.service_type == "WASTE"
    ]
    assert [rule.rule_id for rule in waste] == [INCHEON_WASTE]
    rule = waste[0]
    assert rule.effective_date == "2024-12-04"
    assert rule.superseded_date is None
    assert rule.lwlt_rate == Decimal("87.745")
    assert [str(band.lwlt_rate) for band in rule.price_bands] == [
        "87.745",
        "86.745",
        "85.495",
        "77.995",
    ]


def test_waste_edition_intervals_cover_488_without_new_rule() -> None:
    """시행 구간 메타데이터가 2025-12-24 이후 판을 같은 규칙 ID 에 잇습니다."""
    from src.app.services import evaluation_rules_local as local_rules

    intervals = getattr(local_rules, "INCHEON_WASTE_EDITION_INTERVALS", None)
    assert intervals is not None
    assert intervals == (("2024-12-04", "2025-12-24"), ("2025-12-24", None))
    assert getattr(local_rules, "INCHEON_WASTE_RULE_ID", None) == INCHEON_WASTE


def test_waste_488_citation_keeps_single_rule_key() -> None:
    """제488호를 인용한 폐기물 공고도 같은 규칙 키를 냅니다."""
    verdict = _judge(WASTE_488, date(2026, 2, 10))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, INCHEON_WASTE)


def test_waste_dual_citation_keeps_single_rule_key() -> None:
    """제484호·제488호를 함께 인용해도 폐기물 규칙은 하나입니다."""
    verdict = _judge(WASTE_DUAL, date(2026, 2, 10))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, INCHEON_WASTE)


def test_waste_notice_date_keeps_same_rule_across_editions() -> None:
    """폐기물 공고는 공고일이 2025-12-24 전후 어느 쪽이어도 같은 규칙입니다."""
    before = _judge(WASTE_NO_CITATION, date(2025, 6, 10))
    after = _judge(WASTE_NO_CITATION, date(2026, 2, 10))

    assert before.verdict == "qualification"
    assert after.verdict == "qualification"
    _expect_rule_key(before, INCHEON_WASTE)
    _expect_rule_key(after, INCHEON_WASTE)


def test_general_notice_before_current_edition_selects_484() -> None:
    """예규 번호가 없어도 공고일이 2025-12-24 이전이면 제484호 판을 고릅니다."""
    verdict = _judge(GENERAL_NO_CITATION, date(2025, 11, 10))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, INCHEON_OLD_GENERAL)


def test_general_484_citation_selects_484() -> None:
    """제484호를 인용하면 공고일과 무관하게 제484호 판을 고릅니다."""
    verdict = _judge(GENERAL_484, date(2025, 11, 10))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, INCHEON_OLD_GENERAL)


def test_general_dual_citation_prefers_current_edition() -> None:
    """제484호·제488호를 함께 인용하면 현행 인용(제488호)을 우선합니다."""
    verdict = _judge(GENERAL_DUAL, date(2025, 11, 10))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, INCHEON_GENERAL)


def test_general_notice_after_current_edition_selects_488() -> None:
    """공고일이 2025-12-24 이후면 제488호 판을 고릅니다."""
    verdict = _judge(GENERAL_NO_CITATION, date(2026, 2, 10))

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, INCHEON_GENERAL)


def test_general_no_notice_date_keeps_current_edition() -> None:
    """공고일이 없으면 종전처럼 현행 판을 고릅니다."""
    verdict = _judge(GENERAL_NO_CITATION)

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, INCHEON_GENERAL)


def test_simple_labor_dual_citation_prefers_current_edition() -> None:
    """단순노무도 제484호·제488호를 함께 인용하면 현행 판을 고릅니다."""
    verdict = _judge(SIMPLE_DUAL)

    assert verdict.verdict == "qualification"
    _expect_rule_key(verdict, INCHEON_SIMPLE)


def test_488_annex_one_values_unchanged_by_edition() -> None:
    """제488호 별표 1 일반·단순노무 값이 원문(4ae4aff8b521 hwp)과 같습니다."""
    from src.app.services.evaluation_rules import LOCAL_RULES, resolve_score_params

    general = next(rule for rule in LOCAL_RULES if rule.rule_id == INCHEON_GENERAL)
    assert [str(band.lwlt_rate) for band in general.price_bands] == [
        "87.745",
        "86.745",
        "85.495",
        "77.995",
        "72.995",
    ]
    over_30 = resolve_score_params(general, Decimal("4000000000"), None, None)
    assert over_30.max_price_score == Decimal("30")
    assert over_30.multiplier == Decimal("1")
    assert over_30.pass_threshold == Decimal("85")

    simple = next(rule for rule in LOCAL_RULES if rule.rule_id == INCHEON_SIMPLE)
    simple_band = resolve_score_params(simple, Decimal("300000000"), None, None)
    assert simple_band.max_price_score == Decimal("70")
    assert simple_band.multiplier == Decimal("20")
    assert simple_band.pass_threshold == Decimal("95")
    assert simple.lwlt_rate == Decimal("87.745")
