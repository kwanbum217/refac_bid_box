"""환경공단과 졸음쉼터 기준의 신용평가등급 선택 시험.

기대값은 각 원문 별표의 등급표 셀에서 옮겼습니다
(docs/analysis/keco_standard_20261226.md 2.5, rest_area_standard_20261226.md 1.1).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from src.app.api.v1 import evaluations
from src.app.api.v1.evaluations import require_current_user
from src.app.core.config import settings
from src.app.main import app
from src.app.models.bids import BidAnnouncement
from src.app.models.method_reclass import NoticeMethodReclassification
from src.app.schemas.predictions import PredictPriceResponse
from src.app.services.evaluation_rules import local_quant_score_table_for_rule, rule_for_key
from src.app.services.method_reclass_rules import RULE_VERSION

RECOMMEND_URL = "/api/v1/evaluations/recommend"

KECO = "SERVC_INST_KECO_20230501_ATTACH_02"
JEONJU = "SERVC_INST_JEONJU_REST_AREA_20261201_ATTACH_01"
SUNCHEON = "SERVC_INST_SUNCHEON_REST_AREA_20250101_ATTACH_01"

_CODES = ("AAA", "A-", "BBB+", "BBB0", "BBB-", "BB+", "BB0", "BB-", "B+", "B-", "CCC+", "없음")
_G20 = "20 20 19.8 19.6 19.4 19.2 19.2 19 18.8 18.8 16 16"
_G10 = "10 10 9.8 9.6 9.4 9.2 9.2 9 8.8 8.8 7 7"

_ANNOUNCED = {KECO: "2025-06-10", JEONJU: "2026-12-17", SUNCHEON: "2025-02-25"}
_OFFICE = {
    KECO: "한국환경공단",
    JEONJU: "국토교통부 익산지방국토관리청 전주국토관리사무소",
    SUNCHEON: "국토교통부 익산지방국토관리청 순천국토관리사무소",
}

# 실제 공고의 낙찰방법. 졸음쉼터 공고는 제한적최저가로 게시됩니다.
_LOWEST = {
    "sucsfbidMthdNm": "제한적최저가(낙찰하한율)-제한적최저가(낙찰하한율)",
    "sucsfbidMthdCd": "낙030022",
}
_METHOD = {
    KECO: {
        "sucsfbidMthdNm": "적격심사제-시설분야용역 적격심사 추정가격 5억원 미만",
        "sucsfbidMthdCd": "낙030001",
        "sucsfbidLwltRate": "87.995",
    },
    JEONJU: {**_LOWEST, "sucsfbidLwltRate": "89.995"},
    SUNCHEON: {**_LOWEST, "sucsfbidLwltRate": "87.995"},
}


@pytest.mark.parametrize("rule_id", [KECO, JEONJU, SUNCHEON])
@pytest.mark.parametrize(("price", "grades"), [(300_000_000, _G20), (500_000_000, _G10)])
def test_grade_scores_match_source(rule_id, price, grades):
    table = local_quant_score_table_for_rule(rule_for_key(rule_id))
    assert table is not None
    assert table.covers(price)

    band = next(b for b in table.bands if b.upper_bound is None or price < b.upper_bound)

    by_code = {code: grade for grade in table.grades for code in grade.grade_codes}
    assert [by_code[code].score_for(band.band_key) for code in _CODES] == [
        Decimal(value) for value in grades.split()
    ]


@pytest.fixture
def as_user():
    app.dependency_overrides[require_current_user] = lambda: SimpleNamespace(id=10)
    yield
    app.dependency_overrides.pop(require_current_user, None)


@pytest.fixture(autouse=True)
def _stubs(monkeypatch):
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
    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True, raising=False)


def _bid(db, rule_id: str, price: int) -> BidAnnouncement:
    announced = datetime.fromisoformat(_ANNOUNCED[rule_id])
    number = f"IGT-{rule_id[-24:]}-{price}"
    bid = BidAnnouncement(
        bid_ntce_no=number,
        bid_ntce_ord="000",
        bid_ntce_nm="청소용역",
        category="Servc",
        base_amount=price,
        bid_clse_dt=announced,
        openg_dt=announced,
        presmpt_prce=price,
        ntce_instt_nm=_OFFICE[rule_id],
        dminstt_nm=_OFFICE[rule_id],
        bid_ntce_dt=announced,
        raw_data={
            "bidNtceDt": announced.strftime("%Y-%m-%d %H:%M:%S"),
            "prearngPrceDcsnMthdNm": "복수예가",
            "totPrdprcNum": "15",
            "drwtPrdprcNum": "4",
            "srvceDivNm": "일반용역",
            "dminsttNm": _OFFICE[rule_id],
            "presmptPrce": str(price),
            **_METHOD[rule_id],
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


@pytest.mark.parametrize(
    ("rule_id", "price", "items", "expected"),
    [
        # 19.6 + 10
        (KECO, 300_000_000, {"labor_plan": 10}, "29.6"),
        # 18 + 9.6 + 10
        (KECO, 500_000_000, {"performance": 18, "labor_plan": 10}, "37.6"),
        (JEONJU, 300_000_000, {"labor_plan": 10}, "29.6"),
        (JEONJU, 500_000_000, {"performance": 18, "labor_plan": 10}, "37.6"),
        (SUNCHEON, 300_000_000, {"labor_plan": 10}, "29.6"),
        (SUNCHEON, 500_000_000, {"performance": 18, "labor_plan": 10}, "37.6"),
    ],
)
def test_management_grade_is_scored(client, isolated_db, as_user, rule_id, price, items, expected):
    bid = _bid(isolated_db, rule_id, price)

    first = _recommend(client, bid)

    assert first["rule_id"] == rule_id, first
    table = first["quant_score_table"]
    assert table["local_input"] is True
    assert [grade["grade_group"] for grade in table["credit_grades"]][:2] == ["AAA~A-", "BBB+"]

    payload = _recommend(client, bid, management_grade="BBB0", quant_items=items)

    assert payload["status"] == "success", payload
    assert payload["non_price_score"] == expected, payload
    assert payload["quant_source"] == "REGISTRY_TABLE"
