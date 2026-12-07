"""경상남도 청사관리용역 적격심사 세부기준(공고 제2023-23호) 규칙 등록 시험.

정본 원문:
- data/sources/qualification/files/gn/ac96024ea5b6_gn_att1.bin
  (경상남도 청사관리용역 적격심사 세부기준, 2023-01-30 시행)
- .cache/manual_eval/texts/R25BK01209948_000.json.gz
  "03 경상남도청사관리용역적격심사세부기준.pdf" 쪽 5·9·13·17 (별표 1 1~4)
- .cache/manual_eval/texts/R25BK01209879_000.json.gz
  "1. 2026년 김해문화의전당 청소관리용역 공고문.hwp#문단 37" (낙찰하한율 87.745%)

별표 1 은 네 구간 모두 평점계수 20·기준비율 88 이고, 제4조① 단서가 청소·검침·
시설물경비·시설물관리 등 단순노무 용역의 종합평점을 95점 이상으로 정합니다.
따라서 하한율은 88 - (100 - 95) / 20 = 87.75, .995 표기 관행으로 87.745% 입니다.

새 심볼 import 는 기준 코드에서 수집 오류가 아니라 단언 실패가 되도록 함수 안에서 합니다.
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

RULE_ID = "SERVC_LOCAL_GN_20230130_ATTACH_01"
GENERAL_RULE_ID = "SERVC_LOCAL_GN_20230105_ATTACH_01"

# 구간 순서(2억원 미만, 5억원 미만, 10억원 미만, 10억원 이상): B, 평탄 점수
_BANDS = (
    (Decimal("200000000"), Decimal("90"), Decimal("85")),
    (Decimal("500000000"), Decimal("70"), Decimal("65")),
    (Decimal("1000000000"), Decimal("50"), Decimal("45")),
    (None, Decimal("30"), Decimal("25")),
)

MANUAL_METHOD_NAME = "적격심사제-관리규정외 수기심사"


def _rule():
    from src.app.services.evaluation_rules import LOCAL_RULES

    match = next((rule for rule in LOCAL_RULES if rule.rule_id == RULE_ID), None)
    assert match is not None, RULE_ID
    return match


def _set_pin(monkeypatch, enabled: bool) -> None:
    """수기심사 재분류 고정 플래그를 바꿉니다. 기준 코드에는 필드가 없을 수 있습니다."""
    from src.app.core.config import settings

    if hasattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED"):
        monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", enabled)
    else:
        object.__setattr__(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", enabled)


def _manual_raw(*, presmpt_prce: str = "400000000", lwlt_rate: str = "87.745") -> dict:
    """경남 청사관리 수기심사 공고의 raw_data 입니다."""
    return {
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": MANUAL_METHOD_NAME,
        "sucsfbidMthdCd": "낙030001",
        "srvceDivNm": "일반용역",
        "sucsfbidLwltRate": lwlt_rate,
        "bidNtceDt": "2026-01-21 13:30:43",
        "presmptPrce": presmpt_prce,
        "ntceInsttNm": "경상남도 창원시",
        "dminsttNm": "경상남도 창원시 마산합포구",
        "sucsfbidMthdAppStd": "관리규정외(기타)",
    }


def test_band_values_match_printed_cells() -> None:
    """구간별 B·k·기준비율·평탄·하한율이 원문 셀과 일치한다."""
    rule = _rule()
    assert rule.service_type == "BUILDING_MANAGEMENT"
    assert rule.region_code == "48"
    assert rule.effective_date == "2023-01-30"
    assert rule.lwlt_rate == Decimal("87.745")
    assert rule.price_bands is not None
    assert rule.threshold_bands is not None
    assert len(rule.price_bands) == len(_BANDS)
    for band, (upper, b, flat_score) in zip(rule.price_bands, _BANDS, strict=True):
        assert band.upper_bound == upper
        assert band.max_price_score == b
        assert band.multiplier == Decimal("20")
        assert band.base_rate == Decimal("0.88")
        assert band.lwlt_rate == Decimal("87.745")
        assert band.flat_ratio == Decimal("0.8825")
        assert band.flat_score == flat_score
        # 원문 평탄: 투찰률 88.25% 이상이면 평점은 B-5 로 고정됩니다.
        assert flat_score == b - Decimal("5")
    # 제4조① 단서는 단순노무 용역의 종합평점을 전 구간 95점 이상으로 정한다.
    assert [(band.upper_bound, band.pass_threshold) for band in rule.threshold_bands] == [
        (None, Decimal("95"))
    ]


def test_lower_limit_derives_from_formula_as_87_745() -> None:
    """원문 산식과 통과점수로 계산한 필요 투찰률이 인쇄 하한율 87.745% 와 맞는다."""
    rule = _rule()
    assert rule.price_bands is not None
    threshold = rule.threshold_bands[0].pass_threshold
    for band in rule.price_bands:
        derived = band.base_rate - (Decimal("100") - threshold) / (Decimal("100") * band.multiplier)
        assert derived == Decimal("0.8775")
        # .995 표기 관행(소수 셋째 자리 내림)으로 87.75 -> 87.745
        assert band.lwlt_rate == Decimal("87.745")


def test_flat_zone_registered_for_every_band() -> None:
    from src.app.services.evaluation_flat_zones import flat_zone_for

    for upper, _b, flat_score in _BANDS:
        zone = flat_zone_for(RULE_ID, upper)
        assert zone is not None, upper
        assert zone.flat_ratio == Decimal("0.8825")
        assert zone.flat_score == flat_score


def test_cheongsa_citation_resolves_to_new_key() -> None:
    """공고문의 청사관리용역 기준 인용이 새 규칙 키로 해석된다."""
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    cases = (
        # 별표 번호 없이 기준 이름만 인용한 실제 공고 문장
        "나. 낙찰자 결정은 「경상남도 청사관리용역 적격심사 세부기준(2023-23호)」에 의하며, "
        "예정가격 이하로서 낙찰하한율(87.745%) 이상 최저가 입찰자 순으로 적격심사 하여 "
        "종합평점이 95점 이상인 자를 낙찰자로 결정합니다.",
        # 별표를 지목한 실제 공고 문장
        "「경상남도 청사관리용역 적격심사 세부기준」 별표 1의 4. 추정가격 2억 원 미만인 "
        "청사관리 용역의 평가기준에 따라 적격심사하며, 종합평점 95점 이상인 자를 "
        "낙찰자로 결정한다.",
    )
    for text in cases:
        verdict = judge_notice_texts([TextSegment("입찰공고문.hwp", "문단 1", text)])
        assert verdict.verdict == "qualification"
        assert verdict.rule_key == RULE_ID


def test_other_local_citation_keys_are_unchanged() -> None:
    """다른 시·도 인용은 종전 키 그대로이고 경남 단순노무는 근사하지 않는다."""
    from src.app.services.method_reclass_rules import TextSegment, judge_notice_texts

    gyeonggi = judge_notice_texts(
        [
            TextSegment(
                "입찰공고문.hwp",
                "문단 1",
                "적격심사기준은 경기도 일반용역 적격심사 세부기준지침 "
                "『별표1-1: 단순노무용역 적격심사 세부기준』을 적용한다. "
                "적격심사를 거쳐 낙찰자를 결정합니다.",
            )
        ]
    )
    assert gyeonggi.rule_key == "SERVC_LOCAL_GG_20250808_ATTACH_1_1"

    simple = judge_notice_texts(
        [
            TextSegment(
                "입찰공고문.hwp",
                "문단 1",
                "경상남도 일반용역 적격심사 세부기준 별표 1 단순노무 평가기준에 따라 심사한다.",
            )
        ]
    )
    assert simple.rule_key is None


def test_cheongsa_method_marker_is_noop_outside_gyeongnam() -> None:
    """청사관리 별표가 없는 시·도는 '청사관리' 낙찰방법명에도 종전 판정 그대로다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule

    def resolve(method: str):
        return resolve_evaluation_rule(
            category="Servc",
            prearng_prce_dcsn_mthd_nm="복수예가",
            sucsfbid_mthd_nm=method,
            sucsfbid_lwlt_rate="87.995",
            contract_regime="LOCAL",
            region_code="26",
            region_name="부산광역시",
            bid_ntce_dt="2026-08-01",
            raw_data={"sucsfbidMthdNm": method},
        )

    cheongsa = resolve("적격심사제-청사관리용역 적격심사 추정가격 5억원 미만")
    generic = resolve("적격심사제-기타용역 적격심사 추정가격 5억원 미만")

    assert cheongsa.is_blocked is True
    assert cheongsa.block_reason_code == "LOCAL_SERVICE_TYPE_UNRESOLVED"
    assert cheongsa.rule is None
    assert (cheongsa.is_blocked, cheongsa.block_reason_code, cheongsa.rule) == (
        generic.is_blocked,
        generic.block_reason_code,
        generic.rule,
    )


def test_manual_eval_pin_applies_cheongsa_rule(monkeypatch) -> None:
    """수기심사 고정 플래그가 켜지면 첨부 판정 키로 청사관리 규칙을 계산한다."""
    from src.app.services.evaluation_rules import (
        resolve_evaluation_rule_from_raw_data,
        resolve_score_params,
    )

    _set_pin(monkeypatch, True)
    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _manual_raw(),
        method_reclass=SimpleNamespace(verdict="qualification", rule_key=RULE_ID),
    )

    assert result.is_blocked is False
    assert result.block_reason_code is None
    assert result.rule is not None
    assert result.rule.rule_id == RULE_ID
    assert result.effective_lwlt_rate == Decimal("87.745")
    assert result.method_reclass_source == "RECLASS_ATTACHMENT"

    params = resolve_score_params(result.rule, "400000000", "2026-01-21 13:30:43", "적격심사제")
    assert params.price_band_index == 1
    assert params.max_price_score == Decimal("70")
    assert params.multiplier == Decimal("20")


def test_flag_off_keeps_manual_evaluation_block(monkeypatch) -> None:
    """플래그가 꺼져 있으면 종전 수기심사 차단이 그대로다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    _set_pin(monkeypatch, False)
    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _manual_raw(),
        method_reclass=SimpleNamespace(verdict="qualification", rule_key=RULE_ID),
    )

    assert result.is_blocked is True
    assert result.block_reason_code == "MANUAL_EVALUATION"
    assert result.rule is None
    assert result.method_reclass_source is None


def test_lwlt_mismatch_keeps_manual_evaluation_block(monkeypatch) -> None:
    """공고 하한율이 별표 구간값(87.745)과 다르면 고정하지 않고 차단을 유지한다."""
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    _set_pin(monkeypatch, True)
    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _manual_raw(presmpt_prce="400000000", lwlt_rate="86.745"),
        method_reclass=SimpleNamespace(verdict="qualification", rule_key=RULE_ID),
    )

    assert result.is_blocked is True
    assert result.block_reason_code == "MANUAL_EVALUATION"
    assert result.rule is None


def test_existing_gyeongnam_general_rule_is_unchanged() -> None:
    """같은 공고번호의 기존 일반용역 규칙 값과 구간 구조가 그대로다."""
    from src.app.services.evaluation_rules import LOCAL_RULES

    rules = {rule.rule_id: rule for rule in LOCAL_RULES}
    general = rules[GENERAL_RULE_ID]
    assert general.effective_date == "2023-01-05"
    assert general.service_type == "GENERAL"
    assert [band.max_price_score for band in general.price_bands] == [
        Decimal("90"),
        Decimal("70"),
        Decimal("50"),
        Decimal("30"),
        Decimal("30"),
    ]
    assert [band.lwlt_rate for band in general.price_bands] == [
        Decimal("87.745"),
        Decimal("86.745"),
        Decimal("85.495"),
        Decimal("77.995"),
        Decimal("72.995"),
    ]
