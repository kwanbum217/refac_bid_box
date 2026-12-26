"""경상북도 폐기물처리용역 적격심사 배점표(예규 1568호 별표 4, 1571호 별표 3) 시험.

기대값은 원문 별표(이행실적 26/16, 별표 5 폐기물 열 20점·10점, 지역 4, 신인도 ±5)에서 손으로
계산했습니다. 공개 라우트로 확인해 기준 코드에서는 단언 실패로 떨어집니다.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from src.app.api.v1 import evaluations
from src.app.api.v1.evaluations import require_current_user
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.bids import BidAnnouncement
from src.app.models.demand_institutions import G2BDemandInstitution
from src.app.schemas.predictions import PredictPriceResponse
from src.app.services.evaluation_quant_local import LOCAL_QUANT_SCORE_TABLES
from src.app.services.evaluation_rules import quant_band_scored_limit_total
from src.app.services.evaluation_rules_local import LOCAL_RULES

RECOMMEND_URL = "/api/v1/evaluations/recommend"
OLD = "SERVC_LOCAL_GB_20241212_ATTACH_05"
NEW = "SERVC_LOCAL_GB_20260108_ATTACH_03"
_NOTICE_DATE = {OLD: datetime(2025, 6, 1), NEW: datetime(2026, 6, 1)}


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


def _bid(db, rule_id: str, price: int):
    if db.query(G2BDemandInstitution).filter_by(dminstt_cd="INST-47").first() is None:
        db.add(
            G2BDemandInstitution(
                dminstt_cd="INST-47",
                dminstt_nm="경상북도청",
                jrsdctn_div_nm="지방자치단체",
                rgn_cd="47000",
                rgn_nm="경상북도",
                toplvl_instt_nm="경상북도",
                raw_json={},
            )
        )
    bid = BidAnnouncement(
        bid_ntce_no=f"GBW-{rule_id[-2:]}-{price}",
        bid_ntce_ord="000",
        bid_ntce_nm="경상북도 생활폐기물 처리용역",
        category="Servc",
        base_amount=price,
        bid_clse_dt=utcnow(),
        openg_dt=utcnow(),
        presmpt_prce=price,
        ntce_instt_nm="경상북도청",
        dminstt_nm="경상북도청",
        bid_ntce_dt=_NOTICE_DATE[rule_id],
        raw_data={
            "prearngPrceDcsnMthdNm": "복수예가",
            "totPrdprcNum": "12",
            "drwtPrdprcNum": "3",
            "srvceDivNm": "일반용역",
            "bidNtceDt": _NOTICE_DATE[rule_id].strftime("%Y-%m-%d %H:%M:%S"),
            "cntrctCnclsMthdNm": "지방자치단체 제한경쟁",
            "sucsfbidMthdNm": "폐기물처리용역 적격심사",
            "sucsfbidLwltRate": "87.745",
            "dminsttCd": "INST-47",
            "ntceInsttCd": "INST-47",
        },
    )
    db.add(bid)
    db.commit()
    db.refresh(bid)
    return bid


def _recommend(client, bid, **overrides) -> dict:
    overrides.setdefault("local_service_type", "WASTE")
    response = client.post(RECOMMEND_URL, json={"bid_id": bid.id, "overrides": overrides})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize(
    ("rule_id", "price", "grade", "items", "expected"),
    [
        # 5억 미만: 12 + BB- 10점열 10 + 3
        (OLD, 300_000_000, "BB-", {"performance": 12, "regional_participation": 3}, "25"),
        # 5억 이상: 22 + B0 20점열 17 + 4
        (OLD, 700_000_000, "B0", {"performance": 22, "regional_participation": 4}, "43"),
        # 5억 경계는 이상 열: 26 + AAA 20 + 4
        (OLD, 500_000_000, "AAA", {"performance": 26, "regional_participation": 4}, "50"),
        # 5억 미만: 10 + CCC 8 + 2
        (NEW, 300_000_000, "CCC", {"performance": 10, "regional_participation": 2}, "20"),
        # 5억 이상: 24 + BB- 18 + 0
        (NEW, 1_200_000_000, "BB-", {"performance": 24, "regional_participation": 0}, "42"),
        # 5억 미만 가점 상한: 14 + 10 = 24, 수행능력 한도 26 이라 가점 5 중 2 만 반영, 지역 4
        (
            NEW,
            300_000_000,
            "A0",
            {"performance": 14, "regional_participation": 4, "reputation": 5},
            "30",
        ),
    ],
)
def test_item_inputs_produce_non_price_score(
    client, isolated_db, as_user, rule_id, price, grade, items, expected
):
    as_user(10)
    bid = _bid(isolated_db, rule_id, price)

    payload = _recommend(client, bid, quant_items=items, management_grade=grade)

    assert payload["rule_id"] == rule_id, payload
    assert payload["non_price_score"] == expected, payload
    assert payload["quant_source"] == "REGISTRY_TABLE"


@pytest.mark.parametrize("rule_id", [OLD, NEW])
def test_missing_performance_blocks_and_names_item(client, isolated_db, as_user, rule_id):
    as_user(10)
    bid = _bid(isolated_db, rule_id, 300_000_000)

    payload = _recommend(
        client, bid, management_grade="BBB0", quant_items={"regional_participation": 4}
    )

    assert payload["status"] == "blocked", payload
    assert "LOCAL_QUANT_REQUIRED" in payload["blocked_reason"]
    assert "이행실적" in payload["blocked_reason"]


@pytest.mark.parametrize("rule_id", [OLD, NEW])
def test_over_limit_input_is_rejected(client, isolated_db, as_user, rule_id):
    as_user(10)
    bid = _bid(isolated_db, rule_id, 300_000_000)

    payload = _recommend(
        client,
        bid,
        management_grade="BBB0",
        quant_items={"performance": 17, "regional_participation": 4},
    )

    assert payload["status"] == "blocked", payload
    assert "QUANT_LIMIT_EXCEEDED" in payload["blocked_reason"]


@pytest.mark.parametrize(("rule_id", "lowest"), [(OLD, "10%"), (NEW, "0%")])
def test_band_items_match_annex(rule_id, lowest):
    table = LOCAL_QUANT_SCORE_TABLES.get(rule_id)
    assert table is not None, f"{rule_id} 배점표가 없습니다."
    rule = next(r for r in LOCAL_RULES if r.rule_id == rule_id)
    for band in table.bands:
        price = (band.upper_bound or Decimal("2000000000")) - 1
        over = price >= Decimal("500000000")
        limits = {item.item_key: str(item.limit) for item in band.items}
        assert limits == {
            "performance": "26" if over else "16",
            "management": "20" if over else "10",
            "regional_participation": "4",
            "reputation": "5",
            "price": "50" if over else "70",
        }
        assert quant_band_scored_limit_total(band) == Decimal("100")
        price_band = next(
            row for row in rule.price_bands if row.upper_bound is None or price < row.upper_bound
        )
        assert Decimal(limits["price"]) == price_band.max_price_score
        notes = {item.item_key: item.note or "" for item in band.items}
        ladder = "26/24/22/20" if over else "16/14/12/10"
        assert f"100%/70%/40%/{lowest} 이상: {ladder}점" in notes["performance"]
