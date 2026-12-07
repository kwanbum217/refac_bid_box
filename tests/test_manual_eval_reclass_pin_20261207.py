"""
tests/test_manual_eval_reclass_pin_20261207.py

낙찰방법명이 '적격심사제-관리규정외 수기심사'(낙030001)인 용역 공고의 판별 순서를
검증합니다. 원래 이 표기는 3단계에서 무조건 MANUAL_EVALUATION 으로 차단되므로, 첨부
판정 엔진이 qualification 과 등록된 규칙 키를 함께 찾은 공고만 그 규칙으로 점수를
계산하도록 고정합니다.

- 기능 플래그(MANUAL_EVAL_RECLASS_PIN_ENABLED)는 기본 꺼짐이며, 꺼져 있으면 종전
  수기심사 차단이 그대로입니다.
- 플래그가 켜져도 규칙 키가 없거나 등록되지 않았거나, 판정이 qualification 이 아니거나,
  인용 별표의 추정가격 띠가 DB 값과 어긋나면 차단을 유지합니다.
- 고정된 규칙은 재분류 공고와 같은 근거 표기(method_reclass_source)를 남깁니다.

새 모듈·새 심볼 import 는 시험 함수 안에서 합니다. 기준 코드에서 수집 오류가 아니라
단언 실패가 되게 하기 위해서입니다.
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

MANUAL_EVALUATION = "MANUAL_EVALUATION"

MANUAL_METHOD_NAME = "적격심사제-관리규정외 수기심사"
GG_GENERAL_RULE_ID = "SERVC_LOCAL_GG_20250808_ATTACH_1_6"
PPS_DECLARED_UNDER_RULE_ID = "SERVC_QUAL_POST_20260526_ATTACH_06@under"
MOIS_TECH_BAND_RULE_ID = "SERVC_LOCAL_MOIS_TECH_20250701_1E_2E"
RECLASS_MARKER = "RECLASS_ATTACHMENT"


def _reclass(verdict: str = "qualification", rule_key: str | None = None):
    """저장소가 돌려주는 재분류 판정과 같은 모양의 값입니다."""
    return SimpleNamespace(verdict=verdict, rule_key=rule_key)


def _manual_raw(
    *,
    method_name: str = MANUAL_METHOD_NAME,
    method_code: str = "낙030001",
    service: str = "일반용역",
    presmpt_prce: object = "400000000",
    lwlt_rate: str = "87.745",
    announced: str = "2026-07-10 11:30:45",
    institution_name: str = "경기도",
) -> dict:
    """수기심사 공고의 raw_data 입니다. 낙찰방법명만 수기심사이고 나머지는 낙030001 과 같습니다."""
    raw = {
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": method_name,
        "sucsfbidMthdCd": method_code,
        "srvceDivNm": service,
        "sucsfbidLwltRate": lwlt_rate,
        "bidNtceDt": announced,
        "ntceInsttNm": institution_name,
        "dminsttNm": institution_name,
    }
    if presmpt_prce is not None:
        raw["presmptPrce"] = presmpt_prce
    return raw


def _set_pin(monkeypatch, enabled: bool) -> None:
    """기능 플래그를 바꿉니다. 조회 시점 값을 읽으므로 설정 객체를 바꾸면 됩니다.

    기준 코드에는 이 필드가 없으므로, 필드가 없으면 인스턴스에만 심습니다. 기준 코드는
    플래그를 읽지 않으므로 수기심사 차단이 그대로 남고, 단언이 실패로 떨어집니다.
    """
    from src.app.core.config import settings

    if hasattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED"):
        monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", enabled)
    else:
        object.__setattr__(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", enabled)


# --------------------------------------------------------------------------- #
# (1) 플래그가 꺼져 있으면 종전 수기심사 차단 그대로
# --------------------------------------------------------------------------- #


def test_flag_off_keeps_manual_evaluation_block(monkeypatch) -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    _set_pin(monkeypatch, False)

    result = resolve_evaluation_rule_from_raw_data(
        "Servc", _manual_raw(), method_reclass=_reclass(rule_key=GG_GENERAL_RULE_ID)
    )

    assert result.is_blocked is True
    assert result.block_reason_code == MANUAL_EVALUATION
    assert result.rule is None
    assert result.method_reclass_source is None


# --------------------------------------------------------------------------- #
# (2) 플래그 + 등록된 규칙 키 -> 그 규칙으로 계산
# --------------------------------------------------------------------------- #


def test_registered_rule_key_calculates_with_pinned_local_rule(monkeypatch) -> None:
    from src.app.services.evaluation_rules import (
        resolve_evaluation_rule_from_raw_data,
        resolve_score_params,
    )

    _set_pin(monkeypatch, True)

    # 경기 일반용역 2~5억 구간 하한율은 86.745% 입니다. 공고값이 구간값과 다르면 고정하지 않습니다.
    raw = _manual_raw(presmpt_prce="400000000", lwlt_rate="86.745")
    result = resolve_evaluation_rule_from_raw_data(
        "Servc", raw, method_reclass=_reclass(rule_key=GG_GENERAL_RULE_ID)
    )

    assert result.is_blocked is False
    assert result.block_reason_code is None
    assert result.rule is not None
    assert result.rule.rule_id == GG_GENERAL_RULE_ID
    assert result.method_reclass_source == RECLASS_MARKER
    # 공고 하한율이 최우선입니다.
    assert result.effective_lwlt_rate == Decimal("86.745")

    params = resolve_score_params(result.rule, raw["presmptPrce"], raw["bidNtceDt"], "적격심사제")
    assert params.price_band_index is not None
    assert params.max_price_score is not None


def test_registered_pps_key_pins_annex_for_manual_evaluation_notice(monkeypatch) -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    _set_pin(monkeypatch, True)

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _manual_raw(presmpt_prce="400000000", lwlt_rate="89.995", institution_name="서울특별시"),
        method_reclass=_reclass(rule_key="SERVC_QUAL_POST_20260526_ATTACH_01"),
    )

    assert result.is_blocked is False
    assert result.rule is not None
    assert result.rule.rule_id == "SERVC_QUAL_POST_20260526_ATTACH_01"
    assert result.method_reclass_source == RECLASS_MARKER


def test_registered_mois_tech_key_calculates_manual_evaluation_tech_notice(monkeypatch) -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    _set_pin(monkeypatch, True)

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _manual_raw(service="기술용역", presmpt_prce="150000000", lwlt_rate="87.745"),
        method_reclass=_reclass(rule_key=MOIS_TECH_BAND_RULE_ID),
    )

    assert result.is_blocked is False
    assert result.rule is not None
    assert result.rule.rule_id == MOIS_TECH_BAND_RULE_ID
    assert result.method_reclass_source == RECLASS_MARKER


# --------------------------------------------------------------------------- #
# (3) 키가 없거나 해석되지 않으면 차단 유지
# --------------------------------------------------------------------------- #


def test_missing_rule_key_keeps_manual_evaluation_block(monkeypatch) -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    _set_pin(monkeypatch, True)

    result = resolve_evaluation_rule_from_raw_data(
        "Servc", _manual_raw(), method_reclass=_reclass(rule_key=None)
    )

    assert result.is_blocked is True
    assert result.block_reason_code == MANUAL_EVALUATION
    assert result.rule is None


def test_unregistered_rule_key_keeps_manual_evaluation_block(monkeypatch) -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    _set_pin(monkeypatch, True)

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _manual_raw(),
        method_reclass=_reclass(rule_key="SERVC_LOCAL_GG_20250808_ATTACH_9_9"),
    )

    assert result.is_blocked is True
    assert result.block_reason_code == MANUAL_EVALUATION
    assert result.rule is None


def test_not_qualification_verdict_keeps_block(monkeypatch) -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    _set_pin(monkeypatch, True)

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _manual_raw(),
        method_reclass=_reclass(verdict="not_qualification", rule_key=GG_GENERAL_RULE_ID),
    )

    assert result.is_blocked is True
    assert result.rule is None


# --------------------------------------------------------------------------- #
# (4) 인용 별표의 추정가격 띠가 DB 값과 어긋나면 차단 유지
# --------------------------------------------------------------------------- #


def test_declared_lower_band_with_upper_price_keeps_manual_evaluation(monkeypatch) -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    _set_pin(monkeypatch, True)

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _manual_raw(presmpt_prce="400000000", institution_name="서울특별시"),
        method_reclass=_reclass(rule_key=PPS_DECLARED_UNDER_RULE_ID),
    )

    assert result.is_blocked is True
    assert result.block_reason_code == MANUAL_EVALUATION
