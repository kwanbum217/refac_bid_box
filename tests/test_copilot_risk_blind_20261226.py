"""처음 보는 공고 24건 눈가림 판정에서 확인한 오탐·미탐 회귀 시험 (2026-12-26).

각 문장은 원문 그대로의 표현을 옮긴 것이며, 공고번호나 기관명에 기대지 않는 일반
규칙만 확인합니다. DB·Redis·네트워크에 닿지 않는 단위 시험입니다.
"""

from __future__ import annotations

import pytest

from src.app.core.config import settings
from src.app.services.attachments.extract import TextUnit
from src.app.services.copilot.risk_scan import scan_risks


@pytest.fixture(autouse=True)
def _industry_clauses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED", True)


def _clauses(sentence: str) -> set[str]:
    units = [TextUnit(unit_type="paragraph", index=0, text=sentence)]
    found = scan_risks(units, contract_kind="service", contract_scope="local")
    return {finding.clause for finding in found}


POSITIVE_CASES = (
    (
        "unilateral_change",
        "예산의 삭감이나 감액되었을 경우 계약을 해지하거나 용역 물량의 조정 및 계약금액을 "
        "변경할 수 있으며, 이 경우 계약상대자(업체)는 어떠한 손해배상이나 이의제기 등을 "
        "할 수 없습니다.",
    ),
    (
        "unilateral_change",
        "명시되지 아니한 사항이라도 ‘갑’이 원활한 관리운영을 위하여 필요하다고 인정하여 "  # noqa: RUF001 - 원문 표기
        "지시하는 사항은 이의 없이 이행하여야 한다.",
    ),
    (
        "unilateral_termination",
        "“발주부서”의 사정으로 시설관리 업무를 계속 수행할 필요가 없게 된 경우에는 "
        "“발주부서”는 관계규정에 따라 계약을 해지할 수 있다.",
    ),
    (
        "unilateral_termination",
        "과업수행 중 공공부분 정규직 전환정책에 따른 근로자의 신분 변동이 전부 발생 할 "
        "경우 발주기관은 계약상대자와의 계약을 해지 할수 있다.",
    ),
    (
        "unilateral_termination",
        "발주처가 직영 또는 제3자에게 위탁하고자 할 경우, 계약상대자에 대하여 1개월 전에 "
        "서면 통보로 본 계약을 해지할 수 있다.",
    ),
    (
        "liability_shift",
        "작업 중에 발생한 인명 및 제반사고 등 안전관리상 발생되는 사고에 대한 일체의 "
        "민․형사상 책임은 전적으로 “을”이 진다.",  # noqa: RUF001 - 원문 표기
    ),
    (
        "payment_deduction",
        "과업을 부실 또는 부당하게 하는 경우 발주처는 계약상대자에게 용역이행 대가를 "
        "지급하지 않을 수 있고, 계약상대자는 이에 이의를 제기할 수 없다.",
    ),
)

NEGATIVE_CASES = (
    ("defect_liability", "하자보수 대상은 2027년 1월 1일 이후 설치한 시설물로 한다."),
    ("defect_liability", "하자보수기간 중에는 3개월 주기로 점검하여 결과를 보고한다."),
    (
        "liability_shift",
        "종사자의 안전 확보 의무를 성실히 이행하여야 하며, 이를 해태하여 발생한 모든 사고에 "
        "대하여 책임을 집니다.",
    ),
    (
        "unilateral_termination",
        "객관적으로 명백한 발주자의 불가피한 사정이 발생한 때에는 계약을 해제 또는 해지할 수 있다.",
    ),
    (
        "unilateral_change",
        "계약상대자는 과업지시서에 따라 과업을 수행하여야 하며, 임의로 과업을 축소하거나 "
        "조정․변경하여 시행할 수 없다.",  # noqa: RUF001 - 원문 표기
    ),
    (
        "extra_compensation",
        "조세당국이 계약자에게 부담하는 모든 제세공과금을 계약자가 부담하며, 이행하지 "
        "못함으로서 계약자에게 부과되는 모든 벌과금, 가산세에 대하여 책임을 진다.",
    ),
    (
        "liability_shift",
        "현장관리자 또는 소속근로자가 업무 수행 중 발생시킨 사고에 대해서는 계약상대자가 "
        "책임을 진다.",
    ),
    (
        "liability_shift",
        "계약상대자의 귀책사유 및 과실이나 부주의로 인하여 제3자에게 손해를 입힌 경우 "
        "민·형사상 일체의 손해배상책임을 진다.",
    ),
    (
        "liability_shift",
        "의무사항을 이행하지 않아 안전사고 발생할 경우 그에 따라 발생하는 법령상의 모든 "
        "책임을 지며 이의를 제기하지 않는다.",
    ),
    (
        "staff_replacement",
        "부적격자가 있을 경우에는 교체 등을 요구할 수 있으며, 계약상대자는 이를 적극 "
        "검토하여야 한다.",
    ),
)


@pytest.mark.parametrize(("clause", "sentence"), POSITIVE_CASES)
def test_blind_review_misses_are_detected(clause: str, sentence: str) -> None:
    assert clause in _clauses(sentence)


@pytest.mark.parametrize(("clause", "sentence"), NEGATIVE_CASES)
def test_blind_review_false_positives_are_ignored(clause: str, sentence: str) -> None:
    assert clause not in _clauses(sentence)


def test_list_heading_with_unspecified_reduction_is_detected() -> None:
    texts = (
        "① 아래의 경우 공단은 용역 대금 지급액 중 일정 금액을 감액할 수 있음",
        "1. 용역원의 무단결근이 확인된 경우에 적용한다.",
    )
    units = [TextUnit(unit_type="paragraph", index=i, text=t) for i, t in enumerate(texts)]
    found = scan_risks(units, contract_kind="service", contract_scope="local")
    assert "payment_deduction" in {finding.clause for finding in found}


# 뜻의 구성 요소(주체, 사유, 행위)마다 표본 40건에 없는 표현으로 만든 문장입니다.
COMPONENT_POSITIVES = (
    ("unilateral_termination", "수요처의 방침 변경이 있는 때에는 본 계약이 해제될 수 있다."),
    ("unilateral_termination", "본원의 사업 폐지 시 위탁계약을 해지할 수 있습니다."),
    ("unilateral_termination", "위탁기관이 직영 전환을 결정하면 계약을 해지할 수 있다."),
    ("unilateral_change", "발주청의 사정에 따라 투입 인원을 감축할 수 있다."),
    ("unilateral_change", "근무 수량이 증감되는 경우 수탁자는 이를 수용해야 한다."),
    ("unilateral_change", "과업서에 기재되지 않은 사항이라도 감독관이 지시하면 따라야 한다."),
    ("payment_deduction", "근무자가 결근한 날의 노무비는 기성에서 공제한다."),
    ("payment_deduction", "인원이 미달된 기간의 용역비는 지급하지 아니한다."),
    ("liability_shift", "현장에서 생긴 모든 피해는 수탁자가 일체의 책임을 진다."),
    ("staff_replacement", "발주청이 해당 용역원의 교체를 요청하면 따라야 한다."),
)

COMPONENT_NEGATIVES = (
    ("unilateral_termination", "수요처의 방침 변경이 있는 때에는 협의하여 계약을 해지할 수 있다."),
    ("unilateral_termination", "수탁자의 사정으로 업무를 못 하는 경우 최고 후 해제할 수 있다."),
    ("unilateral_change", "발주청의 사정이 있더라도 상호 합의로만 투입 인원을 변경할 수 있다."),
    ("unilateral_change", "물가변동으로 계약금액이 조정되는 경우 수탁자는 이에 따라야 한다."),
    (
        "unilateral_change",
        "착수 서류가 더 필요하다고 판단되어 추가 요구 시 용역업체는 응하여야 한다.",
    ),
    ("unilateral_change", "평가 일정은 센터 사정에 따라 변경될 수 있다."),
    ("payment_deduction", "결원이 생겨도 보험료 사후정산에 따라 계약금액을 감액한다."),
    ("liability_shift", "수탁자의 과실로 생긴 모든 피해는 수탁자가 일체의 책임을 진다."),
    ("staff_replacement", "노후한 장비는 수탁자에게 교체를 요구할 수 있으며 즉시 따라야 한다."),
    ("staff_replacement", "결원이 생기면 지체 없이 대체인력을 투입하여야 한다."),
)


@pytest.mark.parametrize(("clause", "sentence"), COMPONENT_POSITIVES)
def test_unseen_wording_is_detected(clause: str, sentence: str) -> None:
    assert clause in _clauses(sentence)


@pytest.mark.parametrize(("clause", "sentence"), COMPONENT_NEGATIVES)
def test_opposite_meaning_is_ignored(clause: str, sentence: str) -> None:
    assert clause not in _clauses(sentence)


def test_rule_version_is_bumped() -> None:
    from src.app.services.copilot.risk_scan import RULE_VERSION

    assert RULE_VERSION == "v4"
