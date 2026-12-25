"""시·도 낙찰자 결정 조항(본문과 단서)의 통과점수를 원문대로 계산합니다.

근거: 울산광역시 공고 제2022-1100호 제5조 제1항·별표 1-1, 경상북도 예규 제1568호 제10조①,
경상남도 공고 제2023-2207호 제4조 제1항, 경기도 예규 제751호 제8조 제1항.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.app.core.config import settings
from src.app.services.evaluation_flat_zones import flat_zone_for
from src.app.services.evaluation_rules import (
    resolve_evaluation_rule_from_raw_data,
    resolve_score_params,
)
from src.app.services.evaluation_rules_local import GG_751_RULES, LOCAL_RULES
from src.app.services.method_reclass_store import MethodReclassification

GN_KEY = "SERVC_LOCAL_GN_20240101_HOUSEHOLD"
MANUAL = "적격심사제-관리규정외 수기심사(총점입력)"
ULSAN = "SERVC_LOCAL_ULSAN_20220810_ATTACH_1_1"
GB_RULES = (
    "SERVC_LOCAL_GB_20241212_ATTACH_01",
    "SERVC_LOCAL_GB_20241212_ATTACH_05",
)


@pytest.fixture(autouse=True)
def _reclass_pin_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True)


def _rule(rule_id: str):
    return next(rule for rule in (*LOCAL_RULES, *GG_751_RULES) if rule.rule_id == rule_id)


def _params(rule_id: str, price: str):
    return resolve_score_params(_rule(rule_id), Decimal(price), None, None)


@pytest.mark.parametrize(
    ("price", "max_score", "multiplier", "threshold", "flat_score"),
    [
        ("499999999", "70", "20", "95", "65"),
        ("700000000", "50", "20", "95", "45"),
        ("1000000000", "30", "40", "90", "20"),
        ("3000000000", "30", "40", "90", "20"),
    ],
)
def test_ulsan_household_waste_follows_table_1_1(
    price: str, max_score: str, multiplier: str, threshold: str, flat_score: str
) -> None:
    params = _params(ULSAN, price)
    assert params.max_price_score == Decimal(max_score)
    assert params.multiplier == Decimal(multiplier)
    assert params.pass_threshold == Decimal(threshold)
    band = _rule(ULSAN).price_bands[params.price_band_index]
    zone = flat_zone_for(ULSAN, band.upper_bound)
    assert zone is not None
    assert zone.flat_score == Decimal(flat_score)


@pytest.mark.parametrize("rule_id", GB_RULES)
@pytest.mark.parametrize(
    ("price", "max_score", "multiplier", "lwlt", "flat_ratio"),
    [
        ("499999999", "70", "20", "87.745", "0.8825"),
        ("700000000", "50", "4", "86.745", "0.8925"),
        ("5000000000", "50", "4", "86.745", "0.8925"),
    ],
)
def test_gb_1568_general_and_waste_pass_at_95(
    rule_id: str, price: str, max_score: str, multiplier: str, lwlt: str, flat_ratio: str
) -> None:
    params = _params(rule_id, price)
    assert params.pass_threshold == Decimal("95")
    assert params.max_price_score == Decimal(max_score)
    assert params.multiplier == Decimal(multiplier)
    band = _rule(rule_id).price_bands[params.price_band_index]
    assert band.lwlt_rate == Decimal(lwlt)
    zone = flat_zone_for(rule_id, band.upper_bound)
    assert zone is not None
    assert zone.flat_ratio == Decimal(flat_ratio)


def test_gg_751_simple_labor_passes_at_95_over_1b() -> None:
    params = _params("SERVC_LOCAL_GG_20260415_ATTACH_1_1", "2000000000")
    assert params.pass_threshold == Decimal("95")


def _gn(price: str, pass_score: str, quote: str):
    raw = {
        "bidNtceNm": "생활폐기물 수집운반 대행용역",
        "bidNtceDt": "2026-09-01 10:00:00",
        "sucsfbidMthdNm": MANUAL,
        "sucsfbidLwltRate": "87.745",
        "presmptPrce": price,
        "dminsttNm": "경상남도 사천시",
        "prearngPrceDcsnMthdNm": "복수예가",
        "srvceDivNm": "일반용역",
    }
    result = resolve_evaluation_rule_from_raw_data(
        category="Servc",
        raw_data=raw,
        institution_regime="LOCAL",
        region_code="48",
        region_name="경상남도",
        estimated_price=Decimal(price),
        method_reclass=MethodReclassification(
            "qualification", GN_KEY, quote, Decimal(pass_score), None
        ),
    )
    assert result.rule is not None, result.block_reason_message
    return result, resolve_score_params(result.rule, Decimal(price), "2026-09-01", MANUAL)


def _labor_warnings(result) -> list[str]:
    return [warning for warning in result.warnings if "통과점수" in warning]


def test_gn_95_over_1b_without_wording_uses_simple_labor_and_warns_once() -> None:
    result, params = _gn("6237514000", "95", "종합평점 95점 이상인 자")
    assert result.rule.rule_id == f"{GN_KEY}_SIMPLE"
    assert params.pass_threshold == Decimal("95")
    assert params.multiplier == Decimal("20")
    warnings = _labor_warnings(result)
    assert len(warnings) == 1
    assert "단순노무" in warnings[0]


def test_gn_95_with_simple_labor_wording_has_no_warning() -> None:
    result, _ = _gn("6237514000", "95", "단순노무 용역 95점 이상")
    assert result.rule.rule_id == f"{GN_KEY}_SIMPLE"
    assert _labor_warnings(result) == []


def test_gn_95_under_1b_without_wording_is_unchanged() -> None:
    result, params = _gn("700000000", "95", "종합평점 95점 이상인 자")
    assert result.rule.rule_id == GN_KEY
    assert params.multiplier == Decimal("2")


@pytest.mark.parametrize(
    "quote",
    [
        "단순노무가 아닌 용역",
        "단순노무가 아니고 일반",
        "단순노무가 아니라 일반",
        "비단순노무 용역",
        "단순노무 외의 용역",
        "단순노무 제외 용역",
    ],
)
def test_gn_negated_simple_labor_keeps_general_formula(quote: str) -> None:
    result, params = _gn("6237514000", "95", quote)
    assert result.rule.rule_id == GN_KEY
    assert params.multiplier == Decimal("1")


def test_pass_score_over_100_is_not_warned() -> None:
    result, _ = _gn("700000000", "999", "적격심사")
    assert _labor_warnings(result) == []
