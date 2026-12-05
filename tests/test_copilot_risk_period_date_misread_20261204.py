"""납기·계약기간 규칙이 달력 날짜의 일(day)을 기간 일수로 읽지 않는지 확인합니다.

실기 화면에서 '2027년 1월 1일부터 2028년 12월 31일까지' 문장이 31일로
표시된 결함을 고정합니다. 날짜 범위는 종료일을 포함한 일수로 계산하고,
날짜의 일(day)만 있는 문장은 기간 발견을 만들지 않아야 합니다.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.app.services.attachments.extract import TextUnit


def _units(*texts: str) -> list[TextUnit]:
    return [TextUnit("page", index, text) for index, text in enumerate(texts, start=1)]


def _period_findings(*texts: str) -> list:
    from src.app.services.copilot.risk_scan import scan_risks

    findings = scan_risks(_units(*texts), contract_kind="service", contract_scope="national")
    return [finding for finding in findings if finding.clause == "period"]


def test_contract_date_range_counts_inclusive_days() -> None:
    findings = _period_findings("본 용역 계약기간은 2027년 1월 1일부터 2028년 12월 31일까지 한다.")

    assert len(findings) == 1
    assert findings[0].value == Decimal("731")
    assert findings[0].unit == "days"


@pytest.mark.parametrize(
    ("sentence", "expected_days"),
    [
        ("사업은 착수일로부터 90일 이내에 완료하여야 한다.", "90"),
        ("계약기간은 계약일로부터 120일로 한다.", "120"),
        ("계약기간은 착수일로부터 30일간 연장한다.", "30"),
        ("계약기간은 45일이다.", "45"),
    ],
)
def test_plain_period_durations_survive(sentence: str, expected_days: str) -> None:
    findings = _period_findings(sentence)

    assert len(findings) == 1
    assert findings[0].value == Decimal(expected_days)


def test_date_range_with_extra_duration_uses_range_days() -> None:
    findings = _period_findings(
        "계약기간은 2027년 1월 1일부터 2028년 12월 31일까지이며 착수일로부터 30일 이내에 착수한다."
    )

    assert len(findings) == 1
    assert findings[0].value == Decimal("731")


def test_open_started_period_is_found_without_day_duration() -> None:
    # 시작일이 미정이고 종료일만 적은 문구는 기간 조항으로 검출하되, 종료일의
    # 일(day)을 기간 일수로 읽지 않습니다.
    findings = _period_findings("계약기간: 계약일로부터 2026년 12월 31일까지")

    assert len(findings) == 1
    assert findings[0].value is None
    assert findings[0].value != Decimal("31")


@pytest.mark.parametrize(
    "sentence",
    [
        "계약기간은 2026년 12월 31일까지이다.",
        "계약기간은 2026. 12. 31.까지이다.",
        "계약기간은 2026.12.31.까지이다.",
        "계약기간은 2026-12-31까지이다.",
        "계약기간은 12월 31일까지이다.",
        "계약기간은 2026년12월31일까지이다.",
    ],
)
def test_date_day_is_not_a_period_duration(sentence: str) -> None:
    assert _period_findings(sentence) == []


def test_invalid_date_range_makes_no_period_finding() -> None:
    assert _period_findings("계약기간은 2027년 13월 1일부터 2028년 12월 31일까지 한다.") == []


@pytest.mark.parametrize(
    "sentence",
    [
        "계약기간 동안 매월 10일에 정산한다.",
        "계약기간은 매월 1일과 15일에 보고서를 제출한다.",
        "계약기간은 매달 25일에 대금을 지급한다.",
        "계약기간은 2026년 12월 31일까지이며 매월 10일에 정산한다.",
        "계약기간은 매월 10일, 20일에 점검한다.",
    ],
)
def test_recurring_month_day_is_not_a_period_duration(sentence: str) -> None:
    assert _period_findings(sentence) == []


@pytest.mark.parametrize(
    ("sentence", "expected_days"),
    [
        ("계약기간은 2026년 1월부터 90일 이내에 착수한다.", "90"),
        ("계약기간은 1개월 30일이다.", "30"),
    ],
)
def test_month_context_keeps_real_durations(sentence: str, expected_days: str) -> None:
    findings = _period_findings(sentence)

    assert len(findings) == 1
    assert findings[0].value == Decimal(expected_days)


def test_start_date_without_end_marker_is_not_read_as_day_count() -> None:
    findings = _period_findings(
        "계약기간은 2027년 1월 1일부터 2028년 12월 31일을 종료일로 하는 기간으로 하며 별도의 연장은 불가하다."
    )

    assert findings == []


@pytest.mark.parametrize(
    "sentence",
    [
        "계약 기간 : 20 년 월 일 ~ 20 년 월 일",
        "계약기간 : 26 년 월 일 ~ 27 년 월 일",
    ],
)
def test_unfilled_form_date_is_not_a_period_duration(sentence: str) -> None:
    # 월·일 칸이 비어 있는 서식의 연도(20 년)를 20년 기간으로 환산하지 않습니다.
    assert _period_findings(sentence) == []


def test_calendar_date_with_month_duration_counts_months() -> None:
    # 날짜의 월·일(3월 1일)을 기간 일수로 읽지 않고, 개월 단위 기간만 일수로
    # 환산합니다(1개월 30일).
    findings = _period_findings("용역기간은 2027년 3월 1일부터 6개월이다.")

    assert len(findings) == 1
    assert findings[0].value == Decimal("180")


@pytest.mark.parametrize("between", ["담당자 문의 연락", "비고", "참고"])
def test_period_heading_does_not_reach_date_after_unrelated_cell(between: str) -> None:
    # 표 머리글 줄에서 다른 칸을 건너뛰어 날짜까지 잇지 않습니다. 기간 머리글은
    # 바로 다음 단위가 날짜·기간 값일 때만 이어 붙이므로, 짧은 무관 문구가 끼면
    # 뒤에 나온 날짜를 계약기간으로 읽지 않습니다.
    findings = _period_findings("용역기간", between, "2027. 1. 1.", "~2027. 12. 31.")

    assert findings == []


def test_period_heading_reaches_date_in_next_cell() -> None:
    findings = _period_findings("용역기간", "2027. 1. 1.", "~2027. 12. 31.")

    assert len(findings) == 1
    assert findings[0].value == Decimal("365")
