"""업종 조항 5개 규칙 정밀도 시험(2026-12-03).

라벨러 A·B 98건 실측에서 드러난 위양성(대금 삭감 오검출)과 미검출(일방 해지,
인력 교체)을 규칙 보정으로 줄였는지 확인합니다. 새 심볼은 기준 코드에서 수집
오류가 나지 않도록 함수 안에서 import 합니다.
"""

from __future__ import annotations

import pytest

from src.app.services.attachments.extract import TextUnit

INDUSTRY_CLAUSES = (
    "staff_replacement",
    "unilateral_termination",
    "payment_deduction",
    "liability_shift",
    "extra_compensation",
)

# 98건 재스캔에서 A·B 모두 양성이 아닌데 잡히던 대표 문장입니다.
FALSE_POSITIVE_TEXTS = (
    "낙찰자가 면세사업자인 경우 낙찰금액에서 부가가치세 상당액을 차감한 금액을 계약금액으로 합니다.",
    "비영리법인인 경우 이윤은 설계시 적용된 비율만큼 차감한 금액을 계약금액으로 합니다.",
    "계약금액이 감액된 경우에는 이에 상응하는 금액의 계약보증금을 반환해야 한다.",
    "지체된 경우에는 갑은 지체 일수 1일에 대하여 계약 금액의 1.25/1000에 해당하는 "
    "지체배상금을 을에게 지급할 물품대금에서 공제 징수할 수 있다.",
    "국민건강보험료 등 사후정산 결과 미달하는 보험료는 감액 정산한다.",
    "4대 보험료와 원천세를 공제한 금액을 지급한다.",
    "실제 투입 일수에 따라 기성금을 지급한다.",
)

# 98건에서 A·B 모두 양성이었으나 규칙이 놓친 대표 문장입니다.
MISSED_CASES = (
    (
        "unilateral_termination",
        "다음 각 호에 해당하는 경우 갑은 계약을 해지할 수 있으며, "
        "갑은 그에 따른 일체의 배상 책임을 지지 아니한다.",
        "high",
    ),
    (
        "unilateral_termination",
        "계약 해지로 인한 일체의 배상책임을 지지 않는다.",
        "high",
    ),
    (
        "unilateral_termination",
        "계약 해지·해제로 발생하는 손해에 대하여 계약상대자는 민·형사상 책임 및 "
        "보상을 요구하지 못한다.",
        "high",
    ),
    (
        "unilateral_termination",
        "갑은 을의 동의 없이 계약을 해제·해지할 수 있다.",
        "caution",
    ),
    (
        "staff_replacement",
        "발주자 요구 시 근로자를 즉시 교체한다.",
        "caution",
    ),
    (
        "staff_replacement",
        "용역 수행에 부적당하다고 판단되어 교체 요구 시 즉시 새로운 적임자로 교체한다.",
        "caution",
    ),
    (
        "staff_replacement",
        "종업원의 불성실한 태도로 인원교체 요청이 있을 시 즉시 이행한다.",
        "caution",
    ),
)

# 지침 5장의 해당 아님 예시와 98건 밖 정상 문장입니다. 어떤 업종 조항도 잡히면 안 됩니다.
GOLD_NEGATIVE_TEXTS = (
    "근로자 본인이 퇴사하는 경우 후임자 인수인계를 실시한다.",
    "파견근로자와 사용사업주가 근로계약을 체결하는 경우 파견을 종료한다.",
    "업체는 투입 인력의 자격 변동을 발주기관에 통보한다.",
    "부정당업자 제재를 받은 경우 계약을 해지한다.",
    "당사자 쌍방의 합의로 계약을 해지할 수 있다.",
    "업체가 정당한 사유 없이 계약을 이행하지 않으면 최고 후 해지할 수 있다.",
    "보험료는 사후정산하여 다음 기성금에서 정산한다.",
    "업체는 근로기준법, 산업안전보건법 등 관계 법령을 준수하여야 한다.",
    "업체는 근로자의 임금·4대 보험을 성실히 이행하여야 한다.",
    "업체의 고의 또는 과실로 발생한 손해를 배상한다.",
    "근로자 산업재해에 대비하여 보험에 가입한다.",
    "계약보증금을 계약금액의 10%로 한다.",
    "지체상금은 계약금액의 1천분의 1.5로 한다.",
    "하자보수보증금을 계약금액의 3%로 납부한다.",
    "계약 위반 시 계약보증금을 몰취한다.",
    "투입 인력은 발주기관과 협의하여 배치한다.",
    "발주기관이 무상으로 제공하는 장비와 시설은 계약 종료 시 반납하여야 한다.",
)

BASE_TEXTS = (
    "지체상금은 계약금액의 1천분의 1.5로 한다.",
    "하자보수 기간은 2년으로 한다.",
    "계약기간은 착수일로부터 30일로 한다.",
    "발주기관은 필요하다고 인정하는 경우 추가 비용 없이 과업을 변경할 수 있다.",
    "최근 3년 이내 10억원 이상 실적을 보유하여야 한다.",
)
BASE_CLAUSES = {
    "delay_penalty",
    "defect_liability",
    "period",
    "unilateral_change",
    "performance_limit",
}


def _units(*texts: str) -> list[TextUnit]:
    return [TextUnit("page", index, text) for index, text in enumerate(texts, start=1)]


def _scan(texts: list[TextUnit]) -> list:
    from src.app.services.copilot.risk_scan import scan_risks

    return scan_risks(texts, contract_kind="service", contract_scope="national")


def _industry(findings: list) -> list:
    return [finding for finding in findings if finding.clause in INDUSTRY_CLAUSES]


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


@pytest.mark.parametrize("sentence", FALSE_POSITIVE_TEXTS)
def test_normal_amount_or_equipment_sentence_is_not_industry_clause(
    industry_flag, sentence: str
) -> None:
    industry_flag(True)

    assert _industry(_scan(_units(sentence))) == []


@pytest.mark.parametrize(("clause", "sentence", "level"), MISSED_CASES)
def test_missed_gold_sentence_is_found_with_level(
    industry_flag, clause: str, sentence: str, level: str
) -> None:
    industry_flag(True)

    matched = [
        finding for finding in _industry(_scan(_units(sentence))) if finding.clause == clause
    ]

    assert len(matched) == 1, [finding.clause for finding in _industry(_scan(_units(sentence)))]
    assert matched[0].level == level
    assert matched[0].quote == sentence


@pytest.mark.parametrize("sentence", GOLD_NEGATIVE_TEXTS)
def test_gold_negative_sentence_is_not_industry_clause(industry_flag, sentence: str) -> None:
    industry_flag(True)

    assert _industry(_scan(_units(sentence))) == []


def test_precision_rules_keep_existing_five_when_flag_off(industry_flag) -> None:
    texts = _units(*BASE_TEXTS, *FALSE_POSITIVE_TEXTS, *(case[1] for case in MISSED_CASES))

    industry_flag(False)
    off = _scan(texts)
    industry_flag(True)
    on = _scan(texts)

    assert _industry(off) == []
    assert {finding.clause for finding in off} == BASE_CLAUSES
    assert [(finding.clause, finding.level, finding.quote) for finding in off] == [
        (finding.clause, finding.level, finding.quote)
        for finding in on
        if finding.clause not in INDUSTRY_CLAUSES
    ]
