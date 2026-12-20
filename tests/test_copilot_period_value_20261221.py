"""계약기간 값 추출 회귀 시험.

4개 업종 정답 세트에서 드러난 계약기간 값 불일치 세 유형을 합성 문장으로
고정합니다. 괄호로 명시한 일수, 슬래시 날짜 범위, 12의 배수 개월 환산을
다룹니다.
"""

from decimal import Decimal

import pytest

from src.app.services.attachments.extract import TextUnit
from src.app.services.copilot.risk_scan import scan_risks


def _period_findings(*texts: str) -> list:
    units = [TextUnit("para", index, text) for index, text in enumerate(texts)]
    findings = scan_risks(units, contract_kind="service", contract_scope="national")
    return [finding for finding in findings if finding.clause == "period"]


def test_period_prefers_parenthesized_day_count_over_range_days() -> None:
    findings = _period_findings("가. 용역기간 : 2026.10.20. ~ 2027.08.31.(315일)")

    assert len(findings) == 1
    assert findings[0].value == Decimal("315")


def test_period_reads_slash_date_range_with_leap_year() -> None:
    findings = _period_findings("- 총 용역기간 : 2027/01/01 ~ 2028/12/31 (24개월)")

    assert len(findings) == 1
    assert findings[0].value == Decimal("731")


@pytest.mark.parametrize(
    ("text", "expected_days"),
    [
        ("□ 용역기간 : 계약체결일로부터 12개월", "365"),
        ("용역기간 : 착수일로부터 24개월", "730"),
        ("용역기간 : 착수일로부터 18개월", "540"),
        ("용역기간 : 착수일로부터 6개월", "180"),
    ],
)
def test_period_converts_full_year_months_to_calendar_year_days(
    text: str, expected_days: str
) -> None:
    findings = _period_findings(text)

    assert len(findings) == 1
    assert findings[0].value == Decimal(expected_days)
