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


# 3차 보정(판정 기준 3판). 뜻 묶음마다 표본에 없는 표현과 반대 뜻 문장입니다.
ROUND3_POSITIVES = (
    ("unilateral_change", "수탁자는 추가 대가 없이 부대 업무를 수행하여야 한다."),
    ("unilateral_change", "누락된 작업도 감독관 지시로 수행하며 그 경비는 수급인이 부담한다."),
    ("unilateral_change", "휴일 근무를 부여할 수 있고 수탁자는 이를 따라야 한다."),
    ("unilateral_change", "행사 시 발주처가 근무시간 연장을 요청하면 수탁자는 협조하여야 한다."),
    ("unilateral_change", "본교 사정에 따라 근무시간은 조정될 수 있다."),
    (
        "unilateral_change",
        "과업서에 명시되지 않은 사항은 이견이 있을 때 발주기관의 의견을 따른다.",
    ),
    ("unilateral_change", "현장 실정에 따라 증감할 수 있으며 수급인은 이의를 제기할 수 없다."),
    ("unilateral_change", "직영 전환 시 발주처는 용역 범위를 변경할 수 있다."),
    ("unilateral_termination", "발주처는 최고 없이 본 계약을 해지할 수 있다."),
    ("unilateral_termination", "수탁자가 업무 지시에 따르지 않으면 계약을 해제할 수 있다."),
    ("unilateral_termination", "만족도 평가에서 낮은 평가를 받으면 계약을 해지할 수 있다."),
    ("unilateral_termination", "해운대구가 계약을 해지하고자 할 때에는 7일 전에 통보한다."),
    ("unilateral_termination", "소속 외 근로자의 정규직으로 전환 시 계약해지 가능"),
    ("extra_compensation", "손해액 산정이 어려우면 입찰금액의 5%를 배상한다."),
    (
        "extra_compensation",
        "지체상금 부과 외에 대체 처리에 든 모든 비용을 계약상대자에게 부담시킨다.",
    ),
    ("liability_shift", "경비 근무 중 모든 사고의 책임은 수탁자가 진다."),
    ("payment_deduction", "감액 요구를 받으면 수탁자는 이의 없이 이에 응하여야 한다."),
)

ROUND3_NEGATIVES = (
    ("unilateral_termination", "업무 지시에 3회 이상 불응한 경우 계약을 해지할 수 있다."),
    ("unilateral_change", "예산 확정에 따라 발주처 사정으로 용역 기간이 변동될 수 있다."),
    ("unilateral_change", "계약 조항의 해석에 이견이 있으면 발주기관의 의견에 따른다."),
    ("unilateral_change", "업무 중 변동사항은 즉시 보고하고 발주처 지시에 따라야 한다."),
    ("unilateral_change", "과업서에 기재되지 않은 사항이라도 감독관이 지시하면 따라야 한다."),
    (
        "unilateral_change",
        "투입 인원은 발주처 사정에 따라 변경할 수 있으며 금액은 월간 지급액에서 정산한다.",
    ),
    ("unilateral_change", "하자로 인한 재시공은 추가 비용 없이 수행하여야 한다."),
    ("unilateral_change", "계약 해석에 이견이 있으면 법원의 해석에 따른다."),
    ("unilateral_change", "준공 후 평가 자료 제출을 요구하면 수탁자는 이에 응하여야 한다."),
    (
        "unilateral_termination",
        "계약이 중도 해지된 때에는 수탁자는 시설 현황을 성실히 인수인계하여야 한다.",
    ),
    (
        "unilateral_termination",
        "업무 지시에 따르지 않아 시정 요구를 하였음에도 고치지 않으면 계약을 해지할 수 있다.",
    ),
    (
        "unilateral_termination",
        "발주처와 수탁자 쌍방은 계약을 해지하고자 할 때에는 1개월 전에 통보한다.",
    ),
    ("staff_replacement", "발주처 직영이 필요하면 고용인원 감소를 요청할 수 있다."),
    ("staff_replacement", "시설이 늘어 인원 충원이 필요하면 협의하여 설계변경을 요청할 것"),
)


@pytest.mark.parametrize(("clause", "sentence"), ROUND3_POSITIVES)
def test_round3_wording_is_detected(clause: str, sentence: str) -> None:
    assert clause in _clauses(sentence)


@pytest.mark.parametrize(("clause", "sentence"), ROUND3_NEGATIVES)
def test_round3_opposite_meaning_is_ignored(clause: str, sentence: str) -> None:
    assert clause not in _clauses(sentence)


def test_termination_reason_list_across_units_is_detected() -> None:
    texts = (
        "ㅇ 발주기관은 다음에 해당하는 사유가 생긴 때에는 계약을 해제 또는 해지할 수 있음",
        "- 태만으로 본 기관의 지시사항을 따르지 않은 경우",
    )
    units = [TextUnit(unit_type="paragraph", index=i, text=t) for i, t in enumerate(texts)]
    found = scan_risks(units, contract_kind="service", contract_scope="local")
    assert "unilateral_termination" in {finding.clause for finding in found}


def test_termination_reason_list_with_cure_step_is_ignored() -> None:
    texts = (
        "ㅇ 시정 요구 후에도 다음에 해당하면 계약을 해지할 수 있음",
        "- 본 기관의 지시사항을 따르지 않은 경우",
    )
    units = [TextUnit(unit_type="paragraph", index=i, text=t) for i, t in enumerate(texts)]
    found = scan_risks(units, contract_kind="service", contract_scope="local")
    assert "unilateral_termination" not in {finding.clause for finding in found}


@pytest.mark.parametrize(
    ("sentence", "months"),
    [
        ("하자담보책임기간은 2025년 1월 1일부터 2027년 12월 31일까지로 한다.", 36),
        ("하자담보책임기간: 2027.1.1.~2027.12.31.", 12),
        ("하자보수 기간은 2027-03-01 ~ 2029-02-28 이다.", 24),
    ],
)
def test_warranty_date_range_is_read_as_months(sentence: str, months: int) -> None:
    units = [TextUnit(unit_type="paragraph", index=0, text=sentence)]
    found = scan_risks(units, contract_kind="service", contract_scope="local")
    assert [f.value for f in found if f.clause == "defect_liability"] == [months]


def test_rule_version_is_bumped() -> None:
    from src.app.services.copilot.risk_scan import RULE_VERSION

    assert RULE_VERSION == "v4"


# 저장 공고 전수 비교에서 확인한 과업 일방 변경 오탐 유형입니다. 표본과 다른 표현도 함께 둡니다.
CHANGE_FALSE_POSITIVES = (
    "기재되지 않은 일도 필요하다고 인정하여 지시하면 이유 없이 이행하여야 한다.",
    "명시되지 아니한 사항이라도 ‘갑’이 원활한 관리운영을 위하여 필요하다고 인정하여 "  # noqa: RUF001 - 원문 표기
    "지시하는 사항은 이의 없이 이행하여야 한다.",
    "시방서에 기재되지 않은 사항이라도 감독관이 필요하다고 판단하여 요구하는 업무는 "
    "이유 없이 따라야 하며, 경미한 사항의 자재는 수급인이 부담한다.",
    "사업물량은 발주처 사정에 따라 증감될 수 있으며 용역대가는 실제 처리한 물량으로 정산 처리한다.",
    "발주기관의 사정으로 계약기간을 조정할 경우 계약상대자는 응하여야 하며 "
    "대가는 해당 시점을 기준으로 정산한다.",
    "발주기관의 필요에 따라 근무인원이 변경될 수 있으며 대가는 실제 근무일수에 따라 지급한다.",
    "인쇄 원고 수록매체의 내용을 발주기관이 변경할 필요가 있을 경우에는 이를 변경할 수 있다.",
    "납품 전 시안 결과 수정사항이 발생하면 발주기관의 요구를 수용하여야 한다.",
    "위탁자가 추가 청소장비 투입을 요구하면 수탁자는 이를 수용하여야 한다.",
    "판매점은 발주기관이 지정하며 필요에 따라 증감할 수 있다.",
    "발주기관은 수급인이 제안한 작업 계획을 예산의 범위 안에서 조정할 수 있다.",
)


@pytest.mark.parametrize("sentence", CHANGE_FALSE_POSITIVES)
def test_round4_change_false_positive_is_ignored(sentence: str) -> None:
    assert "unilateral_change" not in _clauses(sentence)


CHANGE_STILL_DETECTED = (
    "발주기관의 사정에 따라 근무시간 및 근무인원을 조정할 수 있다.",
    "발주기관의 사정에 의하여 계약기간을 조정할 수 있다.",
    "명시되지 않은 사항이라도 발주기관이 필요하다고 인정하여 근무시간을 연장 지시하면 "
    "이의 없이 이행하여야 한다.",
    "발주기관의 사정에 따라 물량이 증감될 수 있으며 실제 처리한 물량으로 정산하되 "
    "계약상대자는 이의를 제기할 수 없다.",
    "발주기관은 필요하다고 인정하는 경우 인력과 장비를 추가 확보하도록 요구할 수 있으며 "
    "계약상대자는 이에 따라야 한다.",
)


@pytest.mark.parametrize("sentence", CHANGE_STILL_DETECTED)
def test_round4_real_change_is_still_detected(sentence: str) -> None:
    assert "unilateral_change" in _clauses(sentence)
