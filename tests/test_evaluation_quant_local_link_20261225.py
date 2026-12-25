"""지역 모듈의 배점표가 추천 API 에서 실제로 계산되는지 확인하는 시험.

새 심볼은 시험 함수 안에서 import 해 기준 코드에서는 단언 실패로 떨어집니다.
"""

from __future__ import annotations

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
_BAN = {"cmmnSpldmdMethdNm": "(없음)공동수급불허"}
_PRICES = (100_000_000, 300_000_000, 700_000_000, 1_200_000_000)

_REGIONS = {
    "12": "전남광주통합특별시",
    "26": "부산광역시",
    "29": "광주광역시",
    "30": "대전광역시",
    "31": "울산광역시",
    "36": "세종특별자치시",
    "43": "충청북도",
    "44": "충청남도",
    "48": "경상남도",
    "50": "제주특별자치도",
    "51": "강원특별자치도",
    "52": "전북특별자치도",
}

# 규칙 ID: (시·도 코드, 용역 유형, 공고일)
_CASES = {
    "SERVC_LOCAL_GN_20230105_ATTACH_01": ("48", "GENERAL", "2026-06-01"),
    "SERVC_LOCAL_BUSAN_20250626_ATTACH_01": ("26", "GENERAL", "2026-06-01"),
    "SERVC_LOCAL_BUSAN_20250626_SIMPLE_LABOR": ("26", "SIMPLE_LABOR", "2026-06-01"),
    "SERVC_LOCAL_GANGWON_20230611_ATTACH_01": ("51", "GENERAL", "2026-06-01"),
    "SERVC_LOCAL_GANGWON_20230611_SIMPLE_LABOR": ("51", "SIMPLE_LABOR", "2026-06-01"),
    "SERVC_LOCAL_CHUNGNAM_20200201_ATTACH_01": ("44", "FACILITY", "2020-06-01"),
    "SERVC_LOCAL_CHUNGNAM_20211201_ATTACH_01": ("44", "FACILITY", "2022-06-01"),
    "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01": ("44", "FACILITY", "2026-08-01"),
    "SERVC_LOCAL_DAEJEON_20260101_ATTACH_01": ("30", "GENERAL", "2026-06-01"),
    "SERVC_LOCAL_DAEJEON_20260101_SIMPLE_LABOR": ("30", "SIMPLE_LABOR", "2026-06-01"),
    "SERVC_LOCAL_JEJU_20240101_ATTACH_01": ("50", "GENERAL", "2026-06-01"),
    "SERVC_LOCAL_JEJU_20240101_SIMPLE_LABOR": ("50", "SIMPLE_LABOR", "2026-06-01"),
    "SERVC_LOCAL_CB_20231020_ATTACH_01": ("43", "GENERAL", "2026-06-01"),
    "SERVC_LOCAL_CB_20231020_SIMPLE_LABOR": ("43", "SIMPLE_LABOR", "2026-06-01"),
    "SERVC_LOCAL_SEJONG_20251201_ATTACH_02": ("36", "FACILITY", "2026-06-01"),
    "SERVC_LOCAL_JEONBUK_20240118_ATTACH_01": ("52", "GENERAL", "2026-06-01"),
    "SERVC_LOCAL_JEONBUK_20240118_SIMPLE_LABOR": ("52", "SIMPLE_LABOR", "2026-06-01"),
    "SERVC_LOCAL_GWANGJU_20221115_ATTACH_1_1": ("29", "SIMPLE_LABOR", "2026-06-01"),
    "SERVC_LOCAL_ULSAN_20220810_ATTACH_01": ("31", "GENERAL", "2026-06-01"),
    "SERVC_LOCAL_ULSAN_20220810_SIMPLE_LABOR": ("31", "SIMPLE_LABOR", "2026-06-01"),
    "SERVC_LOCAL_GN_20230130_ATTACH_01": ("48", "BUILDING_MANAGEMENT", "2026-06-01"),
    "SERVC_LOCAL_JNGJ_20260716_ATTACH_01": ("12", "FACILITY", "2026-08-01"),
}

# 공동수급 불허 공고에서 자동 반영하는 지역업체 점수. 없는 규칙은 직접 입력합니다.
_AUTO_REGION = {
    "BUSAN": "5",
    "GANGWON_20230611_ATTACH": "5",
    "GANGWON_20230611_SIMPLE": "3",
    "CHUNGNAM": "3",
    "CB_": "5",
    "ULSAN": "5",
    "JNGJ": "4",
}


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


def _bid(db, rule_id: str, price: int, raw: dict | None = None) -> BidAnnouncement:
    code, service_type, notice_date = _CASES[rule_id]
    name = _REGIONS[code]
    institution_code = f"INST-{code}"
    # 광주 별표 1-1 은 광역 본청이 아니라 자치구 공고에 적용됩니다.
    institution = f"{name} 북구청" if code == "29" else f"{name}청"
    if db.query(G2BDemandInstitution).filter_by(dminstt_cd=institution_code).first() is None:
        db.add(
            G2BDemandInstitution(
                dminstt_cd=institution_code,
                dminstt_nm=institution,
                jrsdctn_div_nm="지방자치단체",
                rgn_cd=f"{code}000",
                rgn_nm=name,
                toplvl_instt_nm=name,
                raw_json={},
            )
        )
    method = "일반용역 적격심사"
    if service_type == "SIMPLE_LABOR":
        method = f"단순노무 {method}"
    bid = BidAnnouncement(
        bid_ntce_no=f"LQL-{code}-{service_type[:1]}-{notice_date[:4]}-{price}",
        bid_ntce_ord="000",
        bid_ntce_nm=f"{name} 청사 청소용역",
        category="Servc",
        base_amount=price,
        bid_clse_dt=utcnow(),
        openg_dt=utcnow(),
        presmpt_prce=price,
        ntce_instt_nm=institution,
        dminstt_nm=institution,
        bid_ntce_dt=utcnow(),
        raw_data={
            "prearngPrceDcsnMthdNm": "복수예가",
            "totPrdprcNum": "12",
            "drwtPrdprcNum": "3",
            "srvceDivNm": "일반용역",
            "expected_service_type": service_type,
            "cntrctCnclsMthdNm": "지방자치단체 제한경쟁",
            "sucsfbidMthdNm": method,
            "bidNtceDt": f"{notice_date} 10:00:00",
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


def _active_items(payload: dict) -> dict[str, dict]:
    table = payload["quant_score_table"]
    band = next(row for row in table["bands"] if row["band_key"] == table["active_band_key"])
    return {item["item_key"]: item for item in band["items"]}


def _full_inputs(client, bid) -> tuple[dict, dict, str, str]:
    """빈 입력 응답의 배점표에서 (입력값, 항목, 등급, 기대 점수)를 만듭니다."""
    blocked = _recommend(client, bid)
    assert blocked["status"] == "blocked", blocked
    assert blocked.get("quant_score_table"), blocked
    items = _active_items(blocked)
    grade = blocked["quant_score_table"]["credit_grades"][0]
    entered = {
        key: float(item["limit"])
        for key, item in items.items()
        if key in ("performance", "regional_participation", "labor_plan")
        and item["limit_kind"] != "fixed"
    }
    expected = sum(
        (
            Decimal(item["limit"])
            for key, item in items.items()
            if key in ("performance", "regional_participation", "labor_plan")
        ),
        Decimal(grade["score_at_20"]),
    )
    return entered, items, grade["grade_group"], str(expected)


def test_every_region_module_rule_is_registered():
    from src.app.services.evaluation_quant_local import LOCAL_QUANT_SCORE_TABLES

    assert set(_CASES) <= set(LOCAL_QUANT_SCORE_TABLES)


@pytest.mark.parametrize("price", _PRICES)
@pytest.mark.parametrize("rule_id", _CASES)
def test_item_inputs_calculate_and_each_blank_item_blocks(
    client, isolated_db, as_user, rule_id, price
):
    as_user(10)
    bid = _bid(isolated_db, rule_id, price)
    entered, items, grade, expected = _full_inputs(client, bid)

    payload = _recommend(client, bid, quant_items=entered, management_grade=grade)

    assert payload["rule_id"] == rule_id, payload
    assert payload["quant_source"] == "REGISTRY_TABLE", payload
    assert Decimal(payload["non_price_score"]) == Decimal(expected), payload
    assert payload["member_bid"] is not None
    for key in entered:
        rest = {name: value for name, value in entered.items() if name != key}
        blocked = _recommend(client, bid, quant_items=rest, management_grade=grade)
        assert blocked["status"] == "blocked", (key, blocked)
        assert "LOCAL_QUANT_REQUIRED" in blocked["blocked_reason"]
        assert items[key]["item_name"] in blocked["blocked_reason"]
    no_grade = _recommend(client, bid, quant_items=entered)
    assert no_grade["status"] == "blocked", no_grade
    assert items["management"]["item_name"] in no_grade["blocked_reason"]


@pytest.mark.parametrize("rule_id", _CASES)
def test_region_points_under_consortium_ban(client, isolated_db, as_user, rule_id):
    as_user(10)
    bid = _bid(isolated_db, rule_id, 700_000_000, raw=_BAN)
    points = next((value for key, value in _AUTO_REGION.items() if key in rule_id), None)

    items = _active_items(_recommend(client, bid))
    region = items.get("regional_participation")

    if "JEJU" in rule_id:
        assert region is None
    elif points is None:
        assert region["limit_kind"] == "score"
    else:
        assert region["limit_kind"] == "fixed"
        assert region["limit"] == points
        assert f"{points}점을 자동 반영" in region["note"]


@pytest.mark.parametrize(
    "rule_id",
    [
        "SERVC_LOCAL_SEJONG_20251201_ATTACH_02",
        "SERVC_LOCAL_CHUNGNAM_20200201_ATTACH_01",
        "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01",
        "SERVC_LOCAL_DAEJEON_20260101_SIMPLE_LABOR",
        "SERVC_LOCAL_GANGWON_20230611_SIMPLE_LABOR",
    ],
)
def test_missing_labor_plan_blocks(client, isolated_db, as_user, rule_id):
    as_user(10)
    bid = _bid(isolated_db, rule_id, 300_000_000)
    entered, items, grade, _ = _full_inputs(client, bid)
    del entered["labor_plan"]

    payload = _recommend(client, bid, quant_items=entered, management_grade=grade)

    assert payload["status"] == "blocked", payload
    assert items["labor_plan"]["item_name"] in payload["blocked_reason"]


# 10억 이상 AAA 30점, 지역 2점, 가점 10점 신청.
# 경남(지역이 수행능력 안): 한도 70, 34+30+2=66 이라 가점 4 -> 70.
# 부산(지역이 수행능력 밖): 한도 65, 33+30=63 이라 가점 2 -> 65, 지역 2 를 더해 67.
@pytest.mark.parametrize(
    ("rule_id", "performance", "expected"),
    [
        ("SERVC_LOCAL_GN_20230105_ATTACH_01", 34, "70"),
        ("SERVC_LOCAL_BUSAN_20250626_ATTACH_01", 33, "67"),
    ],
)
def test_reputation_bonus_stays_within_ability_limit(
    client, isolated_db, as_user, rule_id, performance, expected
):
    as_user(10)
    bid = _bid(isolated_db, rule_id, 1_200_000_000)

    payload = _recommend(
        client,
        bid,
        management_grade="AAA",
        quant_items={"performance": performance, "regional_participation": 2, "reputation": 10},
    )

    assert payload.get("non_price_score") is not None, payload
    assert Decimal(payload["non_price_score"]) == Decimal(expected), payload


def test_cheongsa_labor_plan_is_added_and_region_is_entered(client, isolated_db, as_user):
    as_user(10)
    bid = _bid(isolated_db, "SERVC_LOCAL_GN_20230130_ATTACH_01", 700_000_000, raw=_BAN)
    entered, items, grade, expected = _full_inputs(client, bid)

    assert items["regional_participation"]["limit_kind"] == "score"
    assert items["labor_plan"]["limit"] == "2"
    with_labor = _recommend(client, bid, quant_items=entered, management_grade=grade)
    zero = _recommend(client, bid, quant_items={**entered, "labor_plan": 0}, management_grade=grade)
    assert Decimal(with_labor["non_price_score"]) == Decimal(expected), with_labor
    assert Decimal(with_labor["non_price_score"]) - Decimal(zero["non_price_score"]) == 2
    del entered["labor_plan"]
    blocked = _recommend(client, bid, quant_items=entered, management_grade=grade)
    assert blocked["status"] == "blocked", blocked
    assert items["labor_plan"]["item_name"] in blocked["blocked_reason"]


@pytest.mark.parametrize(
    "rule_id",
    ["SERVC_LOCAL_ULSAN_20220810_ATTACH_01", "SERVC_LOCAL_ULSAN_20220810_SIMPLE_LABOR"],
)
def test_ulsan_under_200m_has_no_region_item(client, isolated_db, as_user, rule_id):
    as_user(10)
    bid = _bid(isolated_db, rule_id, 100_000_000, raw=_BAN)

    payload = _recommend(client, bid)

    assert payload.get("quant_score_table"), payload
    assert "regional_participation" not in _active_items(payload)


def test_jeonnam_predecessor_keeps_manual_total(client, isolated_db, as_user, monkeypatch):
    as_user(10)
    rule_id = "SERVC_LOCAL_JEONNAM_20230302_ATTACH_1_1_4"
    monkeypatch.setitem(_REGIONS, "46", "전라남도")
    monkeypatch.setitem(_CASES, rule_id, ("46", "FACILITY", "2026-06-01"))
    bid = _bid(isolated_db, rule_id, 700_000_000)

    payload = _recommend(client, bid, manual_non_price_score=40)

    assert payload["rule_id"] == rule_id, payload
    assert payload["non_price_score"] == "40"
    assert payload["quant_score_table"] is None
    table = payload.get("local_quant_input_table") or {}
    assert table.get("attachment") == "별표 1", payload
    assert Decimal(str(payload["pass_threshold"])) == 95, payload
    assert Decimal(str(payload["lower_bound_rate"])) == Decimal("87.745"), payload
