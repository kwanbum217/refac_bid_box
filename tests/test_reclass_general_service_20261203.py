"""
tests/test_reclass_general_service_20261203.py

첨부 문구 재분류(verdict='qualification')로 적격심사가 된 일반용역 공고가 같은
조건의 원래 낙030001 공고와 같은 판별 경로를 타는지 검증합니다.

- 조달청 일반용역 별표 ID 를 인용한 공고는 그 별표로 고정하고, 별표 안 추정가격
  띠는 presmptPrce 로 고릅니다.
- 조달청이 아닌 기관 공고는 별표를 추정하지 않고 MANUAL_EVALUATION 으로 남깁니다.
- 추정가격이 없으면 띠를 정하지 않고 차단합니다.

새 모듈·새 심볼 import 는 시험 함수 안에서 합니다. 기준 코드에서 수집 오류가 아니라
단언 실패가 되게 하기 위해서입니다.
"""

from __future__ import annotations

from types import SimpleNamespace

PPS_FACILITY_RULE_ID = "SERVC_QUAL_POST_20260526_ATTACH_01"
MOIS_TECH_RULE_ID = "SERVC_LOCAL_MOIS_TECH_20250701_1E_2E"
MANUAL_EVALUATION = "MANUAL_EVALUATION"
RULE_NOT_FOUND = "RULE_NOT_FOUND"
NOT_QUALIFICATION = "NOT_QUALIFICATION_METHOD"
RECLASS_MARKER = "RECLASS_ATTACHMENT"


def _reclass(verdict: str = "qualification", rule_key: str | None = None):
    """저장소가 돌려주는 재분류 판정과 같은 모양의 값입니다.

    판별기는 판정값 문자열과 (verdict, rule_key) 를 함께 가진 값을 모두 받습니다.
    """
    return SimpleNamespace(verdict=verdict, rule_key=rule_key)


def _general_raw(
    *,
    method_code: str = "낙030022",
    method_name: str = "제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)",
    presmpt_prce: object = "400000000",
    notice_institution_name: str = "서울특별시",
) -> dict:
    """운영 재분류 양성 662건과 같은 모양의 일반용역 raw_data 를 만듭니다."""
    raw = {
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": method_name,
        "sucsfbidMthdCd": method_code,
        "srvceDivNm": "일반용역",
        "sucsfbidLwltRate": "87.745",
        "bidNtceDt": "2026-07-10 11:30:45",
        "ntceInsttNm": notice_institution_name,
        "dminsttNm": notice_institution_name,
    }
    if presmpt_prce is not None:
        raw["presmptPrce"] = presmpt_prce
    return raw


# --------------------------------------------------------------------------- #
# (1) 조달청 인용 rule_key 는 그 별표로 고정하고 띠는 presmptPrce 로 고른다
# --------------------------------------------------------------------------- #


def test_pps_cited_rule_key_pins_annex_and_selects_band_by_presmpt_prce() -> None:
    from src.app.services.evaluation_rules import (
        resolve_evaluation_rule_from_raw_data,
        resolve_score_params,
    )

    under_raw = _general_raw(presmpt_prce="400000000")
    over_raw = _general_raw(presmpt_prce="600000000")

    under = resolve_evaluation_rule_from_raw_data(
        "Servc", under_raw, method_reclass=_reclass(rule_key=PPS_FACILITY_RULE_ID)
    )
    over = resolve_evaluation_rule_from_raw_data(
        "Servc", over_raw, method_reclass=_reclass(rule_key=PPS_FACILITY_RULE_ID)
    )

    assert under.is_blocked is False
    assert over.is_blocked is False
    assert under.rule is not None
    assert over.rule is not None
    assert under.rule.rule_id == PPS_FACILITY_RULE_ID
    assert over.rule.rule_id == PPS_FACILITY_RULE_ID
    assert under.method_reclass_source == RECLASS_MARKER
    assert over.method_reclass_source == RECLASS_MARKER

    # 별표 1 시설분야용역의 B 는 추정가격 5억원 미만 70, 이상 60 입니다.
    under_band = resolve_score_params(
        under.rule, under_raw["presmptPrce"], under_raw["bidNtceDt"], "적격심사제"
    )
    over_band = resolve_score_params(
        over.rule, over_raw["presmptPrce"], over_raw["bidNtceDt"], "적격심사제"
    )
    assert under_band.max_price_score == 70
    assert over_band.max_price_score == 60


# --------------------------------------------------------------------------- #
# (2) 조달청이 아닌 규칙 키는 조달청 별표로 고정하지 않는다
# --------------------------------------------------------------------------- #


def test_non_pps_rule_key_is_not_pinned_to_pps_rule() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data(
        "Servc", _general_raw(), method_reclass=_reclass(rule_key=MOIS_TECH_RULE_ID)
    )

    assert result.rule is None
    assert result.block_reason_code == MANUAL_EVALUATION


# --------------------------------------------------------------------------- #
# (3) 기관 일반용역은 원래 낙030001 공고와 같은 수동 선택 경로를 탄다
# --------------------------------------------------------------------------- #


def test_institution_general_service_matches_original_qualification_path() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    institution = "서울특별시"
    original = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _general_raw(
            method_code="낙030001",
            method_name="적격심사제-관리규정외 수기심사(총점입력)",
            notice_institution_name=institution,
        ),
    )
    requalified = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _general_raw(notice_institution_name=institution),
        method_reclass=_reclass(),
    )

    assert original.block_reason_code == MANUAL_EVALUATION
    assert requalified.block_reason_code == original.block_reason_code
    assert requalified.rule is None
    assert requalified.method_reclass_source == RECLASS_MARKER


def test_pps_proxy_without_rule_key_keeps_existing_block() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _general_raw(notice_institution_name="조달청"),
        method_reclass=_reclass(),
    )

    assert result.block_reason_code == RULE_NOT_FOUND


# --------------------------------------------------------------------------- #
# (4) presmptPrce 가 없거나 0 이면 띠를 추정하지 않고 차단한다
# --------------------------------------------------------------------------- #


def test_missing_presmpt_prce_blocks_pinned_annex_without_guessing_band() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    for missing in (None, "0", ""):
        result = resolve_evaluation_rule_from_raw_data(
            "Servc",
            _general_raw(presmpt_prce=missing),
            method_reclass=_reclass(rule_key=PPS_FACILITY_RULE_ID),
        )

        assert result.is_blocked is True
        assert result.block_reason_code == RULE_NOT_FOUND
        assert "추정가격" in (result.block_reason_message or "")


def test_non_pred_price_block_is_preserved_for_reclassified_general_service() -> None:
    """비예가 차단은 원래 낙030001 공고와 같이 재분류가 덮어쓰지 않는다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    raw = _general_raw()
    raw["prearngPrceDcsnMthdNm"] = "비예가"

    result = resolve_evaluation_rule_from_raw_data(
        "Servc", raw, method_reclass=_reclass(rule_key=PPS_FACILITY_RULE_ID)
    )

    assert result.is_blocked is True
    assert result.block_reason_code == "NON_PRED_PRICE"


# --------------------------------------------------------------------------- #
# (5) 재분류가 아니거나 이미 적격심사인 공고의 결과는 바뀌지 않는다
# --------------------------------------------------------------------------- #


def test_non_qualification_verdict_and_rule_key_are_ignored() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    without_reclass = resolve_evaluation_rule_from_raw_data("Servc", _general_raw())
    not_qualification = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _general_raw(),
        method_reclass=_reclass(verdict="not_qualification", rule_key=PPS_FACILITY_RULE_ID),
    )

    assert without_reclass.block_reason_code == NOT_QUALIFICATION
    assert not_qualification.block_reason_code == NOT_QUALIFICATION
    assert not_qualification.method_reclass_source is None


def test_native_qualification_announcement_is_unchanged_by_reclass() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    raw = _general_raw(
        method_code="낙030001",
        method_name="적격심사제-시설분야용역 적격심사 추정가격 5억원 미만",
        presmpt_prce=None,
    )
    plain = resolve_evaluation_rule_from_raw_data("Servc", raw)
    requalified = resolve_evaluation_rule_from_raw_data(
        "Servc", raw, method_reclass=_reclass(rule_key=PPS_FACILITY_RULE_ID)
    )

    assert plain.is_blocked is False
    assert requalified.is_blocked == plain.is_blocked
    assert requalified.rule is not None
    assert plain.rule is not None
    assert requalified.rule.rule_id == plain.rule.rule_id
    assert requalified.method_reclass_source is None


def test_pinned_rule_respects_announcement_regime_date() -> None:
    """공고일이 인용 별표 판보다 앞서면 공고일 판의 같은 별표로 고정합니다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    raw = _general_raw(presmpt_prce="400000000")
    raw["bidNtceDt"] = "2026-05-25 23:59:59"

    result = resolve_evaluation_rule_from_raw_data(
        "Servc", raw, method_reclass=_reclass(rule_key=PPS_FACILITY_RULE_ID)
    )

    assert result.is_blocked is False
    assert result.rule is not None
    assert result.rule.rule_id == "SERVC_QUAL_PRE_20250901_ATTACH_01"


def test_pinned_rule_before_earliest_regime_still_blocks() -> None:
    """가장 이른 판보다 앞선 공고일은 판을 추정하지 않고 시행일 대조로 차단합니다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    raw = _general_raw(presmpt_prce="400000000")
    raw["bidNtceDt"] = "2023-04-30 10:00:00"

    result = resolve_evaluation_rule_from_raw_data(
        "Servc", raw, method_reclass=_reclass(rule_key=PPS_FACILITY_RULE_ID)
    )

    assert result.is_blocked is True
    assert result.block_reason_code == "RULE_REGIME_MISMATCH"


def test_tech_mois_branch_does_not_change_general_service_reclass() -> None:
    """기술용역 재분류 분기가 일반용역 재분류의 수동 선택 경로를 덮지 않는다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    raw = _general_raw()
    raw["sucsfbidMthdAppStd"] = "지방자치단체 입찰시 낙찰자 결정기준"
    raw["pqEvalYn"] = "N"

    result = resolve_evaluation_rule_from_raw_data(
        "Servc", raw, method_reclass=_reclass(rule_key=MOIS_TECH_RULE_ID)
    )

    assert result.is_blocked is True
    assert result.block_reason_code == MANUAL_EVALUATION
    assert result.rule is None
    assert result.method_reclass_source == RECLASS_MARKER
