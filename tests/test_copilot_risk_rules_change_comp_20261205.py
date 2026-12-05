"""일방 과업변경·추가 보상·책임 전가·일방 해지 규칙 개선 회귀 시험.

사람 검수 정답 세트(4개 업종 100공고)에서 드러난 미검출 유형을 문장 단위로
고정합니다. 발주처·수요기관·위탁자처럼 기관 이름이 달라도 발주기관 판단만으로
과업 내용이 바뀌는 문구, 비용 부담 없이 요구에 응하도록 강제하는 문구,
법령 위반에 손해배상액 납부를 붙이는 문구, 불가항력 사유로 사업·계약을 일방
취소하는 문구, 해지에 손해배상금 납부나 청구 포기를 붙이는 문구, 원인을 가리지
않고 재해 책임을 전부 지우는 문구를 잡는지 확인합니다. 정상 문장(협의 변경,
입찰보증금 산정, 선금 지급 한도, 지체상금 누적 해지, 귀책 기반 해지, 안전관리
의무)은 잡지 않는지도 함께 봅니다.
"""

from __future__ import annotations

import pytest

from src.app.services.copilot.risk_scan import (
    EXTRA_COMPENSATION,
    LIABILITY_SHIFT,
    UNILATERAL_CHANGE,
    UNILATERAL_TERMINATION,
    TextUnit,
    scan_risks,
)

POSITIVE_CASES = (
    (
        UNILATERAL_CHANGE,
        "발주처는 과업내용이 필요하다고 인정될 때에는 과업내용을 변경하여 요구할 수 있다.",
        "caution",
    ),
    (
        UNILATERAL_CHANGE,
        "본교의 사정으로 현장학습 일정이 변경될 때에는 학교의 추가비용 없이 지체 없이 이에 응하여야 함",
        "caution",
    ),
    (
        UNILATERAL_CHANGE,
        "발주기관의 요청으로 과업이 축소되거나 변경되는 경우 해당 계약금액만큼 감액하여 "
        "변경계약을 체결해야 함",
        "caution",
    ),
    (
        UNILATERAL_CHANGE,
        "지방의회 예산심의 결과에 따라 공고의 취소, 변경, 계약금액의 변경, 낙찰취소가 될 수 있음",
        "caution",
    ),
    (
        UNILATERAL_CHANGE,
        "위탁자의 기능축소 및 예산삭감 등으로 더 이상 용역수행이 불가능한 경우",
        "caution",
    ),
    (
        UNILATERAL_CHANGE,
        "신규 사업자 선정이 지체될 경우 같은 계약단가로 계약기간을 연장하여 수행하게 함",
        "caution",
    ),
    (
        EXTRA_COMPENSATION,
        "「국가를 당사자로 하는 계약에 관한 법률 시행령」 제4조의2 제1항 제2호 위반 시에 "
        "아래의 손해배상액을 납부토록 하겠습니다.",
        "caution",
    ),
    (
        UNILATERAL_TERMINATION,
        "감염위험이 있거나 테러위험, 천재지변 등 안전상의 심각한 위험이 있어 사업 일정이 "
        "불가능하다고 판단될 경우에는 비용의 부담없이 동 사업을 취소함",
        "caution",
    ),
    (
        UNILATERAL_TERMINATION,
        "위탁자는 계약을 해지할 수 있으며, 수탁자는 계약해지로 인한 손해배상금을 "
        "위탁자에게 납부하여야 한다.",
        "caution",
    ),
    (
        UNILATERAL_TERMINATION,
        "본 계약은 해지 및 해제되며, 계약의 해지로 발생하는 손해에 대해서는 계약상대자는 "
        "발주기관에게 민형사상 책임과 보상도 요구하지 못함",
        "high",
    ),
    (
        LIABILITY_SHIFT,
        "수탁자는 용역원의 용역수행에 따른 일체의 행위 및 재해 발생에 관하여 모든 책임을 진다.",
        "high",
    ),
)

# 협의로 바꾸는 정상 문구, 보증금·지체상금 산정, 귀책 기반 해지, 안전관리 의무,
# 법정 제재에 따른 해지는 독소조항이 아닙니다.
NEGATIVE_CASES = (
    (UNILATERAL_CHANGE, "과업내용은 발주기관과 협의하여 변경할 수 있다."),
    (UNILATERAL_CHANGE, "입찰 일정은 본교 사정에 따라 일부 변경될 수 있음"),
    (UNILATERAL_CHANGE, "계약금액은 물가 변동에 따라 조정할 수 있다."),
    (
        EXTRA_COMPENSATION,
        "입찰자가 아래에 해당하는 경우에는 입찰금액의 100분의 5이상의 입찰보증금을 "
        "납부하여야 합니다.",
    ),
    # 금액 비율만으로는 추가 변상을 잡지 않습니다. 아래 세 문장은 비율·당사자 표현은
    # 있으나 손해배상액 부과 문구가 아니므로 선금 지급·지체상금 누적 해지·담합 손해배상
    # 비율 서술로 봅니다.
    (
        EXTRA_COMPENSATION,
        "1) 계약상대자가 요청하는 경우 선금사용계획서에 근거하여 계약금액의 100분의 70을 "
        "초과하지 아니하는 범위에서 선금을 지급할 수 있음",
    ),
    (
        EXTRA_COMPENSATION,
        "'계약상대자'의 지체상금 누적액이 총 계약금액의 100분의 25이상일 경우 본 계약을 해지한다.",
    ),
    (
        EXTRA_COMPENSATION,
        "입찰자에게는 입찰금액의 100분의 5, 계약상대자에게는 계약금액의 100분의 10을 "
        "손해배상액으로 납부하게 한다.",
    ),
    (
        EXTRA_COMPENSATION,
        "매 지체일수마다 계약서에 정한 지체상금율을 계약금액에 곱하여 산출한 금액을 "
        "납부하여야 한다.",
    ),
    (UNILATERAL_TERMINATION, "계약상대자의 귀책사유가 있는 경우 발주기관은 계약을 해지할 수 있다."),
    (
        LIABILITY_SHIFT,
        "도급자는 현장 내 제반 재해방지를 위한 자체 안전교육을 실시하고 안전관리 책임자를 "
        "선정하여야 하며 이로 인한 모든 책임은 도급자가 진다.",
    ),
)


def _units(*texts: str) -> list[TextUnit]:
    return [TextUnit("page", index, text) for index, text in enumerate(texts, start=1)]


@pytest.fixture
def industry_flag(monkeypatch):
    from src.app.core.config import settings

    def _set(value: bool) -> None:
        monkeypatch.setattr(
            settings,
            "COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED",
            value,
            raising=False,
        )

    return _set


def _findings(texts: tuple[str, ...], clause: str) -> list:
    return [
        finding
        for finding in scan_risks(
            _units(*texts), contract_kind="service", contract_scope="national"
        )
        if finding.clause == clause
    ]


@pytest.mark.parametrize(("clause", "sentence", "level"), POSITIVE_CASES)
def test_unfair_clause_is_found(industry_flag, clause: str, sentence: str, level: str) -> None:
    industry_flag(True)

    found = _findings((sentence,), clause)

    assert len(found) == 1, [(finding.clause, finding.quote) for finding in found]
    assert found[0].level == level
    assert found[0].quote == sentence


@pytest.mark.parametrize(("clause", "sentence"), NEGATIVE_CASES)
def test_normal_clause_is_not_found(industry_flag, clause: str, sentence: str) -> None:
    industry_flag(True)

    assert _findings((sentence,), clause) == []


def test_four_clauses_are_found_in_one_notice(industry_flag) -> None:
    industry_flag(True)

    findings = scan_risks(
        _units(*(sentence for _, sentence, _ in POSITIVE_CASES)),
        contract_kind="service",
        contract_scope="national",
    )

    assert {UNILATERAL_CHANGE, EXTRA_COMPENSATION, UNILATERAL_TERMINATION, LIABILITY_SHIFT} <= {
        finding.clause for finding in findings
    }
