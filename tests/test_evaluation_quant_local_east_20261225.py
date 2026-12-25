"""경북·대구 시·도 일반용역·단순노무 정량평가 배점표 회귀 시험.

기대값은 원문 배점표(data/sources/qualification/files)에서 손으로 계산했습니다.
새 심볼은 시험 함수 안에서 import 해 기준 코드에서는 단언 실패로 떨어집니다.
"""

from __future__ import annotations

import importlib.util
from dataclasses import replace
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

RECOMMEND_URL = "/api/v1/evaluations/recommend"

_REGIONS = {
    "gb": ("47", "47000", "경상북도"),
    "daegu": ("27", "27000", "대구광역시"),
}
_RULES = {
    ("gb", "SIMPLE_LABOR"): "SERVC_LOCAL_GB_20260108_ATTACH_01",
    ("gb", "GENERAL"): "SERVC_LOCAL_GB_20260108_ATTACH_04",
    ("daegu", "SIMPLE_LABOR"): "SERVC_LOCAL_DAEGU_20260511_ATTACH_01",
}
_METHODS = {"SIMPLE_LABOR": "단순노무 일반용역 적격심사", "GENERAL": "일반용역 적격심사"}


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


def _bid(db, region: str, service_type: str, price: int, raw: dict | None = None):
    code, rgn_cd, name = _REGIONS[region]
    institution_code = f"INST-{code}"
    if db.query(G2BDemandInstitution).filter_by(dminstt_cd=institution_code).first() is None:
        db.add(
            G2BDemandInstitution(
                dminstt_cd=institution_code,
                dminstt_nm=f"{name}청",
                jrsdctn_div_nm="지방자치단체",
                rgn_cd=rgn_cd,
                rgn_nm=name,
                toplvl_instt_nm=name,
                raw_json={},
            )
        )
    bid = BidAnnouncement(
        bid_ntce_no=f"LQE-{region}-{service_type[:1]}-{price}-{len(raw or {})}",
        bid_ntce_ord="000",
        bid_ntce_nm=f"{name} 청사 청소용역",
        category="Servc",
        base_amount=price,
        bid_clse_dt=utcnow(),
        openg_dt=utcnow(),
        presmpt_prce=price,
        ntce_instt_nm=f"{name}청",
        dminstt_nm=f"{name}청",
        bid_ntce_dt=utcnow(),
        raw_data={
            "prearngPrceDcsnMthdNm": "복수예가",
            "totPrdprcNum": "12",
            "drwtPrdprcNum": "3",
            "srvceDivNm": "일반용역",
            "expected_service_type": service_type,
            "cntrctCnclsMthdNm": "지방자치단체 제한경쟁",
            "sucsfbidMthdNm": _METHODS[service_type],
            "sucsfbidLwltRate": "87.745",
            "dminsttCd": institution_code,
            "ntceInsttCd": institution_code,
            **(raw or {}),
        },
    )
    db.add(bid)
    db.commit()
    db.refresh(bid)
    return bid


def _recommend(client, bid, **overrides) -> dict:
    overrides.setdefault("local_service_type", bid.raw_data["expected_service_type"])
    response = client.post(RECOMMEND_URL, json={"bid_id": bid.id, "overrides": overrides})
    assert response.status_code == 200, response.text
    return response.json()


# 손 계산: 이행실적 + 신용평가등급(지역·구간표) + 지역업체 + 근로조건
@pytest.mark.parametrize(
    ("region", "service_type", "price", "grade", "items", "expected"),
    [
        # 경북 단순노무 5억 미만: 9 + BB- 10점열 10 + 3 + 5
        (
            "gb",
            "SIMPLE_LABOR",
            300_000_000,
            "BB-",
            {"performance": 9, "regional_participation": 3, "labor_plan": 5},
            "27",
        ),
        # 경북 단순노무 5억 이상: 17 + B0 20점열 17 + 4 + 5
        (
            "gb",
            "SIMPLE_LABOR",
            700_000_000,
            "B0",
            {"performance": 17, "regional_participation": 4, "labor_plan": 5},
            "43",
        ),
        # 경북 일반 5억 미만: 8 + BB+ 15점열 15 + 4
        (
            "gb",
            "GENERAL",
            300_000_000,
            "BB+",
            {"performance": 8, "regional_participation": 4},
            "27",
        ),
        # 경북 일반 10억 이상: 23 + CCC 20점열 16 + 2
        (
            "gb",
            "GENERAL",
            1_200_000_000,
            "CCC",
            {"performance": 23, "regional_participation": 2},
            "41",
        ),
        # 대구 2억 이상: 6 + BBB0 24.6 + 1 + 5
        (
            "daegu",
            "SIMPLE_LABOR",
            300_000_000,
            "BBB0",
            {"performance": 6, "regional_participation": 1, "labor_plan": 5},
            "36.6",
        ),
        # 대구 2억 미만: 등급 미제출 최저 20 + 5
        ("daegu", "SIMPLE_LABOR", 100_000_000, "없음", {"labor_plan": 5}, "25"),
    ],
)
def test_item_inputs_produce_non_price_score_and_price(
    client, isolated_db, as_user, region, service_type, price, grade, items, expected
):
    as_user(10)
    bid = _bid(isolated_db, region, service_type, price)

    payload = _recommend(client, bid, quant_items=items, management_grade=grade)

    assert payload["non_price_score"] == expected, payload
    assert payload["quant_source"] == "REGISTRY_TABLE"
    assert payload["rule_id"] == _RULES[(region, service_type)]
    assert payload["member_bid"] is not None
    assert payload["quant_score_table"]["local_input"] is True


@pytest.mark.parametrize(("region", "price"), [("gb", 300_000_000), ("daegu", 300_000_000)])
def test_missing_labor_plan_blocks_and_names_item(client, isolated_db, as_user, region, price):
    as_user(10)
    bid = _bid(isolated_db, region, "SIMPLE_LABOR", price)

    payload = _recommend(
        client,
        bid,
        management_grade="BBB0",
        quant_items={"performance": 5, "regional_participation": 0},
    )

    assert payload["status"] == "blocked"
    assert "LOCAL_QUANT_REQUIRED" in payload["blocked_reason"]
    assert "근로조건" in payload["blocked_reason"]


def test_labor_plan_over_limit_is_rejected(client, isolated_db, as_user):
    as_user(10)
    bid = _bid(isolated_db, "daegu", "SIMPLE_LABOR", 100_000_000)

    payload = _recommend(client, bid, management_grade="AAA", quant_items={"labor_plan": 6})

    assert payload["status"] == "blocked"
    assert "LOCAL_QUANT_REQUIRED" not in payload["blocked_reason"]
    assert "근로조건" in payload["blocked_reason"]


def test_gb_general_rejects_labor_plan(client, isolated_db, as_user):
    as_user(10)
    bid = _bid(isolated_db, "gb", "GENERAL", 300_000_000)

    payload = _recommend(
        client,
        bid,
        management_grade="AAA",
        quant_items={"performance": 8, "regional_participation": 4, "labor_plan": 5},
    )

    assert payload["status"] == "blocked"
    assert "labor_plan" in payload["blocked_reason"]
    assert "배점표에 없는 항목" in payload["blocked_reason"]


@pytest.mark.parametrize(
    ("region", "price", "items", "expected"),
    [
        # 경북 일반 5억 미만 수행능력 한도 26(11+15): 8 + 15 = 23 이라 가점 3 만, 지역 4 는 별도
        ("gb", 300_000_000, {"performance": 8, "regional_participation": 4, "reputation": 5}, "30"),
        # 감점은 그대로 뺍니다: 8 + 15 + 4 - 5
        (
            "gb",
            300_000_000,
            {"performance": 8, "regional_participation": 4, "reputation": -5},
            "22",
        ),
    ],
)
def test_gb_reputation_is_capped_by_ability_limit(
    client, isolated_db, as_user, region, price, items, expected
):
    as_user(10)
    bid = _bid(isolated_db, region, "GENERAL", price)

    payload = _recommend(client, bid, management_grade="BB+", quant_items=items)

    assert payload["non_price_score"] == expected, payload


def test_daegu_reputation_cap_includes_region_but_not_labor(client, isolated_db, as_user):
    as_user(10)
    bid = _bid(isolated_db, "daegu", "SIMPLE_LABOR", 300_000_000)

    payload = _recommend(
        client,
        bid,
        management_grade="AAA",
        quant_items={
            "performance": 6,
            "regional_participation": 1,
            "labor_plan": 0,
            "reputation": 5.5,
        },
    )

    # 수행능력 한도 35(7+25+3)에서 32 를 채워 가점 3 만 반영합니다. 근로조건은 한도 밖입니다.
    assert payload["non_price_score"] == "35", payload


@pytest.mark.parametrize("region", ["gb", "daegu"])
def test_consortium_ban_does_not_grant_region_points(client, isolated_db, as_user, region):
    as_user(10)
    bid = _bid(
        isolated_db,
        region,
        "SIMPLE_LABOR",
        300_000_000,
        raw={"cmmnSpldmdMethdNm": "(없음)공동수급불허"},
    )

    payload = _recommend(
        client, bid, management_grade="AAA", quant_items={"performance": 7, "labor_plan": 5}
    )

    assert payload["status"] == "blocked"
    assert "지역업체 참여도" in payload["blocked_reason"]


@pytest.mark.parametrize(
    ("region", "service_type", "price", "band_key", "item_limits"),
    [
        ("gb", "SIMPLE_LABOR", 499_999_999, "200m_500m", ("11", "10", "4", "5", "70")),
        ("gb", "SIMPLE_LABOR", 500_000_000, "500m_1b", ("21", "20", "4", "5", "50")),
        ("gb", "GENERAL", 499_999_999, "200m_500m", ("11", "15", "4", None, "70")),
        ("gb", "GENERAL", 500_000_000, "500m_1b", ("26", "20", "4", None, "50")),
        ("daegu", "SIMPLE_LABOR", 199_999_999, "under_200m", (None, "25", None, "5", "70")),
        ("daegu", "SIMPLE_LABOR", 200_000_000, "200m_500m", ("7", "25", "3", "5", "60")),
    ],
)
def test_band_boundaries_and_limits(
    client, isolated_db, as_user, region, service_type, price, band_key, item_limits
):
    as_user(10)
    bid = _bid(isolated_db, region, service_type, price)

    payload = _recommend(client, bid, management_grade="AAA", quant_items={})

    table = payload["quant_score_table"]
    assert table is not None, payload
    assert table["active_band_key"] == band_key
    band = next(row for row in table["bands"] if row["band_key"] == band_key)
    limits = {item["item_key"]: item["limit"] for item in band["items"]}
    keys = ("performance", "management", "regional_participation", "labor_plan", "price")
    assert tuple(limits.get(key) for key in keys) == item_limits


# 별표 5(경북)·별표 6(대구)의 등급 점수 전체. 열은 2억 미만, 2~5억, 5~10억, 10억 이상입니다.
_GB_SIMPLE_GRADES = {
    "AAA": (10, 10, 20, 20),
    "BBB-": (10, 10, 20, 20),
    "BB+": (10, 10, 19, 19),
    "BB0": (10, 10, 19, 19),
    "BB-": (10, 10, 18, 18),
    "B+": (9, 9, 17, 17),
    "B-": (9, 9, 17, 17),
    "CCC+": (8, 8, 16, 16),
    "D": (8, 8, 16, 16),
    "없음": (8, 8, 16, 16),
}
_GB_GENERAL_GRADES = {
    "AAA": (15, 15, 20, 20),
    "BBB-": (15, 15, 20, 20),
    "BB+": (15, 15, 19, 19),
    "BB-": (14, 14, 18, 18),
    "B0": (13, 13, 17, 17),
    "CCC": (12, 12, 16, 16),
    "없음": (12, 12, 16, 16),
}
_DAEGU_GRADES = {
    "AAA": "25",
    "A-": "25",
    "BBB+": "24.8",
    "BBB0": "24.6",
    "BBB-": "24.4",
    "BB+": "24.2",
    "BB0": "24.2",
    "BB-": "24",
    "B0": "23.8",
    "CCC+": "20",
    "C": "20",
    "없음": "20",
}


def test_every_credit_grade_score():
    assert importlib.util.find_spec("src.app.services.evaluation_quant_local_east") is not None
    from src.app.services.evaluation_quant_local import find_local_credit_grade
    from src.app.services.evaluation_quant_local_east import REGION_TABLES

    expected = {
        "SERVC_LOCAL_GB_20260108_ATTACH_01": _GB_SIMPLE_GRADES,
        "SERVC_LOCAL_GB_20260108_ATTACH_04": _GB_GENERAL_GRADES,
        "SERVC_LOCAL_DAEGU_20220930_ATTACH_01": {k: (v,) * 4 for k, v in _DAEGU_GRADES.items()},
        "SERVC_LOCAL_DAEGU_20260511_ATTACH_01": {k: (v,) * 4 for k, v in _DAEGU_GRADES.items()},
    }
    assert set(REGION_TABLES) == set(expected)
    for rule_id, grades in expected.items():
        table = REGION_TABLES[rule_id]
        for code, scores in grades.items():
            grade = find_local_credit_grade(table, code)
            assert grade is not None, (rule_id, code)
            actual = tuple(grade.score_for(band.band_key) for band in table.bands)
            assert actual == tuple(Decimal(str(s)) for s in scores), (rule_id, code)


def test_registered_tables_total_100_and_match_rule_price_limits():
    assert importlib.util.find_spec("src.app.services.evaluation_quant_local_east") is not None
    from src.app.services.evaluation_quant_local import LOCAL_QUANT_SCORE_TABLES
    from src.app.services.evaluation_quant_local_east import REGION_TABLES
    from src.app.services.evaluation_rules import quant_band_scored_limit_total
    from src.app.services.evaluation_rules_local import LOCAL_RULES

    rules = {rule.rule_id: rule for rule in LOCAL_RULES}
    for rule_id, table in REGION_TABLES.items():
        assert LOCAL_QUANT_SCORE_TABLES[rule_id] is table
        assert table.region_auto is False
        for band in table.bands:
            limits = {item.item_key: item.limit for item in band.items}
            assert quant_band_scored_limit_total(band) == Decimal("100"), (rule_id, band.band_key)
            price = (band.upper_bound or Decimal("2000000000")) - 1
            price_band = next(
                row
                for row in rules[rule_id].price_bands
                if row.upper_bound is None or price < row.upper_bound
            )
            assert limits["price"] == price_band.max_price_score, (rule_id, band.band_key)


def test_duplicate_rule_id_across_region_tables_is_an_error():
    from src.app.services import evaluation_quant_local

    merge = getattr(evaluation_quant_local, "merge_region_tables", None)
    assert merge is not None
    with pytest.raises(ValueError, match="R1"):
        merge({"R1": object()}, {"R1": object()})


def test_ability_includes_labor_widens_reputation_cap():
    assert importlib.util.find_spec("src.app.services.evaluation_quant_local_east") is not None
    from src.app.services.evaluation_quant_local_east import REGION_TABLES

    table = REGION_TABLES["SERVC_LOCAL_DAEGU_20260511_ATTACH_01"]
    band = table.bands[1]
    qualification = SimpleNamespace(
        quant_items={
            "performance": 6,
            "regional_participation": 1,
            "labor_plan": 0,
            "reputation": 5.5,
        },
        performance_score=0.0,
        labor_plan_score=0.0,
        management_score=0.0,
        credibility_score=0.0,
        management_grade="AAA",
    )

    narrow, _, _ = evaluations._resolve_local_quant_inputs(qualification, table, band)
    wide, _, _ = evaluations._resolve_local_quant_inputs(
        qualification, replace(table, ability_includes_labor=True), band
    )

    # 근로조건 0점이면 한도만 5 늘어 가점 5.5 를 모두 반영합니다(35 에서 3, 40 에서 5.5).
    assert narrow.reputation == Decimal("3")
    assert wide.reputation == Decimal("5.5")
