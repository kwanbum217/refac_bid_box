"""업종 정답 세트에서 놓친 독소조항 3건의 규칙을 고정합니다."""

from __future__ import annotations

from decimal import Decimal


def _scan(text: str, *, baselines: dict | None = None):
    from src.app.services.attachments.extract import TextUnit
    from src.app.services.copilot import risk_scan

    return risk_scan.scan_risks(
        [TextUnit(unit_type="text", index=0, text=text)],
        contract_kind="service",
        contract_scope="national",
        baselines=baselines or {},
    )


def test_delay_penalty_catches_jiche_baesanggeum_rate() -> None:
    text = (
        "제11조(지체배상금) “을”은 용역의 기한을 엄수하여야 하며 지체된 경우에는 "
        "“갑”은 지체 일수 1일에 대하여 계약 금액의 1.25/1000에 해당하는 지체배상금을 "
        "“을”에게 지급할 물품(용역)대금에서 공제 징수할 수 있다."
    )

    findings = _scan(
        text,
        baselines={("delay_penalty", "national", "service"): Decimal("5")},
    )

    delay = [finding for finding in findings if finding.clause == "delay_penalty"]
    assert len(delay) == 1
    assert delay[0].value == Decimal("1.25")
    assert delay[0].quote == text


def test_delay_penalty_synonym_without_rate_is_not_flagged() -> None:
    findings = _scan("최근 3개월 이내에 지체배상금 부과 사실이 있는 업체는 참가할 수 없다.")

    assert [finding for finding in findings if finding.clause == "delay_penalty"] == []


def test_period_catches_abbreviated_full_year_range_in_garbled_text() -> None:
    findings = _scan("4 2027.1.1. ~ 12.31. (1 )")

    periods = [finding for finding in findings if finding.clause == "period"]
    assert len(periods) == 1
    assert periods[0].value == Decimal("365")


def test_period_ignores_schedule_range_with_abbreviated_end_year() -> None:
    findings = _scan("10 2026.11.11.( ) ~ 11.16.( )")

    assert [finding for finding in findings if finding.clause == "period"] == []


def test_period_ignores_explicit_year_range_without_anchor() -> None:
    findings = _scan("2027. 1. 1. ~ 2027. 12. 31. (12개월)")

    assert [finding for finding in findings if finding.clause == "period"] == []


def test_unilateral_change_catches_confirmed_budget_amount_change(monkeypatch) -> None:
    from src.app.services.copilot import risk_scan

    monkeypatch.setattr(risk_scan, "industry_clauses_enabled", lambda: True)
    text = "＊ 2027년 확정 예산의 범위 내에서 계약금액을 변경(조정)할 수 있습니다."  # noqa: RUF001

    findings = _scan(text)

    change = [finding for finding in findings if finding.clause == "unilateral_change"]
    assert len(change) == 1
    assert change[0].level == "caution"
    assert change[0].quote == text


def test_unilateral_change_ignores_negotiation_adjustment_clause(monkeypatch) -> None:
    from src.app.services.copilot import risk_scan

    monkeypatch.setattr(risk_scan, "industry_clauses_enabled", lambda: True)
    text = (
        "- 협상대상자가 제안한 내용을 가감하는 경우에는 그 가감되는 내용에 상당하는 금액을 "
        "당해 사업예산 범위 내에서 조정하여 계약금액을 결정할 수 있음"
    )

    findings = _scan(text)

    assert [finding for finding in findings if finding.clause == "unilateral_change"] == []


def test_unilateral_change_ignores_budget_amount_period_adjustment_fragment(monkeypatch) -> None:
    from src.app.services.copilot import risk_scan

    monkeypatch.setattr(risk_scan, "industry_clauses_enabled", lambda: True)
    text = "확정예산의 범위 내에서 계약금액 및 계약기간 등은 조정될 수 있음."

    findings = _scan(text)

    assert [finding for finding in findings if finding.clause == "unilateral_change"] == []


def test_unilateral_change_ignores_statutory_budget_clause(monkeypatch) -> None:
    from src.app.services.copilot import risk_scan

    monkeypatch.setattr(risk_scan, "industry_clauses_enabled", lambda: True)
    text = (
        "※ 본 계약은 지방자치단체를 당사자로 하는 계약에 관한 법률 제23조에 따른 "
        "회계연도 개시 전 계약으로, 예산이 확정되지 않은 경우 계약을 체결할 수 없으며 "
        "발주예산과 다르게 예산이 확정된 경우 확정예산의 범위 내에서 계약금액을 "
        "조정할 수 있음."
    )

    findings = _scan(text)

    assert [finding for finding in findings if finding.clause == "unilateral_change"] == []
