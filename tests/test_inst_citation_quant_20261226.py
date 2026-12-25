"""공고 지목 기관 규칙 9개의 정량평가 배점표 회귀 시험.

기대값은 원문 별표의 표 셀에서 손으로 옮겨 계산했습니다(docs/analysis/inst_citation_quant_20261226.md).
기준 코드에서도 단언 실패로 떨어지도록 기존 공개 함수와 추천 API 로만 확인합니다.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from src.app.api.v1 import evaluations
from src.app.api.v1.evaluations import require_current_user
from src.app.main import app
from src.app.models.bids import BidAnnouncement
from src.app.models.method_reclass import NoticeMethodReclassification
from src.app.schemas.predictions import PredictPriceResponse
from src.app.services.evaluation_rules import (
    local_quant_score_table_for_rule,
    quant_band_scored_limit_total,
    quant_score_table_for_rule,
    rule_for_key,
)
from src.app.services.method_reclass_rules import RULE_VERSION

RECOMMEND_URL = "/api/v1/evaluations/recommend"

KAC = "SERVC_INST_KAC_20260302_FACILITY"
REB = "SERVC_INST_REB_20260813_CLEANING_SECURITY"
AERAKWON = "SERVC_INST_AERAKWON_20261126_SIMPLE_LABOR"
KAOIF = "SERVC_INST_KAOIF_20261111_DAEGU223_SIMPLE_LABOR"
KEIMYUNG = "SERVC_INST_KEIMYUNG_20260109_FACILITY"
WOOMYEONSAN = "SERVC_INST_WOOMYEONSAN_20260113_FACILITY"
SH = "SERVC_INST_SH_20260220_SECURITY"
KRA = "SERVC_INST_KRA_20220801_FACILITY"
KRC = "SERVC_INST_KRC_20251001_FACILITY"

# 원문 별표의 등급 열. 순서: AAA~A-, BBB+, BBB0, BBB-, BB+~BB0, BB-, B+~B-, CCC+ 이하, 미확인
_CODES = ("A-", "BBB+", "BBB0", "BBB-", "BB0", "BB-", "B-", "CCC", "없음")
_G30 = "30 30 30 30 29.4 28.8 28.2 24 0"
_G25 = "25 24.8 24.6 24.4 24.2 24 23.8 20 20"
_G20 = "20 19.8 19.6 19.4 19.2 19 18.8 16 16"
_G15 = "15 14.8 14.6 14.4 14.2 14 13.8 12 12"
_G10 = "10 9.8 9.6 9.4 9.2 9 8.8 7 7"
_G_AERA = "10 10 9.8 9.6 9.4 9.2 9 7 7"
_G_WOOM = "10 9.5 9 8.5 8 7.5 7 5 5"

# (규칙, 추정가격, {항목: 배점}, 등급 점수 열)
_BANDS = [
    (KAC, 100_000_000, {"management": 20, "reputation": 4.25, "labor_plan": 10, "price": 70}, _G20),
    (
        REB,
        100_000_000,
        {
            "performance": 15,
            "management": 10,
            "reputation": 3,
            "labor_plan": 5,
            "price": 70,
        },
        _G10,
    ),
    (
        REB,
        200_000_000,
        {
            "performance": 20,
            "management": 15,
            "reputation": 3,
            "labor_plan": 5,
            "price": 60,
        },
        _G15,
    ),
    (
        AERAKWON,
        100_000_000,
        {"performance": 15, "management": 10, "reputation": 5, "labor_plan": 5, "price": 70},
        _G_AERA,
    ),
    (
        KAOIF,
        100_000_000,
        {"management": 25, "reputation": 5.5, "labor_plan": 5, "price": 70},
        _G25,
    ),
    (
        KAOIF,
        300_000_000,
        {
            "performance": 7,
            "management": 25,
            "regional_participation": 3,
            "reputation": 5.5,
            "labor_plan": 5,
            "price": 60,
        },
        _G25,
    ),
    (
        KEIMYUNG,
        100_000_000,
        {"management": 20, "reputation": 4.25, "labor_plan": 10, "price": 70},
        _G20,
    ),
    (WOOMYEONSAN, 100_000_000, {"performance": 30, "management": 10, "price": 60}, _G_WOOM),
    (
        SH,
        700_000_000,
        {
            "performance": 17,
            "management": 30,
            "regional_participation": 3,
            "reputation": 13.5,
            "price": 50,
        },
        _G30,
    ),
    (
        KRA,
        100_000_000,
        {"management": 25, "reputation": 4.25, "labor_plan": 5, "price": 70},
        _G25,
    ),
    (
        KRA,
        500_000_000,
        {"performance": 10, "management": 25, "reputation": 4.25, "labor_plan": 5, "price": 60},
        _G25,
    ),
    (KRC, 100_000_000, {"management": 20, "reputation": 4.25, "labor_plan": 10, "price": 70}, _G20),
    (
        KRC,
        500_000_000,
        {"performance": 20, "management": 10, "reputation": 4.25, "labor_plan": 10, "price": 60},
        _G10,
    ),
]

# (규칙, 추정가격, 등급, 항목 입력, 손 계산한 비가격 점수)
_CASES = [
    # 19.6 + 10
    (KAC, 100_000_000, "BBB0", {"labor_plan": 10}, "29.6"),
    # 12 + 9.4 + 5
    (REB, 100_000_000, "BBB-", {"performance": 12, "labor_plan": 5}, "26.4"),
    # 18 + 14.2 + 5
    (REB, 300_000_000, "BB0", {"performance": 18, "labor_plan": 5}, "37.2"),
    # 14 + 10(BBB+ 는 A 열) + 5
    (AERAKWON, 100_000_000, "BBB+", {"performance": 14, "labor_plan": 5}, "29"),
    # 24.4 + 5
    (KAOIF, 100_000_000, "BBB-", {"labor_plan": 5}, "29.4"),
    # 6 + 24 + 1 + 5
    (
        KAOIF,
        300_000_000,
        "BB-",
        {"performance": 6, "regional_participation": 1, "labor_plan": 5},
        "36",
    ),
    # 18.8 + 10
    (KEIMYUNG, 100_000_000, "B0", {"labor_plan": 10}, "28.8"),
    # 29 + 9.5
    (WOOMYEONSAN, 100_000_000, "BBB+", {"performance": 29}, "38.5"),
    # 15 + 29.4 + 3
    (SH, 700_000_000, "BB+", {"performance": 15, "regional_participation": 3}, "47.4"),
    # 24.4 + 5
    (KRA, 100_000_000, "BBB-", {"labor_plan": 5}, "29.4"),
    # 9 + 24 + 5
    (KRA, 500_000_000, "BB-", {"performance": 9, "labor_plan": 5}, "38"),
    # 19 + 10
    (KRC, 100_000_000, "BB-", {"labor_plan": 10}, "29"),
    # 18 + 8.8 + 10
    (KRC, 500_000_000, "B+", {"performance": 18, "labor_plan": 10}, "36.8"),
]


@pytest.fixture
def as_user():
    def _set_user(user_id: int) -> None:
        app.dependency_overrides[require_current_user] = lambda: SimpleNamespace(id=user_id)

    yield _set_user
    app.dependency_overrides.pop(require_current_user, None)


@pytest.fixture(autouse=True)
def _stub_prediction(monkeypatch):
    def _fake_predict(payload, request, db, user=None):
        return PredictPriceResponse(
            status="success",
            optimal_price=88_000_000,
            prediction_rate=88.0,
            model_name="대역",
            model_id="stub",
            requested_model="stub",
            fallback_used=False,
            fallback_reason=None,
            message="대역",
        )

    monkeypatch.setattr(evaluations, "predict_price_api", _fake_predict)


# 규칙 배정 경로. 이름 패턴으로 잡히는 규칙 밖은 수기심사 재분류 고정 경로를 씁니다.
_PATTERN_MATCHED = (KAC, KAOIF, KEIMYUNG, KRC)


@pytest.fixture(autouse=True)
def _manual_eval_pin(monkeypatch):
    from src.app.core.config import settings

    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True, raising=False)


def _method(rule_id: str) -> dict:
    if rule_id == KAOIF:
        return {"sucsfbidMthdNm": "적격심사제-단순노무용역 적격심사"}
    if rule_id in _PATTERN_MATCHED:
        return {"sucsfbidMthdNm": "적격심사제-시설분야용역 적격심사 추정가격 5억원 미만"}
    return {
        "sucsfbidMthdNm": "적격심사제-관리규정외 수기심사",
        "sucsfbidMthdCd": "낙030001",
        "sucsfbidMthdAppStd": "관리규정외(기타)",
    }


# 수기심사 배정은 공고 하한율이 규칙 값과 같아야 합니다.
_LWLT = {KAOIF: "87.745", WOOMYEONSAN: "87.745", SH: "87.745", AERAKWON: "100"}


# 규칙 시행일이 인용한 별표 시행일보다 앞서는 규칙은 실제 공고 시점으로 둡니다.
_ANNOUNCED = {KAOIF: date(2026, 11, 11)}


def _bid(db, rule_id: str, price: int, raw: dict | None = None):
    rule = rule_for_key(rule_id)
    assert rule is not None
    announced = datetime.combine(
        _ANNOUNCED.get(rule_id, date.fromisoformat(rule.effective_date) + timedelta(days=10)),
        datetime.min.time(),
    )
    number = f"ICQ-{rule_id[-12:]}-{price}-{len(raw or {})}"
    bid = BidAnnouncement(
        bid_ntce_no=number,
        bid_ntce_ord="000",
        bid_ntce_nm=f"{rule.institution_name} 시설 용역",
        category="Servc",
        base_amount=price,
        bid_clse_dt=announced,
        openg_dt=announced,
        presmpt_prce=price,
        ntce_instt_nm=rule.institution_name,
        dminstt_nm=rule.institution_name,
        bid_ntce_dt=announced,
        raw_data={
            "bidNtceDt": announced.strftime("%Y-%m-%d %H:%M:%S"),
            "prearngPrceDcsnMthdNm": "복수예가",
            "totPrdprcNum": "12",
            "drwtPrdprcNum": "3",
            "srvceDivNm": "일반용역",
            "sucsfbidLwltRate": _LWLT.get(rule_id, "87.995"),
            "presmptPrce": str(price),
            **_method(rule_id),
            **(raw or {}),
        },
    )
    db.add(bid)
    db.add(
        NoticeMethodReclassification(
            bid_ntce_no=number,
            bid_ntce_ord="000",
            category="Servc",
            verdict="qualification",
            rule_key=rule_id,
            rule_version=RULE_VERSION,
            judged_at=announced,
        )
    )
    db.commit()
    db.refresh(bid)
    return bid


def _recommend(client, bid, **overrides) -> dict:
    response = client.post(RECOMMEND_URL, json={"bid_id": bid.id, "overrides": overrides})
    assert response.status_code == 200, response.text
    return response.json()


def _table(rule_id: str):
    return local_quant_score_table_for_rule(rule_for_key(rule_id))


@pytest.mark.parametrize(("rule_id", "price", "limits", "grades"), _BANDS)
def test_band_limits_and_grade_scores_match_source(rule_id, price, limits, grades):
    table = _table(rule_id)
    assert table is not None
    assert quant_score_table_for_rule(rule_for_key(rule_id)) is None

    band = next(b for b in table.bands if b.upper_bound is None or price < b.upper_bound)

    got = {
        item.item_key: item.limit
        for item in band.items
        if item.item_key != "disqualification" and item.limit is not None
    }
    assert got == {key: Decimal(str(value)) for key, value in limits.items()}
    assert quant_band_scored_limit_total(band) == band.total_limit
    by_code = {code: grade for grade in table.grades for code in grade.grade_codes}
    assert [by_code[code].score_for(band.band_key) for code in _CODES] == [
        Decimal(value) for value in grades.split()
    ]


@pytest.mark.parametrize(("rule_id", "price", "grade", "items", "expected"), _CASES)
def test_item_inputs_are_scored_and_missing_items_are_named(
    client, isolated_db, as_user, rule_id, price, grade, items, expected
):
    as_user(10)
    bid = _bid(isolated_db, rule_id, price)

    payload = _recommend(client, bid, quant_items=items, management_grade=grade)

    assert payload["rule_id"] == rule_id, payload
    assert payload["non_price_score"] == expected, payload
    assert payload["quant_source"] == "REGISTRY_TABLE"
    assert payload["member_bid"] is not None
    assert "기관 적격심사 별표" in payload["quant_notice"]
    assert not any("시·도" in warning for warning in payload["warnings"]), payload["warnings"]

    names = {
        item["item_key"]: item["item_name"]
        for band in payload["quant_score_table"]["bands"]
        for item in band["items"]
    }
    for missing in items:
        partial = {key: value for key, value in items.items() if key != missing}
        blocked = _recommend(client, bid, quant_items=partial, management_grade=grade)
        assert blocked["status"] == "blocked", blocked
        assert "LOCAL_QUANT_REQUIRED" in blocked["blocked_reason"]
        assert names[missing] in blocked["blocked_reason"]
        assert blocked["non_price_score"] is None
    no_grade = _recommend(client, bid, quant_items=items)
    assert no_grade["status"] == "blocked"
    assert "경영상태" in no_grade["blocked_reason"]


@pytest.mark.parametrize(("rule_id", "price", "grade", "items", "expected"), _CASES)
def test_direct_total_still_uses_entered_total(
    client, isolated_db, as_user, rule_id, price, grade, items, expected
):
    as_user(10)
    bid = _bid(isolated_db, rule_id, price)

    payload = _recommend(client, bid, manual_non_price_score=28)

    assert payload["non_price_score"] == "28", payload
    assert payload["quant_source"] == "USER_INPUT_UNVERIFIED"
    assert (payload.get("local_quant_input_table") or {}).get("local_input") is True


def test_table_without_reputation_rejects_reputation_input(client, isolated_db, as_user):
    as_user(10)
    bid = _bid(isolated_db, WOOMYEONSAN, 100_000_000)

    payload = _recommend(
        client, bid, management_grade="AAA", quant_items={"performance": 30, "reputation": 1}
    )

    assert payload["status"] == "blocked", payload
    assert "reputation" in payload["blocked_reason"]
    assert "배점표에 없는 항목" in payload["blocked_reason"]
    assert payload["quant_score_table"]["reputation_max_bonus"] == "0"


def test_reputation_is_capped_by_ability_limit(client, isolated_db, as_user):
    as_user(10)
    bid = _bid(isolated_db, KAC, 100_000_000)

    payload = _recommend(
        client, bid, management_grade="BBB0", quant_items={"labor_plan": 10, "reputation": 4}
    )

    # 경영상태 19.6 이라 가점은 0.4 만 들어갑니다.
    assert payload["non_price_score"] == "30", payload


@pytest.mark.parametrize(("rule_id", "price"), [(SH, 700_000_000), (KAOIF, 300_000_000)])
def test_region_points_are_not_granted_automatically(client, isolated_db, as_user, rule_id, price):
    as_user(10)
    bid = _bid(isolated_db, rule_id, price, raw={"cmmnSpldmdMethdNm": "(없음)공동수급불허"})

    payload = _recommend(
        client, bid, management_grade="AAA", quant_items={"performance": 7, "labor_plan": 0}
    )

    assert payload["status"] == "blocked", payload
    assert "지역업체 참여도" in payload["blocked_reason"]


@pytest.mark.parametrize(
    ("rule_id", "price"), [(AERAKWON, 500_000_000), (SH, 400_000_000), (KAC, 500_000_000)]
)
def test_price_outside_source_range_keeps_direct_total_only(rule_id, price):
    table = _table(rule_id)

    assert table is not None
    assert not table.covers(price)


def test_no_table_for_rank_method_rules():
    assert _table(KAC) is not None
    assert _table("SERVC_INST_KOHOM_20240411_RANK") is None
    assert _table("SERVC_INST_KSS_20261209_CLEANING_SECURITY") is None
