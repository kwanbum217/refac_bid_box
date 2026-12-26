"""예산 확정에 따른 조정 문구는 과업 일방 변경으로 표시하지 않습니다(2026-12-26 사용자 결정)."""

from __future__ import annotations

import pytest

from src.app.services.attachments.extract import TextUnit
from src.app.services.copilot import risk_scan


def _has_change(text: str, monkeypatch: pytest.MonkeyPatch) -> bool:
    monkeypatch.setattr(risk_scan, "industry_clauses_enabled", lambda: True)
    findings = risk_scan.scan_risks(
        [TextUnit(unit_type="text", index=0, text=text)],
        contract_kind="service",
        contract_scope="local",
    )
    return any(finding.clause == "unilateral_change" for finding in findings)


@pytest.mark.parametrize(
    "text",
    [
        "확정된 경우 확정예산의 범위 내에서 계약금액을 조정할 수 있습니다.",
        "2027년 확정 예산의 범위 내에서 계약금액을 변경(조정)할 수 있습니다.",
        "예산 확정 전의 계약으로 지방의회 예산 심의결과에 따라 확정예산의 범위 내에서 계약금액이 "
        "변경될 수 있고, 이 경우 계약상대자는 어떠한 손해배상이나 이의제기 등을 할 수 없습니다.",
        "지방의회 예산심의 결과에 따라 공고의 취소, 변경, 계약금액의 변경, 낙찰취소가 될 수 있음",
        "본 사업은 시의회 2027년도 예산 심의 결과에 따라 과업 변경(축소) 또는 취소될 수 있으며, "
        "2027년 예산 확정 이후 계약체결이 가능합니다.",
    ],
)
def test_budget_confirmation_notice_is_not_unilateral_change(text, monkeypatch) -> None:
    assert not _has_change(text, monkeypatch)


@pytest.mark.parametrize(
    "text",
    [
        "위탁자의 기능축소 및 예산삭감 등으로 더 이상 용역수행이 불가능한 경우",
        "예산 확정 이후에도 발주처의 사정에 따라 과업 범위를 변경할 수 있으며 "
        "계약상대자는 이의를 제기할 수 없다.",
        "발주처의 사정에 따라 근무시간은 변경될 수 있음.",
        "확정예산 범위 내에서 계약금액을 조정할 수 있으며, 발주처의 형편에 따라 물량을 증감할 수 "
        "있고 이의를 제기할 수 없다.",
        "확정예산 범위 내 계약금액 조정 가능하며, 추가 비용 없이 추가 업무를 수행하여야 한다.",
        "예산 확정 후 계약금액을 조정할 수 있으며, 명시되지 아니한 사항에 대하여 이견이 있는 경우 "
        "발주기관의 의견에 따른다.",
    ],
)
def test_other_change_causes_are_still_reported(text, monkeypatch) -> None:
    assert _has_change(text, monkeypatch)
