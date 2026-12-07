"""
tests/test_manual_eval_pin_lwlt_guard_20261207.py

수기심사 재분류 고정에서 공고 낙찰하한율이 고정 별표의 구간 하한율과 다르면 점수를 내지
않고 수기심사 차단을 유지하는지 검증합니다. 2026-12-07 표본 120건 검수에서 불일치 11건 중
9건이 이 차이로 드러났습니다.
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from tests.test_manual_eval_reclass_pin_20261207 import (
    GG_GENERAL_RULE_ID,
    MANUAL_EVALUATION,
    _manual_raw,
    _set_pin,
)


def _reclass(rule_key: str):
    return SimpleNamespace(verdict="qualification", rule_key=rule_key)


def test_announced_rate_conflict_keeps_manual_block(monkeypatch) -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    _set_pin(monkeypatch, True)
    raw = _manual_raw(presmpt_prce="400000000", lwlt_rate="84.245")
    result = resolve_evaluation_rule_from_raw_data(
        "Servc", raw, method_reclass=_reclass(GG_GENERAL_RULE_ID)
    )

    assert result.is_blocked is True
    assert result.block_reason_code == MANUAL_EVALUATION
    assert result.method_reclass_source is None
    assert "하한율" in (result.block_reason_message or "")


def test_matching_announced_rate_still_calculates(monkeypatch) -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    _set_pin(monkeypatch, True)
    raw = _manual_raw(presmpt_prce="400000000", lwlt_rate="86.745")
    result = resolve_evaluation_rule_from_raw_data(
        "Servc", raw, method_reclass=_reclass(GG_GENERAL_RULE_ID)
    )

    assert result.is_blocked is False
    assert result.rule is not None
    assert result.rule.rule_id == GG_GENERAL_RULE_ID
    assert result.effective_lwlt_rate == Decimal("86.745")


def test_missing_announced_rate_uses_band_rate(monkeypatch) -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    _set_pin(monkeypatch, True)
    raw = _manual_raw(presmpt_prce="400000000", lwlt_rate="")
    result = resolve_evaluation_rule_from_raw_data(
        "Servc", raw, method_reclass=_reclass(GG_GENERAL_RULE_ID)
    )

    assert result.is_blocked is False
    assert result.rule is not None
    assert result.rule.rule_id == GG_GENERAL_RULE_ID


def test_flag_off_conflict_is_unchanged_manual_block(monkeypatch) -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    _set_pin(monkeypatch, False)
    raw = _manual_raw(presmpt_prce="400000000", lwlt_rate="84.245")
    result = resolve_evaluation_rule_from_raw_data(
        "Servc", raw, method_reclass=_reclass(GG_GENERAL_RULE_ID)
    )

    assert result.is_blocked is True
    assert result.block_reason_code == MANUAL_EVALUATION
