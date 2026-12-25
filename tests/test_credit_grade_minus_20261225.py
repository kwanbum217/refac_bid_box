"""별표 10 신용평가등급의 하이픈(-) 등급이 자기 행으로 계산되는지 확인한다."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from src.app.api.v1 import evaluations
from src.app.api.v1.evaluations import require_current_user
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.bids import BidAnnouncement
from src.app.models.company_profiles import AccountQualificationFact
from src.app.schemas.predictions import PredictPriceResponse
from src.app.services.evaluation_rules import (
    CREDIT_GRADE_SCORES,
    credit_score_for_grade,
    demand_agency_credit_deduction,
    find_credit_grade,
)

# 표기: (등급군, 20점 기준, 10점 기준, 별표 9 감점)
_EXPECTED = {
    **dict.fromkeys(
        ("AAA", "AA+", "AA0", "AA-", "A+", "A0", "A-", "AAA ~ A-", "AA", "A"),
        ("AAA ~ A-", "20", "10", "0"),
    ),
    "BBB+": ("BBB+", "19.8", "9.8", "0.2"),
    **dict.fromkeys(("BBB0", "BBB"), ("BBB0", "19.6", "9.6", "0.4")),
    **dict.fromkeys(("BBB-", "bbb-", " BBB - "), ("BBB-", "19.4", "9.4", "0.6")),
    **dict.fromkeys(("BB+", "BB0", "BB", "BB+ ~ BB0"), ("BB+ ~ BB0", "19.2", "9.2", "0.8")),
    **dict.fromkeys(("BB-", "bb-", "BB -"), ("BB-", "19.0", "9.0", "1.0")),
    **dict.fromkeys(("B+", "B0", "B-", "B", "B+ ~ B-"), ("B+ ~ B-", "18.8", "8.8", "1.2")),
    **dict.fromkeys(("CCC+", "CCC", "CC", "C", "D", "CCC+ 이하"), ("CCC+ 이하", "16", "7", "5.0")),
}


def test_every_grade_notation_uses_its_own_row():
    registered = {
        code for row in CREDIT_GRADE_SCORES for code in (row.grade_group, *row.grade_codes)
    }
    assert registered <= set(_EXPECTED)

    actual = {}
    for notation in _EXPECTED:
        row = find_credit_grade(notation)
        actual[notation] = (
            row.grade_group if row else None,
            credit_score_for_grade(notation, Decimal("20")),
            credit_score_for_grade(notation, Decimal("10")),
            demand_agency_credit_deduction(notation),
        )

    assert actual == {
        notation: (group, Decimal(at_20), Decimal(at_10), Decimal(deduction))
        for notation, (group, at_20, at_10, deduction) in _EXPECTED.items()
    }


def test_unknown_notations_stay_unresolved():
    for notation in (None, "", "-", "ZZZ", "BBB\uff0d", "BB\u2013"):
        assert find_credit_grade(notation) is None


def test_recommend_scores_bbb_minus_member(client, isolated_db, monkeypatch):
    monkeypatch.setattr(
        evaluations,
        "predict_price_api",
        lambda payload, request, db, user=None: PredictPriceResponse(
            status="success",
            optimal_price=440_000_000,
            prediction_rate=88.0,
            model_name="대역 모델",
            model_id="default-model",
            requested_model="default-model",
            fallback_used=False,
            fallback_reason=None,
            message="테스트용 예측 대역 응답",
        ),
    )
    isolated_db.add(AccountQualificationFact(user_id=10, version="1.0", credit_grade="BBB-"))
    bid = BidAnnouncement(
        bid_ntce_nm="신용등급 시험 공고",
        bid_ntce_no="CREDIT-MINUS-001",
        bid_ntce_ord="000",
        ntce_instt_nm="테스트 공고기관",
        dminstt_nm="테스트 수요기관",
        base_amount=500_000_000,
        presmpt_prce=500_000_000,
        bid_ntce_dt=utcnow(),
        bid_clse_dt=utcnow(),
        openg_dt=utcnow(),
        category="Servc",
        raw_data={
            "prearngPrceDcsnMthdNm": "복수예가",
            "sucsfbidMthdNm": "시설분야용역 적격심사 추정가격 5억원 이상",
            "sucsfbidLwltRate": "89.995",
            "srvceDivNm": "일반용역",
            "totPrdprcNum": "12",
            "drwtPrdprcNum": "3",
        },
    )
    isolated_db.add(bid)
    isolated_db.commit()

    app.dependency_overrides[require_current_user] = lambda: SimpleNamespace(id=10)
    try:
        response = client.post(
            "/api/v1/evaluations/recommend",
            json={
                "bid_id": bid.id,
                "overrides": {
                    "quant_items": {"performance": 20.0, "labor_plan": 10.0},
                    "max_price_score": 60.0,
                    "multiplier": 2.0,
                    "pass_threshold": 95.0,
                },
            },
        )
    finally:
        app.dependency_overrides.pop(require_current_user, None)

    assert response.status_code == 200, response.text
    payload = response.json()
    items = {item["item_key"]: item["score"] for item in payload["non_price_items"]}
    assert items["management"] == "9.4"
    assert payload["applied_management_grade"] == "BBB-"
