"""S-4 다문장 업종 조항 규칙 시험(2026-12-04).

설계 문서 7장 R1~R7(줄바꿈 정규화, 조항 머리글 상속, 문장 창, 어휘·게이트
확장, 제재 조치 결합과 제외 범위 축소, 추가 변상 무제한 패턴)을 98건에서
놓친 대표 문장으로 고정합니다. 새 심볼을 모듈 위에서 import 하지 않아
기준 코드에서도 수집 오류 없이 단언 실패로 떨어집니다.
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

# R4 인력 교체 게이트 확장 대상 문장입니다.
STAFF_GATE_CASES = (
    "발주기관이 관리책임자를 부적격 이유로 변경을 요구할 때에는 용역업체는 즉각 상응하는 조치를 하여야 한다.",
    "계약상대자의 시공관리책임자, 감리원 등 작업관련 관계자의 교체를 요구할 수 있다.",
)

# 정본 docs/design/copilot_risk_industry_gold_prompt_20261203.md 5.1: 인력 교체 조항은
# 발주기관이 교체를 요구할 때 응할 의무입니다. 교체 요구가 없는 결원 충원은 아닙니다.
VACANCY_REFILL_CASES = (
    "결원 발생 시 지체 없이 대체인력을 투입하여야 한다.",
    "용역업체는 본 용역 투입 인원에 대하여 결원 발생 시 지시에 따라 즉시 충원하여야 한다.",
)

# R1~R7 적용 뒤에도 잡히면 안 되는 정상 문장 15개입니다.
NORMAL_TEXTS = (
    "발주기관은 계약상대자에게 1개월 전에 사유를 통지하고 계약을 해지할 수 있다.",
    "당사자 쌍방의 합의로 계약을 해지할 수 있다.",
    "업체가 정당한 사유 없이 계약을 이행하지 않으면 최고 후 해지할 수 있다.",
    "부정당업자 제재를 받은 경우 계약을 해지한다.",
    "근로자 본인이 퇴사하는 경우 후임자 인수인계를 실시한다.",
    "파견근로자와 사용사업주가 근로계약을 체결하는 경우 파견을 종료한다.",
    "주차관리원은 주말·공휴일·대체공휴일에 근무할 수 있다.",
    "계약보증금은 계약금액의 10%로 납부한다.",
    "계약 위반 시 계약보증금을 몰취한다.",
    "업체는 투입 인력의 자격 변동을 발주기관에 통보한다.",
    "관리책임자는 운영시간 변경 시 발주기관에 통보한다.",
    "계약상대자의 귀책사유가 있는 경우 발주기관은 계약을 해지할 수 있다.",
    "국민건강보험료 등 사후정산 결과 미달하는 보험료는 감액 정산한다.",
    "업체는 근로자의 임금·4대 보험을 성실히 이행하여야 한다.",
    "지체상금은 계약금액의 1천분의 1.5로 한다.",
)


def _units(*texts: str, unit_type: str = "page") -> list[TextUnit]:
    return [TextUnit(unit_type, index, text) for index, text in enumerate(texts, start=1)]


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


def test_heading_unit_is_inherited_by_body_unit(industry_flag) -> None:
    """R2. `10. 계약의 해지` 머리글과 자동 해지 본문을 한 조항으로 봅니다."""
    industry_flag(True)
    units = [
        TextUnit("para", 117, "10. 계약의 해지"),
        TextUnit(
            "para",
            118,
            "○ 다음 각 호의 경우 재단은 계약을 해지할 수 있으며, 이 경우 재단은 "
            "계약해지 의사를 계약상대자에게 서면 통보하고 통보일로부터 7일 이후 "
            "계약은 자동 해지된다.",
        ),
    ]

    matched = [
        finding for finding in _industry(_scan(units)) if finding.clause == "unilateral_termination"
    ]

    assert len(matched) == 1, [finding.clause for finding in _industry(_scan(units))]
    assert matched[0].location["unit_type"] == "para"
    assert matched[0].location["index"] == 118
    assert "10. 계약의 해지" in matched[0].quote
    assert "자동 해지" in matched[0].quote


def test_sentence_window_combines_termination_and_immunity(industry_flag) -> None:
    """R3. 해지 문장과 두 문장 뒤 면책 문장을 창으로 결합합니다."""
    industry_flag(True)
    text = (
        "본 용역은 정책 환경 변화에 따라 계약기간 중이라도 계약의 전부 또는 일부를 "
        "변경·해지할 수 있습니다. "
        "이 경우 정산은 변경일까지 실제 수행한 용역에 대한 대가 지급에 한합니다. "
        "계약상대방은 일체의 추가 손해배상, 기대이익 등의 청구를 할 수 없으며, "
        "이에 대한 이의를 제기할 수 없습니다."
    )

    matched = [
        finding
        for finding in _industry(_scan(_units(text)))
        if finding.clause == "unilateral_termination"
    ]

    assert len(matched) == 1, [finding.clause for finding in _industry(_scan(_units(text)))]
    assert matched[0].level == "high"
    assert "변경·해지" in matched[0].quote
    assert "이의를 제기할 수 없" in matched[0].quote


def test_sanction_combination_is_unilateral_termination(industry_flag) -> None:
    """R5.1. 통지·최고 절차 없이 해지와 감액·환수를 함께 붙이면 잡습니다."""
    industry_flag(True)
    sentence = (
        "위 조건을 위반한 경우 대한상의는 계약 해지, 대금 감액·환수 등의 조치를 "
        "할 수 있으며, 위반한 자는 관계 법령에 따른 민·형사상 책임을 짐"
    )

    matched = [
        finding
        for finding in _industry(_scan(_units(sentence)))
        if finding.clause == "unilateral_termination"
    ]

    assert len(matched) == 1, [finding.clause for finding in _industry(_scan(_units(sentence)))]
    assert matched[0].level == "caution"


def test_exclusion_scope_keeps_separate_termination_clause(industry_flag) -> None:
    """R5.2. 입찰참가자격 제외어가 같은 문장의 벌점 해지 사유를 지우지 않습니다."""
    industry_flag(True)
    sentence = (
        "② 벌점이 누적 100점 이상인 경우 계약을 해지할 수 있으며, 벌점 누적의 "
        "원인이 된 행위가 관계 법령에서 정한 입찰참가자격 제한사유에 해당하는 "
        "경우에는 관계 법령이 정한 절차에 따라 입찰참가자격 제한 등의 조치를 "
        "취할 수 있다."
    )

    matched = [
        finding
        for finding in _industry(_scan(_units(sentence)))
        if finding.clause == "unilateral_termination"
    ]

    assert len(matched) == 1, [finding.clause for finding in _industry(_scan(_units(sentence)))]
    assert matched[0].level == "caution"


@pytest.mark.parametrize("sentence", STAFF_GATE_CASES)
def test_staff_replacement_gate_expansion(industry_flag, sentence: str) -> None:
    """R4. 대체·충원·변경 게이트도 사람 어휘와 함께면 인력 교체로 봅니다."""
    industry_flag(True)

    matched = [
        finding
        for finding in _industry(_scan(_units(sentence)))
        if finding.clause == "staff_replacement"
    ]

    assert len(matched) == 1, [finding.clause for finding in _industry(_scan(_units(sentence)))]


@pytest.mark.parametrize("sentence", VACANCY_REFILL_CASES)
def test_vacancy_refill_is_not_staff_replacement(industry_flag, sentence: str) -> None:
    """정본 5.1. 결원 충원·대체 투입은 인력 교체로 보지 않습니다."""
    industry_flag(True)

    clauses = [finding.clause for finding in _industry(_scan(_units(sentence)))]

    assert "staff_replacement" not in clauses


def test_substitute_holiday_is_not_staff_replacement(industry_flag) -> None:
    """R4 가드. 대체공휴일은 인력 교체가 아닙니다."""
    industry_flag(True)
    sentence = "주차관리원은 주말·공휴일·대체공휴일에 09:30~18:30 근무를 원칙으로 한다."

    assert _industry(_scan(_units(sentence))) == []


@pytest.mark.parametrize(
    "sentence",
    [
        "① 산업재해 발생 시 다음 각 호의 기준에 따라 위약벌을 부과할 수 있다.",
        "단, 배상금 상당액이 을에게 지급할 용역비를 초과할 경우에는 을은 지체 "
        "없이 그 초과하는 배상금을 갑에게 납부하여야 한다.",
    ],
)
def test_extra_compensation_penalty_and_uncapped(industry_flag, sentence: str) -> None:
    """R4·R6. 위약벌 부과와 용역비 초과 배상금 납부를 추가 변상으로 봅니다."""
    industry_flag(True)

    matched = [
        finding
        for finding in _industry(_scan(_units(sentence)))
        if finding.clause == "extra_compensation"
    ]

    assert len(matched) == 1, [finding.clause for finding in _industry(_scan(_units(sentence)))]
    assert matched[0].level == "caution"


@pytest.mark.parametrize("sentence", NORMAL_TEXTS)
def test_normal_sentence_is_not_industry_clause(industry_flag, sentence: str) -> None:
    """통지·최고·합의·본인 퇴사·대체공휴일·보증금 납부는 잡지 않습니다."""
    industry_flag(True)

    assert _industry(_scan(_units(sentence))) == []


def test_s4_rules_keep_existing_five_when_flag_off(industry_flag) -> None:
    """플래그가 꺼져 있으면 기존 5개 조항 결과가 그대로입니다."""
    texts = _units(
        *BASE_TEXTS,
        *STAFF_GATE_CASES,
        *NORMAL_TEXTS,
        "① 산업재해 발생 시 위약벌을 부과할 수 있다.",
    )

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


def test_line_wrap_restoration_finds_termination(industry_flag) -> None:
    """R1. 문장 중간 하드랩을 공백으로 이어 해지 조항을 복원합니다."""
    industry_flag(True)
    text = "제24조(계약해제 및 해지) 갑은 을의 동의 없이 본 계약을 해제 또는\n해지할 수 있다."

    matched = [
        finding
        for finding in _industry(_scan(_units(text)))
        if finding.clause == "unilateral_termination"
    ]

    assert len(matched) == 1, [finding.clause for finding in _industry(_scan(_units(text)))]
    assert matched[0].level == "caution"


def test_cell_unit_keeps_line_boundaries(industry_flag) -> None:
    """R1 가드. 표 셀은 줄바꿈을 합치지 않아 셀 경계를 유지합니다."""
    industry_flag(True)
    units = [TextUnit("cell", 1, "갑은 동의 없이\n해지할 수 있다.")]

    matched = [
        finding for finding in _industry(_scan(units)) if finding.clause == "unilateral_termination"
    ]

    assert len(matched) == 1
    # 셀은 줄바꿈을 합치지 않아 두 문장이 창에서 쉼표로 이어집니다.
    assert matched[0].quote == "갑은 동의 없이, 해지할 수 있다."
