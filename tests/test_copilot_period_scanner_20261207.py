"""기간 조건문과 띄어 쓴 표 머리글을 확인합니다."""

from __future__ import annotations

from decimal import Decimal

from src.app.services.attachments.extract import TextUnit


def _period_findings(*texts: str) -> list:
    from src.app.services.copilot.risk_scan import scan_risks

    units = [TextUnit("page", index, text) for index, text in enumerate(texts, start=1)]
    return [
        finding
        for finding in scan_risks(units, contract_kind="service", contract_scope="national")
        if finding.clause == "period"
    ]


def test_month_duration_inside_condition_is_not_contract_period() -> None:
    findings = _period_findings(
        "계약기간이 월 중에 개시되거나 중도에 해지되어 용역 일수가 1개월 미만일 경우"
    )

    assert findings == []


def test_spaced_period_heading_carries_date_range_from_next_paragraph() -> None:
    findings = _period_findings("과 업 기 간", "2027. 1. 1. ~ 2027. 12. 31. (12개월)")

    assert len(findings) == 1
    assert findings[0].value == Decimal("365")
