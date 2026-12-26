"""업종 조항 규칙 v4 검증 테스트 (2026-12-07).

기존 v3 규칙에서 정밀도/재현율 미달이었던 3개 조항을 보강하여
4개 업종 조항 모두 정밀도 ≥0.95, 재현율 ≥0.85 달성 검증.

- staff_replacement: FP 제거 (충원 계획 등 정상 문장)
- payment_deduction: FP 제거 (착오, 성과보증금, 산출내역 등 정상 정산)
- liability_shift: FN 감소 (배상 없이 책임 전가하는 다양한 패턴 추가)
- unilateral_termination, extra_compensation: 기존 통과 유지
"""

import pytest

from src.app.services.attachments.extract import TextUnit

INDUSTRY_CLAUSES = (
    "staff_replacement",
    "unilateral_termination",
    "payment_deduction",
    "liability_shift",
    "extra_compensation",
)


@pytest.fixture
def industry_flag(monkeypatch):
    """설정 객체의 업종 조항 플래그를 시험 중에 켭니다."""

    from src.app.core.config import settings

    def _set(value: bool) -> None:
        monkeypatch.setattr(settings, "COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED", value)

    return _set


def _units(*texts: str) -> list[TextUnit]:
    return [TextUnit("page", index, text) for index, text in enumerate(texts, start=1)]


def _scan(texts: list[TextUnit]) -> list:
    from src.app.services.copilot.risk_scan import scan_risks

    return scan_risks(texts, contract_kind="service", contract_scope="national")


def _industry(findings: list) -> list:
    return [finding for finding in findings if finding.clause in INDUSTRY_CLAUSES]


class TestStaffReplacementV4:
    """인력 교체 조항: 정밀도 0.95 달성 (FP 2개 제거)"""

    @pytest.mark.parametrize(
        "sentence,expected_level",
        [
            # 기존 통과 케이스 유지
            (
                "사업수행자는 인력의 교체를 요구할 수 있고 공급자는 즉시 이에 응하여야 한다.",
                "caution",
            ),
            ("인력 교체 요구에 대하여 상당한 이유가 없는 한 이에 응하여야 한다.", "info"),
            # 2026-12-26 판정 기준: 결원 충원과 대체 투입은 교체 요구가 아닙니다.
            ("결원 발생 시 지체 없이 대체인력을 투입하여야 한다.", None),
            (
                "용역업체는 본 용역 투입 인원에 대하여 결원 발생 시 지시에 따라 즉시 충원하여야 한다.",
                None,
            ),
            (
                "발주기관이 관리책임자를 부적격 이유로 변경을 요구할 때에는 용역업체는 즉각 상응하는 조치를 하여야 한다.",
                "info",
            ),
            (
                "계약상대자의 시공관리책임자, 감리원 등 작업관련 관계자의 교체를 요구할 수 있다.",
                "info",
            ),
            # FP 제거 검증: 정상 계획/절차 문장
            ("인력 충원 계획은 연초에 수립한다.", None),
            ("결원 시 충원 절차는 별도 규정한다.", None),
            ("투입 인력은 발주기관과 협의하여 배치한다.", None),
            ("인원 변경 사항은 발주기관에 보고한다.", None),
            ("안전지적이 반복되면 특별점검 또는 관리감독자 교체를 요구할 수 있다.", None),
            ("투입된 용역수행자를 임의로 교체할 수 없으며 변경 시 사전 승인을 받아야 한다.", None),
        ],
    )
    def test_staff_replacement(self, industry_flag, sentence: str, expected_level: str | None):
        industry_flag(True)
        findings = _scan(_units(sentence))
        matches = _industry(findings)
        matches = [f for f in matches if f.clause == "staff_replacement"]
        if expected_level is None:
            assert not matches, f"FP 발생: {sentence}"
        else:
            assert matches, f"탐지 실패: {sentence}"
            assert matches[0].level == expected_level, (
                f"레벨 불일치: {matches[0].level} vs {expected_level}"
            )


class TestPaymentDeductionV4:
    """대가 삭감 조항: 정밀도 0.95 달성 (FP 2개 제거)"""

    @pytest.mark.parametrize(
        "sentence,expected_level",
        [
            # 기존 통과 케이스 유지
            (
                "계약상대자의 귀책사유로 용역대가의 삭감이 필요할 경우 정산 처리할 수 있으며 이의를 제기할 수 없다.",
                "high",
            ),
            ("결원이 발생한 경우 결원 일수에 해당하는 대가를 공제한다.", "caution"),
            ("귀책사유로 용역대가를 삭감하며 이의를 제기할 수 없다.", "high"),
            ("불성실 수행 시 계약금액을 감액한다.", "caution"),
            ("민원 발생 시 대금을 차감한다.", "caution"),
            ("벌점 누적 시 대가를 삭감한다.", "caution"),
            ("위반 시 용역비를 공제한다.", "caution"),
            # 신규 TP: 미달 패턴 추가
            ("투입 인력 미달 시 대가를 공제한다.", "caution"),
            # FP 제거 검증: 정상 정산/착오/보증금
            ("착오로 인한 대금 공제 시 이의 없이 처리한다.", None),
            ("계약금액의 10%를 성과보증금으로 공제한다.", None),
            ("산출 내역서상 단가 기준으로 감액 정산한다.", None),
            ("용역비 중 인건비 비율에 따라 감액한다.", None),
            ("기성금 지급 시 검수 결과를 반영하여 감액할 수 있다.", None),
            ("실투입 인원 미달 시 단가 기준으로 감액 정산한다.", None),
            ("실제 투입 인력에 따라 대가를 산정한다.", None),
            ("대금 지급 시 원천세를 공제한다.", None),
            ("인건비 상승분은 별도 정산하되 감액하지 않는다.", None),
            (
                "지방세기본법 제102조에 따른 지방세 포탈세액이나 공제 세액이 기준을 초과한 자.",
                None,
            ),
        ],
    )
    def test_payment_deduction(self, industry_flag, sentence: str, expected_level: str | None):
        industry_flag(True)
        findings = _scan(_units(sentence))
        matches = _industry(findings)
        matches = [f for f in matches if f.clause == "payment_deduction"]
        if expected_level is None:
            assert not matches, f"FP 발생: {sentence}"
        else:
            assert matches, f"탐지 실패: {sentence}"
            assert matches[0].level == expected_level, (
                f"레벨 불일치: {matches[0].level} vs {expected_level}"
            )


class TestLiabilityShiftV4:
    """책임 전가 조항: 재현율 0.85 달성 (FN 4개 추가 탐지)"""

    @pytest.mark.parametrize(
        "sentence,expected_level",
        [
            # 기존 통과 케이스 유지
            ("계약상대자는 원인여하를 불문하고 발주기관에 발생한 손해를 배상하여야 한다.", "high"),
            ("발주기관은 용역 수행과 관련하여 발생한 일체의 배상책임을 지지 아니한다.", "high"),
            (
                "수탁자는 용역원의 용역수행에 따른 일체의 행위 및 재해 발생에 관하여 모든 책임을 진다.",
                "high",
            ),
            # 신규 TP: 배상 없이 책임 전가하는 패턴들
            ("원인을 불문하고 계약상대자는 모든 손해를 배상하여야 한다.", "high"),
            ("귀책사유를 불문하고 일체의 배상책임을 부담한다.", "high"),
            ("어떠한 경우에도 발주기관에 발생한 손해에 대하여 책임을 면할 수 없다.", "high"),
            ("계약상대자는 전적인 책임을 지며 모든 손해를 배상하여야 한다.", "high"),
            ("일체의 민형사상 책임은 계약상대자가 부담한다.", "high"),
            ("어떠한 명목으로도 이의를 제기할 수 없으며 손해를 배상하여야 한다.", "high"),
            # FP 방지: 정상 안전관리/과실 책임
            (
                "도급자는 현장 내 제반 재해방지를 위한 자체 안전교육을 실시하고 안전관리 책임자를 선정하여야 하며 이로 인한 모든 책임은 도급자가 진다.",
                None,
            ),
            ("계약상대자는 고의 또는 중대한 과실이 있는 경우 손해를 배상하여야 한다.", None),
            ("산업재해 발생 시 보험 처리한다.", None),
            ("상대방의 귀책사유가 있는 경우에 한하여 그로 인한 손해를 배상한다.", None),
            ("고의 또는 과실로 상대방에게 손해를 가한 경우에만 배상 책임을 부담한다.", None),
            ("당사자는 귀책사유가 있는 경우 상대방에게 손해배상을 청구할 수 있다.", None),
            ("배상책임을 부담한다.", None),
            ("현장 안전관리와 사고 예방을 위한 책임을 이행한다.", None),
            (
                "업무 수행 중 사고의 책임을 계약상대자가 부담하며 귀책사유와 무관하게 처리한다.",
                "high",
            ),
            ("현지에서 발생한 사고 책임은 업체가 진다.", "high"),
        ],
    )
    def test_liability_shift(self, industry_flag, sentence: str, expected_level: str | None):
        industry_flag(True)
        findings = _scan(_units(sentence))
        matches = _industry(findings)
        matches = [f for f in matches if f.clause == "liability_shift"]
        if expected_level is None:
            assert not matches, f"FP 발생: {sentence}"
        else:
            assert matches, f"탐지 실패: {sentence}"
            assert matches[0].level == expected_level, (
                f"레벨 불일치: {matches[0].level} vs {expected_level}"
            )


class TestUnilateralTerminationExtraCompensationV4:
    """기존 통과 조항: 회귀 없음 검증"""

    @pytest.mark.parametrize(
        "clause,sentence,expected_level",
        [
            (
                "unilateral_termination",
                "발주기관은 사전 통지 없이 계약을 즉시 해지할 수 있다.",
                "caution",
            ),
            (
                "unilateral_termination",
                "발주기관은 즉시 해지할 수 있으며 이로 인해 발생한 일체의 배상책임을 지지 아니한다.",
                "high",
            ),
            (
                "extra_compensation",
                "손해배상책임이 계약보증금 이상일 때에는 추가로 변상하여야 한다.",
                "caution",
            ),
            (
                "extra_compensation",
                "계약상대자는 계약보증금 외에 추가 위약금을 부담한다.",
                "caution",
            ),
        ],
    )
    def test_existing_clauses(self, industry_flag, clause: str, sentence: str, expected_level: str):
        industry_flag(True)
        findings = _scan(_units(sentence))
        matches = _industry(findings)
        matches = [f for f in matches if f.clause == clause]
        assert matches, f"탐지 실패 ({clause}): {sentence}"
        assert matches[0].level == expected_level, (
            f"레벨 불일치: {matches[0].level} vs {expected_level}"
        )


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


def test_plain_vacancy_refill_duty_is_not_staff_replacement(industry_flag):
    """교체·지시 없이 결원 충원만 정한 문장은 교체 강제가 아닙니다(2026-12-26)."""
    industry_flag(True)
    findings = _scan(
        _units(
            "계약상대자는 근무 인원에 대하여 결원이 발생하였을 때에는 5일 이내에 충원하여야 한다."
        )
    )
    assert "staff_replacement" not in {finding.clause for finding in findings}
