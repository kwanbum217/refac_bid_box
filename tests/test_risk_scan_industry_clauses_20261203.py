"""서비스 4개 업종 과업지시서 불리한 조항 5개 규칙 스캔 시험(2026-12-03).

플래그 `COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED` 가 꺼져 있으면 기존 5개 조항
결과가 그대로이고, 켰을 때만 새 조항이 스캔 결과와 02 카드에 나타나는지
확인합니다. 새 심볼은 기준 코드에서 수집 오류가 나지 않도록 함수 안에서
import 합니다.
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

# 기존 시험(tests/test_copilot_risk_scan_20261201.py)과 같은 입력 형태를 씁니다.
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

POSITIVE_CASES = (
    (
        "staff_replacement",
        "사업수행자는 인력의 교체를 요구할 수 있고 공급자는 즉시 이에 응하여야 한다.",
        "caution",
    ),
    (
        "staff_replacement",
        "인력 교체 요구에 대하여 상당한 이유가 없는 한 이에 응하여야 한다.",
        "info",
    ),
    (
        "unilateral_termination",
        "발주기관은 사전 통지 없이 계약을 즉시 해지할 수 있다.",
        "caution",
    ),
    (
        "unilateral_termination",
        "발주기관은 즉시 해지할 수 있으며 이로 인하여 발생한 일체의 배상책임을 지지 아니한다.",
        "high",
    ),
    (
        "payment_deduction",
        "계약상대자의 귀책사유로 용역대가의 삭감이 필요할 경우 정산 처리할 수 있으며 "
        "이의를 제기할 수 없다.",
        "high",
    ),
    (
        "payment_deduction",
        "결원이 발생한 경우 결원 일수에 해당하는 대가를 공제한다.",
        "caution",
    ),
    (
        "liability_shift",
        "계약상대자는 원인여하를 불문하고 발주기관에 발생한 손해를 배상하여야 한다.",
        "high",
    ),
    (
        "liability_shift",
        "발주기관은 용역 수행과 관련하여 발생한 일체의 배상책임을 지지 아니한다.",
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
)
INDUSTRY_TEXTS = tuple(case[1] for case in POSITIVE_CASES)

# 법령상 의무, 보험료 사후정산, 발주처 무상 제공처럼 정상인 문장은 잡지 않습니다.
NEGATIVE_TEXTS = (
    "국민건강보험료 등 사후정산 결과 미달하는 보험료는 감액 정산한다.",
    "용역수행자는 근로기준법 등 법령상의 모든 책임을 지며 근로조건을 준수하여야 한다.",
    "발주기관이 무상으로 제공하는 장비와 시설은 계약 종료 시 반납하여야 한다.",
    "계약상대자의 귀책사유가 있는 경우 발주기관은 계약을 해지할 수 있다.",
    "계약금액은 물가 변동에 따라 조정할 수 있다.",
    "투입 인력은 발주기관과 협의하여 배치한다.",
    "계약상대자는 고의 또는 중대한 과실이 있는 경우 손해를 배상하여야 한다.",
    "계약보증금은 계약 종료 후 반환한다.",
)


def _units(*texts: str) -> list[TextUnit]:
    return [TextUnit("page", index, text) for index, text in enumerate(texts, start=1)]


def _scan(texts: list[TextUnit]) -> list:
    from src.app.services.copilot.risk_scan import scan_risks

    return scan_risks(texts, contract_kind="service", contract_scope="national")


def _industry(findings: list) -> list:
    return [finding for finding in findings if finding.clause in INDUSTRY_CLAUSES]


@pytest.fixture
def industry_flag(monkeypatch):
    """설정 객체의 업종 조항 플래그를 시험 중에 바꿉니다."""

    from src.app.core.config import settings

    def _set(value: bool) -> None:
        monkeypatch.setattr(
            settings,
            "COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED",
            value,
            raising=False,
        )

    return _set


def test_industry_flag_default_is_false() -> None:
    from src.app.core.config import settings

    assert getattr(settings, "COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED", False) is False


@pytest.mark.parametrize(("clause", "sentence", "level"), POSITIVE_CASES)
def test_industry_clause_is_found_with_level(
    industry_flag, clause: str, sentence: str, level: str
) -> None:
    industry_flag(True)

    matched = [
        finding for finding in _industry(_scan(_units(sentence))) if finding.clause == clause
    ]

    assert len(matched) == 1, [finding.clause for finding in _scan(_units(sentence))]
    finding = matched[0]
    assert finding.level == level
    assert finding.value is None
    assert finding.message
    assert finding.quote == sentence
    assert finding.method == "rule"


@pytest.mark.parametrize("sentence", NEGATIVE_TEXTS)
def test_normal_or_statutory_sentence_is_not_industry_clause(industry_flag, sentence: str) -> None:
    industry_flag(True)

    assert _industry(_scan(_units(sentence))) == []


def test_all_five_industry_clauses_appear_together(industry_flag) -> None:
    industry_flag(True)

    findings = _industry(_scan(_units(*INDUSTRY_TEXTS)))

    assert {finding.clause for finding in findings} == set(INDUSTRY_CLAUSES)


def test_flag_off_keeps_existing_five_results(industry_flag) -> None:
    texts = _units(*BASE_TEXTS, *INDUSTRY_TEXTS)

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


def _finding_row(clause: str, level: str):
    from src.app.services.copilot.risk_scan import RiskFinding

    return RiskFinding(
        clause=clause,
        value=None,
        unit="",
        baseline=None,
        level=level,
        location={"unit_type": "page", "index": 1},
        quote=f"{clause} 문구",
    )


NOTICE = {"bid_ntce_no": "R26BK00000123", "bid_ntce_ord": "000"}
COMPUTED_AT = "2026-12-03T10:00:00+09:00"


def test_card_hides_industry_clauses_when_flag_off(industry_flag) -> None:
    from src.app.services.copilot import cards

    industry_flag(False)
    rows = [_finding_row("delay_penalty", "high"), _finding_row("staff_replacement", "caution")]

    card = cards._risk_card(NOTICE, 1, COMPUTED_AT, findings=rows)

    keys = {item["key"] for item in card["items"]}
    assert "staff_replacement" not in keys
    assert keys == {"risk_scan"}
    term_keys = {item["key"] for item in card["contract_terms"]}
    assert "staff_replacement" not in term_keys
    assert term_keys == {"delay_penalty"}


def test_card_shows_industry_clauses_when_flag_on(industry_flag, monkeypatch) -> None:
    from src.app.core.config import settings
    from src.app.services.copilot import cards
    from src.app.services.copilot.risk_scan import INDUSTRY_CLAUSES

    industry_flag(True)
    # 노출 목록 기본값은 채점 통과 조항뿐이다. 이 시험은 카드 표시 경로를 보므로 전부 연다.
    monkeypatch.setattr(
        settings, "COPILOT_RISK_INDUSTRY_CLAUSES_VISIBLE", ",".join(INDUSTRY_CLAUSES)
    )
    findings = _scan(_units(*INDUSTRY_TEXTS))

    card = cards._risk_card(NOTICE, 1, COMPUTED_AT, findings=findings)

    assert card["status"] == "ready"
    keys = {item["key"] for item in card["items"]}
    assert set(INDUSTRY_CLAUSES) <= keys
