"""정한 업무 범위 안의 초과근무 비용 문구는 과업 일방 변경으로 표시하지 않습니다(2026-12-27 사용자 결정)."""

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
        "단,\U000f0852계약상대자\U000f0853이 본 계약서에서 정한 도급범위의 업무수행을 위하여 초과근무를 할 "
        "경우에는 \U000f0852발주기관\U000f0853에게 어떠한 명목으로도 비용을 추가로 청구할 수 없다.",
        "단, “을”이 본 계약서에서 정한 도급범위의 업무수행을 위하여 초과근무를 할 경우에는 "
        "“갑”에게 어떠한 명목으로도 비용을 추가로 청구할 수 없다.",
        "③ 단, 용역업체가 본 시방서에서 정한 업무의 수행을 위하여 초과근무를 할 경우에도 추가 "
        "비용을 청구할 수 없다.",
        "초과근무를 할 경우에는 “갑”에게 어떠한 명목으로도 비용을 추가로 청구할 수 없다.",
    ],
)
def test_overtime_for_agreed_work_is_not_unilateral_change(text, monkeypatch) -> None:
    assert not _has_change(text, monkeypatch)


@pytest.mark.parametrize(
    "text",
    [
        "발주기관의 지시로 초과근무를 하여도 비용을 추가로 청구할 수 없다.",
        "본 계약서에서 정한 업무 외에 추가 업무를 수행하는 경우에도 비용을 청구할 수 없다.",
        "본 계약서에서 정한 업무수행을 위하여 초과근무를 할 경우에는 발주기관이 요구한 추가 업무를 "
        "포함하여 비용을 청구할 수 없다.",
        "본 계약서에서 정한 업무수행을 위하여 초과근무를 할 경우 비용을 추가로 청구할 수 없으며, "
        "발주처의 사정에 따라 과업 범위를 변경할 수 있고 이의를 제기할 수 없다.",
        "정한 도급범위의 업무수행을 위하여 초과근무를 할 경우 비용을 청구할 수 없으며, 발주기관은 "
        "과업내용을 변경할 수 있다.",
        "계약상대자는 정한 업무 수행을 위하여 초과근무를 할 경우 비용을 청구할 수 없으며, "
        "발주기관의 지시에 따라 업무를 추가할 수 있다.",
        "정한 업무수행을 위하여 초과근무를 할 경우에는 비용을 청구할 수 없으며 발주기관이 요구하는 "
        "추가 업무도 수행하여야 한다.",
        "발주기관의 지시에 따라 정한 업무 수행을 위하여 초과근무를 할 경우 비용을 청구할 수 없다.",
        "정한 업무수행을 위하여 초과근무를 할 경우 비용을 청구할 수 없으며 발주기관이 업무를 "
        "중단시킬 수 있다.",
        "본 계약서에서 정한 업무수행을 위하여 초과근무를 할 경우 비용을 청구할 수 없으며 "
        "발주기관이 업무를 폐지할 수 있다.",
        "발주기관의 사정으로 본 계약서에서 정한 업무수행을 위하여 초과근무를 할 경우 비용을 청구할 "
        "수 없다.",
        "본 계약서에서 정한 업무수행을 위하여 초과근무를 할 경우 발주기관이 정한 다른 업무를 "
        "포함하여 비용을 청구할 수 없다.",
    ],
)
def test_extra_work_beyond_contract_is_still_reported(text, monkeypatch) -> None:
    assert _has_change(text, monkeypatch)
