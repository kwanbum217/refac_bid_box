from __future__ import annotations

from types import SimpleNamespace


def _finding(clause: str):
    from src.app.services.copilot.risk_scan import RULE_VERSION

    return SimpleNamespace(clause=clause, rule_version=RULE_VERSION)


def test_only_gold_passing_industry_clauses_are_visible_by_default(monkeypatch) -> None:
    from src.app.core.config import settings
    from src.app.services.copilot.cards import _visible_findings

    monkeypatch.setattr(settings, "COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED", True)
    monkeypatch.setattr(
        settings,
        "COPILOT_RISK_INDUSTRY_CLAUSES_VISIBLE",
        "unilateral_termination,extra_compensation",
    )
    clauses = [
        "unilateral_change",
        "staff_replacement",
        "unilateral_termination",
        "payment_deduction",
        "liability_shift",
        "extra_compensation",
    ]

    visible = [f.clause for f in _visible_findings([_finding(c) for c in clauses])]

    # 2026-12-04 검수 정답 세트에서 문턱을 넘은 업종 조항은 일방 해지·추가 변상뿐이다.
    assert visible == ["unilateral_change", "unilateral_termination", "extra_compensation"]


def test_flag_off_hides_every_industry_clause(monkeypatch) -> None:
    from src.app.core.config import settings
    from src.app.services.copilot.cards import _visible_findings

    monkeypatch.setattr(settings, "COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED", False)
    monkeypatch.setattr(settings, "COPILOT_RISK_INDUSTRY_CLAUSES_VISIBLE", "unilateral_termination")

    visible = [
        f.clause
        for f in _visible_findings(
            [_finding("unilateral_termination"), _finding("unilateral_change")]
        )
    ]

    assert visible == ["unilateral_change"]


def test_unknown_names_in_visible_list_are_ignored(monkeypatch) -> None:
    from src.app.core.config import settings
    from src.app.services.copilot.risk_scan import visible_industry_clauses

    monkeypatch.setattr(
        settings, "COPILOT_RISK_INDUSTRY_CLAUSES_VISIBLE", " extra_compensation, period ,nope,"
    )

    assert visible_industry_clauses() == frozenset({"extra_compensation"})


def test_hidden_industry_clause_is_not_counted_as_high_risk(monkeypatch) -> None:
    from src.app.core.config import settings
    from src.app.services.copilot.risk_findings import count_high, high_risk_phrase

    monkeypatch.setattr(settings, "COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED", True)
    monkeypatch.setattr(settings, "COPILOT_RISK_INDUSTRY_CLAUSES_VISIBLE", "extra_compensation")
    hidden = SimpleNamespace(clause="staff_replacement", level="high")
    shown = SimpleNamespace(clause="extra_compensation", level="high")

    # 채점 미달 조항이 목록 칩 '리스크 높음' 건수와 요약 문구에 새면 숨긴 의미가 없다.
    assert count_high([hidden]) == 0
    assert high_risk_phrase([hidden]) is None
    assert count_high([hidden, shown]) == 1
