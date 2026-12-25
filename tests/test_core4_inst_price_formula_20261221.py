"""4개 업종 기관 자체 기준(수기심사) 가격 산식 계산 지원 회귀 시험 (2026-12-21).

원문 기준표에 입찰가격 평점산식(B, k, 기준비율, 통과점수 T, 금액 구간)이 명시된
기관 규칙 키 9종은 수기심사 공고라도 그 규칙으로 고정해 계산합니다. 원문에 가격
산식이 없는 한국해운조합(KSS) 키는 산식을 지어내지 않고 종전 수기심사 차단을
유지합니다.

새 모듈·새 심볼 import 는 시험 함수 안에서 합니다. 기준 코드에서 수집 오류가 아니라
단언 실패가 되게 하기 위해서입니다.
"""

from __future__ import annotations

MANUAL_EVALUATION = "MANUAL_EVALUATION"
MANUAL_METHOD_NAME = "적격심사제-관리규정외 수기심사"
RECLASS_MARKER = "RECLASS_ATTACHMENT"

# 실제 17건 공고의 추정가격·낙찰하한율·공고일을 그대로 씁니다.
# (공고번호, 기관 규칙 키, 추정가격, 낙찰하한율, 공고일)
FORMULA_CASES = [
    (
        "R26BK01270427",
        "SERVC_INST_WOOMYEONSAN_20260113_FACILITY",
        "220000000",
        "87.745",
        "2026-01-13 09:31:32",
    ),
    (
        "R26BK01307060",
        "SERVC_INST_ANSAN_20240206_GENERAL",
        "145420000",
        "84.995",
        "2026-02-02 09:36:07",
    ),
    (
        "R26BK01324158",
        "SERVC_INST_IIAFM_20250901_FACILITY",
        "298377433",
        "87.995",
        "2026-02-09 10:28:12",
    ),
    (
        "R26BK01345978",
        "SERVC_INST_SH_20260220_SECURITY",
        "752339091",
        "87.745",
        "2026-02-20 13:54:46",
    ),
    (
        "R26BK01348308",
        "SERVC_INST_IIAFM_20250901_FACILITY",
        "298377433",
        "87.995",
        "2026-02-23 09:42:41",
    ),
    (
        "R26BK01374759",
        "SERVC_INST_ANSAN_20240206_GENERAL",
        "77120000",
        "84.995",
        "2026-03-06 14:41:21",
    ),
    (
        "R26BK01407735",
        "SERVC_INST_DTC_20241025_GENERAL",
        "294540000",
        "87.745",
        "2026-03-19 17:26:22",
    ),
    (
        "R26BK01408034",
        "SERVC_INST_DTC_20241025_GENERAL",
        "259010000",
        "87.745",
        "2026-03-19 17:50:26",
    ),
    (
        "R26BK01509296",
        "SERVC_INST_KRA_20220801_FACILITY",
        "351853323",
        "87.995",
        "2026-05-07 16:51:32",
    ),
    (
        "R26BK01676453",
        "SERVC_INST_DTC_20241025_GENERAL",
        "138145455",
        "87.745",
        "2026-08-11 14:49:42",
    ),
    (
        "R26BK01772183",
        "SERVC_INST_ANSAN_20240206_GENERAL",
        "77590000",
        "84.995",
        "2026-10-15 11:18:08",
    ),
    (
        "R26BK01819294",
        "SERVC_INST_REB_20260813_CLEANING_SECURITY",
        "71402727",
        "87.995",
        "2026-11-10 09:27:28",
    ),
    (
        "R26BK01857655",
        "SERVC_INST_AERAKWON_20261126_SIMPLE_LABOR",
        "229058182",
        "100",
        "2026-11-26 13:45:29",
    ),
    (
        "R26BK01860064",
        "SERVC_INST_ANSAN_20240206_GENERAL",
        "359010000",
        "80.495",
        "2026-11-27 09:23:25",
    ),
    (
        "R26BK01889564",
        "SERVC_INST_KRC_20260624_FACILITY",
        "121435455",
        "89.995",
        "2026-12-08 17:53:46",
    ),
]

KSS_CASES = [
    (
        "R26BK01891364",
        "SERVC_INST_KSS_20261209_CLEANING_SECURITY",
        "100000000",
        "93",
        "2026-12-09 12:30:20",
    ),
    (
        "R26BK01890920",
        "SERVC_INST_KSS_20261209_CLEANING_SECURITY",
        "181818182",
        "89.6",
        "2026-12-15 14:53:23",
    ),
]


def _raw(notice_no: str, price: str, lwlt: str, announced: str) -> dict[str, str]:
    return {
        "bidNtceNo": notice_no,
        "bidNtceDt": announced,
        "bidNtceNm": "용역 공고",
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": MANUAL_METHOD_NAME,
        "sucsfbidMthdCd": "낙030001",
        "sucsfbidMthdAppStd": "관리규정외(기타)",
        "sucsfbidLwltRate": lwlt,
        "srvceDivNm": "일반용역",
        "presmptPrce": price,
    }


def _resolve(monkeypatch, notice_no: str, rule_key: str, price: str, lwlt: str, announced: str):
    from src.app.core.config import settings
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True, raising=False)
    return resolve_evaluation_rule_from_raw_data(
        category="Servc",
        raw_data=_raw(notice_no, price, lwlt, announced),
        method_reclass="qualification",
        method_reclass_rule_key=rule_key,
    )


def test_all_15_formula_cases_resolve_to_verified_institution_rule(monkeypatch) -> None:
    from src.app.services.evaluation_rules import resolve_score_params

    for notice_no, rule_key, price, lwlt, announced in FORMULA_CASES:
        result = _resolve(monkeypatch, notice_no, rule_key, price, lwlt, announced)
        assert result.is_blocked is False, (notice_no, result.block_reason_code)
        assert result.rule is not None
        assert result.rule.rule_id == rule_key
        assert result.method_reclass_source == RECLASS_MARKER
        assert result.rule.price_bands
        params = resolve_score_params(result.rule, price, announced, "적격심사제")
        assert params.price_band_index is not None, notice_no
        assert params.max_price_score is not None, notice_no


def test_kss_without_price_formula_stays_blocked(monkeypatch) -> None:
    for notice_no, rule_key, price, lwlt, announced in KSS_CASES:
        result = _resolve(monkeypatch, notice_no, rule_key, price, lwlt, announced)
        assert result.is_blocked is True
        assert result.block_reason_code == MANUAL_EVALUATION
        assert result.rule is None


def test_flag_off_keeps_manual_evaluation_block(monkeypatch) -> None:
    from src.app.core.config import settings
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", False, raising=False)
    notice_no, rule_key, price, lwlt, announced = FORMULA_CASES[0]
    result = resolve_evaluation_rule_from_raw_data(
        category="Servc",
        raw_data=_raw(notice_no, price, lwlt, announced),
        method_reclass="qualification",
        method_reclass_rule_key=rule_key,
    )
    assert result.is_blocked is True
    assert result.block_reason_code == MANUAL_EVALUATION
    assert result.rule is None


def test_formula_values_match_original_sources() -> None:
    from src.app.services.evaluation_rules_institution import (
        INSTITUTION_RULES,
        QUALIFICATION_STANDARD_INSTITUTION_RULES,
    )

    by_id = {
        rule.rule_id: rule
        for rule in (*INSTITUTION_RULES, *QUALIFICATION_STANDARD_INSTITUTION_RULES)
    }
    expected = {
        "SERVC_INST_ANSAN_20240206_GENERAL": ("0.88", "85", {"50", "80"}, {"2", "5"}),
        "SERVC_INST_DTC_20241025_GENERAL": ("0.88", "85", {"30", "60", "70"}, {"60", "1"}),
        "SERVC_INST_IIAFM_20250901_FACILITY": ("0.91", "85", {"60", "70"}, {"5"}),
        "SERVC_INST_WOOMYEONSAN_20260113_FACILITY": ("0.88", "90", {"60"}, {"4"}),
        "SERVC_INST_SH_20260220_SECURITY": ("0.88", "95", {"50"}, {"20"}),
        "SERVC_INST_REB_20260813_CLEANING_SECURITY": ("0.91", "85", {"60", "70"}, {"5"}),
        "SERVC_INST_KRC_20260624_FACILITY": ("0.93", "85", {"60", "70"}, {"5"}),
        "SERVC_INST_KRA_20220801_FACILITY": ("0.91", "85", {"60", "70"}, {"5"}),
        "SERVC_INST_AERAKWON_20261126_SIMPLE_LABOR": ("1", "85", {"50", "70"}, {"20"}),
    }
    for rule_id, (base_rate, threshold, b_values, k_values) in expected.items():
        rule = by_id[rule_id]
        assert rule.price_score_absent is False
        assert rule.price_bands
        assert rule.threshold_bands
        assert any(str(band.base_rate) == base_rate for band in rule.price_bands)
        assert any(str(t.pass_threshold) == threshold for t in rule.threshold_bands)
        assert {str(band.max_price_score) for band in rule.price_bands} == b_values
        assert {str(band.multiplier) for band in rule.price_bands} == k_values
