"""
tests/test_reclass_tech_parity_20261203.py

첨부 문구 재분류(verdict='qualification')로 적격심사가 된 기술용역 공고가 같은
조건의 원래 낙030001 기술용역 공고와 같은 규칙 계열을 타는지 검증합니다.

- 원래 공고가 행안부 예규(지방자치단체 입찰시 낙찰자 결정기준)를 명시하고 P.Q 대상
  여부를 확정할 수 있으면 같은 행안부 기술용역 별표로 고정합니다.
- P.Q 대상 여부를 확정할 수 없거나 인용 근거가 없으면 조달청 총괄 규칙으로 추정하지
  않고 MANUAL_EVALUATION 으로 남깁니다.
- 조달청 대행 공고처럼 원래 낙030001 기술용역도 조달청 총괄 규칙을 쓰는 조건이면
  재분류도 같은 총괄 규칙을 유지합니다.

새 모듈·새 심볼 import 는 시험 함수 안에서 합니다. 기준 코드에서 수집 오류가 아니라
단언 실패가 되게 하기 위해서입니다.
"""

from __future__ import annotations

from types import SimpleNamespace

MOIS_STANDARD = "지방자치단체 입찰시 낙찰자 결정기준"
ANNEX_01 = "SERVC_TECH_QUAL_MOIS_LOCAL_ATTACH_01"
ANNEX_02 = "SERVC_TECH_QUAL_MOIS_LOCAL_ATTACH_02"
ANNEX_03 = "SERVC_TECH_QUAL_MOIS_LOCAL_ATTACH_03"
BAND_1E_2E = "SERVC_LOCAL_MOIS_TECH_20250701_1E_2E"
ANNOUNCEMENT_LWLT = "SERVC_TECH_QUAL_ANNOUNCEMENT_LWLT"
MANUAL_EVALUATION = "MANUAL_EVALUATION"
RECLASS_MARKER = "RECLASS_ATTACHMENT"
NOT_QUALIFICATION = "NOT_QUALIFICATION_METHOD"
LOCAL_INSTITUTION = "서울특별시 서초구"


def _reclass(rule_key: str | None = None):
    """저장소가 돌려주는 재분류 판정과 같은 모양의 값입니다."""
    return SimpleNamespace(verdict="qualification", rule_key=rule_key)


def _tech_raw(
    *,
    method_code: str = "낙030022",
    method_name: str = "제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)",
    presmpt_prce: object = "400000000",
    app_std: str = "",
    pq_eval: str = "",
    institution_name: str = LOCAL_INSTITUTION,
) -> dict:
    """운영 재분류 양성 422건(기관 기술용역)과 같은 모양의 raw_data 를 만듭니다."""
    raw = {
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": method_name,
        "sucsfbidMthdCd": method_code,
        "srvceDivNm": "기술용역",
        "sucsfbidLwltRate": "87.745",
        "bidNtceDt": "2026-08-27 09:25:24",
        "ntceInsttNm": institution_name,
        "dminsttNm": institution_name,
    }
    if presmpt_prce is not None:
        raw["presmptPrce"] = presmpt_prce
    if app_std:
        raw["sucsfbidMthdAppStd"] = app_std
    if pq_eval:
        raw["pqEvalYn"] = pq_eval
    return raw


def _native_tech_raw(method_name: str, **kwargs) -> dict:
    """같은 조건의 원래 낙030001 기술용역 공고 raw_data 입니다."""
    return _tech_raw(method_code="낙030001", method_name=method_name, **kwargs)


# --------------------------------------------------------------------------- #
# (1) 지자체 수요 재분류 기술용역은 원래 공고와 같은 행안부 별표 계열을 탄다
# --------------------------------------------------------------------------- #


def test_local_reclass_tech_follows_original_mois_family() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    native = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _native_tech_raw(
            "적격심사제-추정가격이 10억원 미만 5억원 이상인 P.Q비대상 기술용역 평가기준",
            app_std=MOIS_STANDARD,
            pq_eval="N",
        ),
    )
    requalified = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _tech_raw(app_std=MOIS_STANDARD, pq_eval="N"),
        method_reclass=_reclass(),
    )

    assert native.is_blocked is False
    assert native.rule is not None
    assert native.rule.rule_id == ANNEX_02
    assert requalified.is_blocked is False
    assert requalified.rule is not None
    assert requalified.rule.rule_id == native.rule.rule_id
    assert requalified.method_reclass_source == RECLASS_MARKER


def test_reclass_tech_without_pq_evidence_blocks_manual() -> None:
    """행안부 기준을 명시해도 P.Q 대상 여부를 확정할 수 없으면 추정하지 않는다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _tech_raw(app_std=MOIS_STANDARD),
        method_reclass=_reclass(),
    )

    assert result.is_blocked is True
    assert result.block_reason_code == MANUAL_EVALUATION
    assert result.rule is None
    assert result.method_reclass_source == RECLASS_MARKER


def test_institution_reclass_tech_without_evidence_blocks_manual() -> None:
    """원래 공고 모양(빈 기준 명시)만으로는 조달청 총괄 규칙을 고르지 않는다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data("Servc", _tech_raw(), method_reclass=_reclass())

    assert result.is_blocked is True
    assert result.block_reason_code == MANUAL_EVALUATION
    assert result.rule is None
    assert result.method_reclass_source == RECLASS_MARKER


def test_reclass_tech_never_falls_back_to_announcement_lwlt_for_institution() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data("Servc", _tech_raw(), method_reclass=_reclass())

    assert result.rule is None or result.rule.rule_id != ANNOUNCEMENT_LWLT


# --------------------------------------------------------------------------- #
# (2) 원래 공고가 조달청 총괄 규칙으로 가는 조건이면 재분류도 같다
# --------------------------------------------------------------------------- #


def test_pps_proxy_reclass_tech_keeps_announcement_lwlt() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    native = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _native_tech_raw(
            "적격심사제-추정가격이 10억원 이상인 기술용역의 평가기준",
            institution_name="조달청",
        ),
    )
    requalified = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _tech_raw(institution_name="조달청"),
        method_reclass=_reclass(),
    )

    assert native.is_blocked is False
    assert native.rule is not None
    assert native.rule.rule_id == ANNOUNCEMENT_LWLT
    assert requalified.is_blocked is False
    assert requalified.rule is not None
    assert requalified.rule.rule_id == native.rule.rule_id
    assert requalified.method_reclass_source == RECLASS_MARKER


# --------------------------------------------------------------------------- #
# (3) 인용 규칙 키가 있으면 그 별표로 고정하고 금액 띠는 추정가격으로 고른다
# --------------------------------------------------------------------------- #


def test_reclass_tech_rule_key_pins_mois_annex_and_selects_band() -> None:
    from src.app.services.evaluation_rules import (
        resolve_evaluation_rule_from_raw_data,
        resolve_score_params,
    )

    raw = _tech_raw(presmpt_prce="800000000")
    result = resolve_evaluation_rule_from_raw_data(
        "Servc", raw, method_reclass=_reclass(rule_key=ANNEX_01)
    )

    assert result.is_blocked is False
    assert result.rule is not None
    assert result.rule.rule_id == ANNEX_01
    assert result.method_reclass_source == RECLASS_MARKER

    params = resolve_score_params(result.rule, raw["presmptPrce"], raw["bidNtceDt"], "적격심사제")
    # 행안부 [별표 1] 은 추정가격 10억원 미만 5억원 이상 구간 B 가 50 입니다.
    assert params.max_price_score == 50


def test_reclass_tech_band_rule_key_uses_non_pq_annex_outside_band() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    inside = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _tech_raw(presmpt_prce="150000000"),
        method_reclass=_reclass(rule_key=BAND_1E_2E),
    )
    outside = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _tech_raw(presmpt_prce="300000000"),
        method_reclass=_reclass(rule_key=BAND_1E_2E),
    )

    assert inside.rule is not None
    assert inside.rule.rule_id == BAND_1E_2E
    assert outside.rule is not None
    assert outside.rule.rule_id == ANNEX_02


def test_reclass_tech_band_rule_key_without_price_blocks_manual() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _tech_raw(presmpt_prce=None),
        method_reclass=_reclass(rule_key=BAND_1E_2E),
    )

    assert result.is_blocked is True
    assert result.block_reason_code == MANUAL_EVALUATION


# --------------------------------------------------------------------------- #
# (4) 재분류가 아닌 기술용역 공고의 결과는 바뀌지 않는다
# --------------------------------------------------------------------------- #


def test_native_tech_announcement_is_unchanged_by_other_verdict() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    raw = _native_tech_raw("적격심사제-추정가격이 10억원 이상인 기술용역의 평가기준")
    plain = resolve_evaluation_rule_from_raw_data("Servc", raw)
    not_qualification = resolve_evaluation_rule_from_raw_data(
        "Servc", raw, method_reclass="not_qualification"
    )

    assert plain.is_blocked is False
    assert plain.rule is not None
    assert plain.rule.rule_id == ANNOUNCEMENT_LWLT
    assert not_qualification.is_blocked == plain.is_blocked
    assert not_qualification.rule is not None
    assert not_qualification.rule.rule_id == plain.rule.rule_id
    assert not_qualification.method_reclass_source is None


def test_non_qualification_tech_announcement_keeps_code_block() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data("Servc", _tech_raw())

    assert result.block_reason_code == NOT_QUALIFICATION
    assert result.method_reclass_source is None
