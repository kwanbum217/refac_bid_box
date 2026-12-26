"""단가계약 공고는 톤당 단가 대신 공고 하한율과 같은 금액 구간으로 계산합니다."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest

RULE_ID = "SERVC_LOCAL_GG_20250808_ATTACH_1_3"


def _raw(price: str = "150000", lwlt: str = "86.745", budget: str = "240000000") -> dict[str, str]:
    return {
        "bidNtceDt": "2026-01-15 10:00:00",
        "bidNtceNm": "2026년 선별잔재 재활용품 위탁처리 용역(단가계약)",
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": "적격심사제-관리규정외 수기심사(총점입력)",
        "sucsfbidMthdCd": "낙030001",
        "sucsfbidLwltRate": lwlt,
        "srvceDivNm": "일반용역",
        "sucsfbidMthdAppStd": "관리규정외(기타)",
        "dminsttNm": "경기도 안성시",
        "presmptPrce": price,
        "asignBdgtAmt": budget,
    }


@pytest.fixture(autouse=True)
def _pin_enabled(monkeypatch):
    from src.app.core.config import settings

    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True, raising=False)


def _resolve(raw: dict[str, str]):
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    return resolve_evaluation_rule_from_raw_data(
        "Servc",
        raw,
        estimated_price=Decimal(raw["presmptPrce"]),
        method_reclass="qualification",
        method_reclass_rule_key=RULE_ID,
    )


@pytest.mark.parametrize(
    ("lwlt", "budget", "range_text"),
    [
        ("86.745", "240000000", "2억원 이상 5억원 미만"),
        ("85.495", "990000000", "5억원 이상 10억원 미만"),
        ("77.995", "1205400000", "10억원 이상"),
        # 총액 예산이 없으면(예산 칸도 단가) 하한율만으로 구간을 정합니다.
        ("86.745", "150000", "2억원 이상 5억원 미만"),
    ],
)
def test_unit_price_notice_uses_band_of_announced_lwlt(lwlt, budget, range_text) -> None:
    result = _resolve(_raw(lwlt=lwlt, budget=budget))

    assert result.is_blocked is False
    assert result.rule.rule_id == RULE_ID
    assert str(result.effective_lwlt_rate) == lwlt
    notice = next(warning for warning in result.warnings if "1단위 단가" in warning)
    assert "150,000원" in notice
    assert range_text in notice


@pytest.mark.parametrize(
    "raw",
    [
        _raw(price="150000000"),  # 총액 공고의 하한율 불일치는 숨기지 않습니다.
        _raw(budget="900000000"),  # 총액 예산이 하한율 구간과 어긋납니다.
        _raw(lwlt="80.000"),  # 같은 하한율 구간이 없습니다.
    ],
)
def test_unexplained_lwlt_mismatch_stays_blocked(raw) -> None:
    result = _resolve(raw)

    assert result.is_blocked is True
    assert result.block_reason_code == "MANUAL_EVALUATION"


def test_band_is_not_chosen_when_two_bands_share_the_rate() -> None:
    from src.app.services.evaluation_rules_core import PriceBand
    from src.app.services.evaluation_unit_price import unit_price_band

    def band(upper, rate):
        return PriceBand(
            upper_bound=Decimal(upper) if upper else None,
            max_price_score=Decimal("30"),
            multiplier=Decimal("1"),
            lwlt_rate=Decimal(rate),
        )

    bands = (band("200000000", "87.745"), band("500000000", "86.745"), band(None, "86.745"))

    assert unit_price_band(bands, "86.745", {"presmptPrce": "150000"}) is None


def test_scoring_inputs_use_the_selected_band_amount() -> None:
    from src.app.api.v1 import evaluations
    from src.app.models.bids import BidAnnouncement
    from src.app.schemas.evaluations import QualificationInput

    raw = _raw(lwlt="77.995", budget="1205400000")
    bid = BidAnnouncement(
        bid_ntce_no="R26BK00000001",
        bid_ntce_ord="000",
        bid_ntce_nm=raw["bidNtceNm"],
        dminstt_nm=raw["dminsttNm"],
        category="Servc",
        bid_ntce_dt=datetime(2026, 1, 15, 10),
        presmpt_prce=150000,
        raw_data=raw,
    )

    inputs = evaluations._resolve_evaluation_inputs(
        bid=bid,
        qualification=QualificationInput(manual_non_price_score=30),
        raw_data=raw,
        institution=None,
        institution_regime=None,
        estimated_price=Decimal("150000"),
        estimated_price_source="announcement",
        method_reclass="qualification",
        method_reclass_rule_key=RULE_ID,
    )

    assert inputs.is_blocked is False
    assert inputs.estimated_price == Decimal("1095818181")
    assert str(inputs.effective_lwlt) == "77.995"


def test_user_total_price_replaces_the_unit_price() -> None:
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    # 하한율 구간이 없는 단가 공고라도 총액을 주면 그 금액의 구간으로 판정합니다.
    result = resolve_evaluation_rule_from_raw_data(
        "Servc",
        _raw(lwlt="85.495", budget="150000"),
        estimated_price=Decimal("700000000"),
        method_reclass="qualification",
        method_reclass_rule_key=RULE_ID,
    )

    assert result.is_blocked is False
    assert result.unit_price_band_amount is None
    assert str(result.effective_lwlt_rate) == "85.495"
    assert not any("1단위 단가" in warning for warning in result.warnings)
