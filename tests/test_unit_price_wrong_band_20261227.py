"""단가 공고를 가장 낮은 금액 구간으로 잘못 계산하지 않습니다."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest

from src.app.services.method_reclass_store import MethodReclassification

RULE_ID = "SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR"
STATED_QUOTE = "일반용역 적격심사 세부기준, 1. 추정가격 10억원 이상인 일반용역(단순노무용역 적용)"


def _raw(price: str = "270684", budget: str = "270684") -> dict[str, str]:
    return {
        "bidNtceDt": "2026-11-20 10:00:00",
        "bidNtceNm": "2027년 생활쓰레기 수집·운반 대행용역",
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdNm": "적격심사제-관리규정외 수기심사(총점입력)",
        "sucsfbidMthdCd": "낙030001",
        "sucsfbidLwltRate": "87.745",
        "srvceDivNm": "일반용역",
        "sucsfbidMthdAppStd": "관리규정외(기타)",
        "dminsttNm": "인천광역시 제물포구",
        "presmptPrce": price,
        "asignBdgtAmt": budget,
    }


@pytest.fixture(autouse=True)
def _pin_enabled(monkeypatch):
    from src.app.core.config import settings

    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True, raising=False)


def _resolve(
    raw, quote: str | None = None, estimated_price: str | None = None, rule_id: str = RULE_ID
):
    from src.app.services.evaluation_rules import resolve_evaluation_rule_from_raw_data

    return resolve_evaluation_rule_from_raw_data(
        "Servc",
        raw,
        estimated_price=Decimal(estimated_price or raw["presmptPrce"]),
        method_reclass=MethodReclassification("qualification", rule_id, quote),
    )


def test_band_stated_in_the_quote_is_used() -> None:
    result = _resolve(_raw(), quote=STATED_QUOTE)

    assert result.is_blocked is False
    assert result.unit_price_band_amount == Decimal("1000000000")
    assert any("10억원 이상 구간" in warning for warning in result.warnings)


def test_total_budget_decides_the_band() -> None:
    result = _resolve(_raw(budget="770000000"))

    assert result.is_blocked is False
    assert result.unit_price_band_amount == Decimal("700000000")


def test_undeterminable_band_asks_for_the_total_price() -> None:
    result = _resolve(_raw())

    assert result.is_blocked is True
    assert result.block_reason_code == "MANUAL_EVALUATION"
    assert "총 추정가격을 입력" in result.block_reason_message


@pytest.mark.parametrize("total", ["300000000", "1200000000"])
def test_user_total_price_decides_the_band(total: str) -> None:
    from src.app.api.v1 import evaluations
    from src.app.models.bids import BidAnnouncement
    from src.app.schemas.evaluations import QualificationInput

    raw = _raw()
    bid = BidAnnouncement(
        bid_ntce_no="R26BK00000002",
        bid_ntce_ord="000",
        bid_ntce_nm=raw["bidNtceNm"],
        dminstt_nm=raw["dminsttNm"],
        category="Servc",
        bid_ntce_dt=datetime(2026, 11, 20, 10),
        presmpt_prce=270684,
        raw_data=raw,
    )
    qualification = QualificationInput(estimated_price=int(total), manual_non_price_score=30)

    price, source = evaluations._effective_estimated_price(bid, qualification)
    inputs = evaluations._resolve_evaluation_inputs(
        bid=bid,
        qualification=qualification,
        raw_data=raw,
        institution=None,
        institution_regime=None,
        estimated_price=price,
        estimated_price_source=source,
        method_reclass="qualification",
        method_reclass_rule_key=RULE_ID,
    )

    assert (price, source) == (Decimal(total), "user")
    assert inputs.is_blocked is False, inputs.block_message
    assert inputs.estimated_price == Decimal(total)


def test_total_price_notice_keeps_the_announced_price() -> None:
    from src.app.api.v1 import evaluations
    from src.app.models.bids import BidAnnouncement
    from src.app.schemas.evaluations import QualificationInput

    bid = BidAnnouncement(presmpt_prce=300000000)

    assert evaluations._effective_estimated_price(
        bid, QualificationInput(estimated_price=1200000000)
    ) == (Decimal("300000000"), "announcement")


def _analyze_inputs(rule_id: str, quote: str | None, total: int | None = None):
    from src.app.api.v1 import evaluations
    from src.app.models.bids import BidAnnouncement
    from src.app.schemas.evaluations import QualificationInput

    raw = _raw()
    bid = BidAnnouncement(
        bid_ntce_no="R26BK00000003",
        bid_ntce_ord="000",
        bid_ntce_nm=raw["bidNtceNm"],
        dminstt_nm=raw["dminsttNm"],
        category="Servc",
        bid_ntce_dt=datetime(2026, 11, 20, 10),
        presmpt_prce=270684,
        raw_data=raw,
    )
    qualification = QualificationInput(estimated_price=total, manual_non_price_score=30)
    price, source = evaluations._effective_estimated_price(bid, qualification)
    return evaluations._resolve_evaluation_inputs(
        bid=bid,
        qualification=qualification,
        raw_data=raw,
        institution=None,
        institution_regime=None,
        estimated_price=price,
        estimated_price_source=source,
        method_reclass="qualification",
        method_reclass_rule_key=rule_id,
        method_reclass_row=MethodReclassification("qualification", rule_id, quote),
    )


# R26BK01874275, R26BK01874330 은 원문이 지목한 구간의 하한율이 공고 하한율(87.745)과 다릅니다.
@pytest.mark.parametrize(
    ("rule_id", "quote"),
    [
        ("SERVC_LOCAL_INCHEON_20241204_ATTACH_02", "1. 추정가격 10억원 이상인 용역"),
        (
            "SERVC_LOCAL_INCHEON_20251224_ATTACH_01",
            "3. 추정가격 5억원 미만 2억원 이상인 단순노무용역",
        ),
    ],
)
def test_quote_conflicting_with_lwlt_does_not_ask_for_a_total(rule_id, quote) -> None:
    result = _resolve(_raw(), quote=quote, rule_id=rule_id)

    assert result.is_blocked is True
    assert "별표의 하한율과 공고 낙찰하한율이 달라" in result.block_reason_message
    assert "총 추정가격" not in _analyze_inputs(rule_id, quote).block_message


def test_analysis_shows_the_total_price_notice_and_the_total_unlocks_it() -> None:
    blocked = _analyze_inputs(RULE_ID, None)

    assert blocked.is_blocked is True
    assert "총 추정가격을 입력" in blocked.block_message

    unlocked = _analyze_inputs(RULE_ID, None, total=300000000)

    assert unlocked.is_blocked is False, unlocked.block_message
    assert unlocked.estimated_price == Decimal("300000000")


@pytest.mark.parametrize(
    ("quote", "expected"),
    [
        (STATED_QUOTE, (Decimal("1000000000"), None)),
        (
            "육상운송용역 적격심사 세부기준 (5억원 미만 2억 이상)",
            (Decimal("200000000"), Decimal("500000000")),
        ),
        ("추정가격 10억원 이상 90점, 10억원 미만 95점", None),
        ("추정가격 5억원 이상 또는 추정가격 5억원 미만", None),
        (None, None),
    ],
)
def test_stated_price_range_reads_only_consistent_bounds(quote, expected) -> None:
    from src.app.services.evaluation_unit_price import stated_price_range

    assert stated_price_range(quote) == expected
