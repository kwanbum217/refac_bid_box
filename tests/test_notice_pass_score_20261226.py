"""공고문 통과점수와 계산 통과점수가 다른 4개 업종 공고를 원문 조항대로 고칩니다.

근거: 경기 예규 제751호 제8조 제1항, 경남 공고 제2023-2207호 제4조 제1항·별표 1,
산림청 국립자연휴양림관리소 공고문의 조달청 별표 지목.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.app.core.config import settings
from src.app.services.evaluation_rules import (
    resolve_evaluation_rule_from_raw_data,
    resolve_score_params,
)
from src.app.services.method_reclass_store import MethodReclassification

GG_KEY = "SERVC_LOCAL_GG_20250808_ATTACH_1_1"
GN_KEY = "SERVC_LOCAL_GN_20240101_HOUSEHOLD"
PPS_KEY = "SERVC_QUAL_POST_20260526_ATTACH_01"
MANUAL = "적격심사제-관리규정외 수기심사(총점입력)"


@pytest.fixture(autouse=True)
def _reclass_pin_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True)


def _resolve(
    *,
    key: str,
    name: str,
    price: str,
    pass_score: str | None,
    institution: str,
    sido: tuple[str, str] | None,
    lwlt: str,
    quote: str = "",
    issuer: str | None = None,
    regime: str = "LOCAL",
    method_name: str = MANUAL,
    announced: str = "2026-09-01",
):
    raw = {
        "bidNtceNm": name,
        "bidNtceDt": f"{announced} 10:00:00",
        "sucsfbidMthdNm": method_name,
        "sucsfbidLwltRate": lwlt,
        "presmptPrce": price,
        "dminsttNm": institution,
        "prearngPrceDcsnMthdNm": "복수예가",
        "srvceDivNm": "일반용역",
    }
    result = resolve_evaluation_rule_from_raw_data(
        category="Servc",
        raw_data=raw,
        institution_regime=regime,
        region_code=sido[0] if sido else None,
        region_name=sido[1] if sido else None,
        estimated_price=Decimal(price),
        method_reclass=MethodReclassification(
            "qualification",
            key,
            quote,
            Decimal(pass_score) if pass_score else None,
            issuer,
        ),
    )
    assert result.rule is not None, result.block_reason_message
    params = resolve_score_params(result.rule, Decimal(price), announced, MANUAL)
    return result, params


def _gg(name: str, price: str, pass_score: str | None):
    return _resolve(
        key=GG_KEY,
        name=name,
        price=price,
        pass_score=pass_score,
        institution="경기도 의왕시",
        sido=("41", "경기도"),
        lwlt="87.995",
    )


def _score_warnings(result) -> list[str]:
    return [warning for warning in result.warnings if "공고문 통과점수" in warning]


@pytest.mark.parametrize(
    ("name", "pass_score"),
    [
        ("2027년 생활폐기물 수집 운반 청소대행사업", None),
        ("생활도로 노면청소 민간대행용역", None),
        ("2027년 동지역 등 가로청소 용역", "90"),
        ("2027년 가로변 등 청소대행 용역", "90"),
    ],
)
def test_gg_household_waste_over_1b_passes_at_90(name: str, pass_score: str | None) -> None:
    result, params = _gg(name, "4460221000", pass_score)
    assert params.pass_threshold == Decimal("90")
    assert _score_warnings(result) == []


@pytest.mark.parametrize(
    ("name", "price", "pass_score", "warnings"),
    [
        ("생활폐기물 수집 운반 대행", "900000000", None, 0),
        ("생활폐기물 수집 운반 대행", "4460221000", "95", 0),
        ("일산동구 가로청소용역", "7434152327", None, 0),
        ("청사방호 경비용역", "1114960000", "90", 1),
    ],
)
def test_gg_other_simple_labor_keeps_95(
    name: str, price: str, pass_score: str | None, warnings: int
) -> None:
    result, params = _gg(name, price, pass_score)
    assert params.pass_threshold == Decimal("95")
    assert len(_score_warnings(result)) == warnings


def _gn(price: str, pass_score: str, quote: str):
    return _resolve(
        key=GN_KEY,
        name="생활폐기물 수집운반 대행용역",
        price=price,
        pass_score=pass_score,
        institution="경상남도 통영시",
        sido=("48", "경상남도"),
        lwlt="87.745",
        quote=quote,
    )


@pytest.mark.parametrize(
    ("price", "max_score", "flat_score"),
    [
        ("150000000", "70", "65"),
        ("300000000", "60", "55"),
        ("700000000", "50", "45"),
        ("6237514000", "30", "25"),
    ],
)
def test_gn_household_simple_labor_uses_table_1_formula(
    price: str, max_score: str, flat_score: str
) -> None:
    result, params = _gn(price, "95", "<추정가격 10억원-단순노무용역 심사기준> 95점 이상")
    assert params.pass_threshold == Decimal("95")
    assert params.max_price_score == Decimal(max_score)
    assert params.multiplier == Decimal("20")
    assert params.base_rate == Decimal("0.88")
    assert params.flat_ratio == Decimal("0.8825")
    assert params.flat_score == Decimal(flat_score)
    assert _score_warnings(result) == []


def test_gn_household_simple_labor_flat_zone_matches_rule_bands() -> None:
    from src.app.services.evaluation_flat_zones import flat_zone_for

    result, _ = _gn("6237514000", "95", "단순노무용역 95점 이상")
    for band in result.rule.price_bands:
        zone = flat_zone_for(result.rule.rule_id, band.upper_bound)
        assert zone is not None
        assert (zone.flat_ratio, zone.flat_score) == (band.flat_ratio, band.flat_score)


def test_gn_household_without_simple_labor_quote_is_unchanged() -> None:
    result, params = _gn("6237514000", "85", "단순노무 외의 용역은 85점 이상")
    assert result.rule.rule_id == GN_KEY
    assert params.pass_threshold == Decimal("85")
    assert params.multiplier == Decimal("1")


def _forest(
    name: str,
    pass_score: str | None,
    lwlt: str = "89.995",
    price: str = "1512117484",
    announced: str = "2026-09-01",
):
    return _resolve(
        key=PPS_KEY,
        name=name,
        price=price,
        pass_score=pass_score,
        institution="산림청 국립자연휴양림관리소",
        sido=None,
        lwlt=lwlt,
        regime="NATIONAL",
        method_name="적격심사제-시설분야용역 적격심사 추정가격 5억원 이상",
        announced=announced,
    )


def test_recreation_forest_cleaning_uses_stated_pps_table() -> None:
    result, params = _forest("2027년 국립자연휴양림 유명산권역 청소·세탁용역", "85")
    assert result.rule.rule_id.startswith(PPS_KEY)
    assert params.pass_threshold == Decimal("85")
    assert _score_warnings(result) == []


@pytest.mark.parametrize(
    ("name", "price", "announced"),
    [
        ("2026년 국립진부령자연휴양림 청소세탁용역", "64234545", "2026-04-21"),
        ("2026년 국립중미산자연휴양림 청소세탁용역", "96369091", "2026-03-13"),
    ],
)
def test_recreation_forest_cleaning_without_pass_score_uses_pps_table(
    name: str, price: str, announced: str
) -> None:
    result, params = _forest(name, None, "87.995", price, announced)
    assert result.rule.rule_id == "SERVC_QUAL_PRE_20250901_ATTACH_01"
    assert params.pass_threshold == Decimal("85")
    assert result.rule.lwlt_rate == Decimal("87.995")


def test_forest_rule_stays_without_pass_score_when_rate_differs() -> None:
    result, _ = _forest(
        "2026년 국립진부령자연휴양림 청소세탁용역", None, "87.745", "64234545", "2026-04-21"
    )
    assert result.rule.rule_id == "SERVC_INST_KFS_20251201_FOREST"


@pytest.mark.parametrize(
    ("name", "lwlt"),
    [
        ("국립자연휴양림 숲가꾸기 산림사업", "89.995"),
        ("2027년 국립자연휴양림 유명산권역 청소·세탁용역", "87.745"),
    ],
)
def test_forest_rule_stays_when_not_matching_cleaning(name: str, lwlt: str) -> None:
    result, params = _forest(name, "85", lwlt)
    assert result.rule.rule_id == "SERVC_INST_KFS_20251201_FOREST"
    assert params.pass_threshold == Decimal("95")
    assert len(_score_warnings(result)) == 1


def test_implausible_pass_score_is_not_warned() -> None:
    result, _ = _gg("청사 경비용역", "500000000", "2")
    assert _score_warnings(result) == []
