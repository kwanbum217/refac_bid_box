"""경기·서울·인천 시·도 일반용역 정량평가 배점표 회귀 시험.

기대값은 원문 배점표에서 손으로 계산했습니다. 새 심볼은 시험 함수 안에서 import 해
기준 코드에서는 단언 실패로 떨어집니다.
"""

from __future__ import annotations

import importlib.util
from decimal import Decimal
from types import SimpleNamespace

import pytest

from src.app.api.v1 import evaluations
from src.app.api.v1.evaluations import require_current_user
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.bids import BidAnnouncement
from src.app.models.company_profiles import AccountQualificationFact
from src.app.models.demand_institutions import G2BDemandInstitution
from src.app.schemas.predictions import PredictPriceResponse

RECOMMEND_URL = "/api/v1/evaluations/recommend"

_REGIONS = {
    "gg": ("41", "41000", "경기도"),
    "seoul": ("11", "11000", "서울특별시"),
    "incheon": ("28", "28000", "인천광역시"),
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


def _bid(
    db,
    region: str,
    *,
    estimated_price: int,
    raw: dict | None = None,
    method: str = "일반용역 적격심사",
    service_type: str = "GENERAL",
) -> BidAnnouncement:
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
        bid_ntce_no=f"LQ-{region}-{estimated_price}-{len(raw or {})}-{method[:2]}",
        bid_ntce_ord="000",
        bid_ntce_nm=f"{name} 청사 청소용역",
        category="Servc",
        base_amount=estimated_price,
        bid_clse_dt=utcnow(),
        openg_dt=utcnow(),
        presmpt_prce=estimated_price,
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
            "sucsfbidMthdNm": method,
            "sucsfbidLwltRate": "87.995",
            "dminsttCd": institution_code,
            "ntceInsttCd": institution_code,
            **(raw or {}),
        },
    )
    db.add(bid)
    db.commit()
    db.refresh(bid)
    return bid


def _facts(db, user_id: int, **kwargs) -> None:
    db.add(AccountQualificationFact(user_id=user_id, version="1.0", **kwargs))
    db.commit()


def _recommend(client, bid, **overrides) -> dict:
    overrides.setdefault("local_service_type", bid.raw_data["expected_service_type"])
    response = client.post(RECOMMEND_URL, json={"bid_id": bid.id, "overrides": overrides})
    assert response.status_code == 200, response.text
    return response.json()


def _region_notes(payload: dict) -> list[str]:
    return [
        item["note"]
        for band in payload["quant_score_table"]["bands"]
        for item in band["items"]
        if item["item_key"] == "regional_participation"
    ]


# 손 계산: 이행실적 + 신용평가등급 점수(지역·구간표) + 지역 + 신인도
@pytest.mark.parametrize(
    ("region", "price", "grade", "items", "expected"),
    [
        # 경기 2억~5억: 12 + BB- 14 + 3
        ("gg", 300_000_000, "BB-", {"performance": 12, "regional_participation": 3}, "29"),
        # 경기 10억 이상: 33 + BBB0 30 + 2
        ("gg", 1_500_000_000, "BBB0", {"performance": 33, "regional_participation": 2}, "65"),
        # 서울 2억~5억: 6 + BB- 19.2 + 1
        ("seoul", 300_000_000, "BB-", {"performance": 6, "regional_participation": 1}, "26.2"),
        # 서울 5억~10억: 15 + B0 28.2 + 3
        ("seoul", 700_000_000, "B0", {"performance": 15, "regional_participation": 3}, "46.2"),
        # 서울 2억 미만: 등급 없음 0점
        ("seoul", 100_000_000, "없음", {}, "0"),
        # 인천 2억~5억: 11 + BBB0 14.4 + 3
        ("incheon", 300_000_000, "BBB0", {"performance": 11, "regional_participation": 3}, "28.4"),
        # 인천 5억~10억: BBB0 19.4 (조달청 20점 기준 19.6 이 아님)
        ("incheon", 700_000_000, "BBB0", {"performance": 24, "regional_participation": 0}, "43.4"),
        # 인천 2억 미만: CCC 5 + 신인도 특별 2 (한도 10 안)
        ("incheon", 100_000_000, "CCC", {"reputation": 2}, "7"),
    ],
)
def test_item_inputs_produce_non_price_score_and_price(
    client, isolated_db, as_user, region, price, grade, items, expected
):
    as_user(10)
    method = "단순노무 일반용역 적격심사" if region == "gg" else "일반용역 적격심사"
    service_type = "SIMPLE_LABOR" if region == "gg" else "GENERAL"
    bid = _bid(isolated_db, region, estimated_price=price, method=method, service_type=service_type)

    payload = _recommend(client, bid, quant_items=items, management_grade=grade)

    assert payload["non_price_score"] == expected, payload
    assert payload["quant_source"] == "REGISTRY_TABLE"
    assert payload["member_bid"] is not None
    assert payload["quant_score_table"]["local_input"] is True


def test_profile_grade_is_used_without_total(client, isolated_db, as_user):
    as_user(10)
    _facts(isolated_db, 10, credit_grade="BBB-")
    bid = _bid(
        isolated_db,
        "gg",
        estimated_price=100_000_000,
        method="단순노무 일반용역 적격심사",
        service_type="SIMPLE_LABOR",
    )

    payload = _recommend(client, bid)

    # 경기 2억 미만 BBB- 는 10점입니다.
    assert payload["non_price_score"] == "10", payload
    assert payload["applied_management_grade"] == "BBB-"
    assert any("신인도" in warning for warning in payload["warnings"])


def test_reputation_bonus_is_capped_by_ability_limit(client, isolated_db, as_user):
    as_user(10)
    bid = _bid(
        isolated_db,
        "gg",
        estimated_price=300_000_000,
        method="단순노무 일반용역 적격심사",
        service_type="SIMPLE_LABOR",
    )

    payload = _recommend(
        client,
        bid,
        management_grade="AAA",
        quant_items={"performance": 10, "regional_participation": 3, "reputation": 6.5},
    )

    # 수행능력 한도 27(12+15)에서 25 를 채웠으므로 가점은 2 만 반영하고 지역 3 은 별도입니다.
    assert payload["non_price_score"] == "30", payload


def test_total_input_matches_base_code_result(client, isolated_db, as_user):
    as_user(10)
    bid = _bid(isolated_db, "incheon", estimated_price=300_000_000)

    payload = _recommend(client, bid, manual_non_price_score=25)

    assert payload["non_price_score"] == "25"
    assert payload["quant_source"] == "USER_INPUT_UNVERIFIED"
    assert payload["quant_score_table"] is None
    assert (payload.get("local_quant_input_table") or {}).get("local_input") is True


def test_items_override_member_profile_total(client, isolated_db, as_user):
    as_user(10)
    _facts(isolated_db, 10, credit_grade="BB-", non_price_quant_score=Decimal("50"))
    bid = _bid(
        isolated_db,
        "gg",
        estimated_price=300_000_000,
        method="단순노무 일반용역 적격심사",
        service_type="SIMPLE_LABOR",
    )

    default = _recommend(client, bid)
    itemized = _recommend(client, bid, quant_items={"performance": 12, "regional_participation": 3})

    assert default["non_price_score"] == "50"
    assert itemized["non_price_score"] == "29", itemized


def test_missing_performance_blocks_and_names_item(client, isolated_db, as_user):
    as_user(10)
    bid = _bid(isolated_db, "seoul", estimated_price=300_000_000)

    payload = _recommend(client, bid, management_grade="BBB0", quant_items={})

    assert payload["status"] == "blocked"
    assert "LOCAL_QUANT_REQUIRED" in payload["blocked_reason"]
    assert "이행실적" in payload["blocked_reason"]
    assert "지역업체 참여도" in payload["blocked_reason"]
    assert "원문 미반영" not in payload["blocked_reason"]
    assert payload["quant_score_table"]["local_input"] is True


def test_missing_grade_is_not_assumed(client, isolated_db, as_user):
    as_user(10)
    bid = _bid(isolated_db, "seoul", estimated_price=100_000_000)

    payload = _recommend(client, bid)

    assert payload["status"] == "blocked"
    assert "경영상태" in payload["blocked_reason"]


@pytest.mark.parametrize("basis", ["본사소재지", "전국", "지역제한 없음"])
def test_location_basis_name_does_not_grant_region_points(client, isolated_db, as_user, basis):
    as_user(10)
    bid = _bid(
        isolated_db,
        "seoul",
        estimated_price=300_000_000,
        raw={"rgnLmtBidLocplcJdgmBssNm": basis},
    )

    payload = _recommend(client, bid, management_grade="BBB0", quant_items={"performance": 7})

    assert payload["status"] == "blocked", payload
    assert "지역업체 참여도" in payload["blocked_reason"]


@pytest.mark.parametrize("raw", [{"cmmnSpldmdMethdNm": "(없음)공동수급불허"}])
def test_region_points_are_automatic_only_when_notice_confirms(client, isolated_db, as_user, raw):
    as_user(10)
    bid = _bid(isolated_db, "seoul", estimated_price=300_000_000, raw=raw)

    payload = _recommend(client, bid, management_grade="BBB0", quant_items={"performance": 7})

    assert payload["non_price_score"] == "30", payload


@pytest.mark.parametrize("region", ["gg", "seoul"])
def test_consortium_ban_keeps_automatic_region_points(client, isolated_db, as_user, region):
    as_user(10)
    raw = {"cmmnSpldmdMethdNm": "(없음)공동수급불허"}
    bid = _bid(isolated_db, region, estimated_price=300_000_000, raw=raw)

    payload = _recommend(client, bid, management_grade="BBB0", quant_items={"performance": 7})

    assert payload["status"] != "blocked", payload
    notes = _region_notes(payload)
    assert notes
    assert all("공동수급 불허" in note for note in notes)


# 인천 2억~5억: 이행실적 7 + BBB0 14.4 + 지역 3. 2025-06 은 484호, 2026-06 은 488호입니다.
@pytest.mark.parametrize("notice_date", ["2025-06-01 10:00:00", "2026-06-01 10:00:00"])
def test_incheon_consortium_ban_asks_region_points(client, isolated_db, as_user, notice_date):
    as_user(10)
    raw = {"cmmnSpldmdMethdNm": "(없음)공동수급불허", "bidNtceDt": notice_date}
    bid = _bid(isolated_db, "incheon", estimated_price=300_000_000, raw=raw)

    missing = _recommend(client, bid, management_grade="BBB0", quant_items={"performance": 7})
    entered = _recommend(
        client,
        bid,
        management_grade="BBB0",
        quant_items={"performance": 7, "regional_participation": 3},
    )

    assert missing["status"] == "blocked", missing
    assert "LOCAL_QUANT_REQUIRED" in missing["blocked_reason"]
    assert "지역업체 참여도" in missing["blocked_reason"]
    assert entered["non_price_score"] == "24.4", entered
    notes = _region_notes(entered)
    assert notes
    assert all("합산한다고" in note and "참여비율로 평가한다고" in note for note in notes)


# 인천 2억~5억 이행실적 12 + BBB0 14.4, 지역 0점, 가점 4.25 신청.
# 484호(2025-12-24 전 공고)는 가산 한도가 지역을 포함한 30, 488호는 지역을 뺀 27입니다.
@pytest.mark.parametrize(
    ("notice_date", "expected"),
    [("2025-06-01 10:00:00", "30"), ("2026-06-01 10:00:00", "27")],
)
def test_incheon_versions_differ_in_bonus_cap(client, isolated_db, as_user, notice_date, expected):
    as_user(10)
    bid = _bid(isolated_db, "incheon", estimated_price=300_000_000, raw={"bidNtceDt": notice_date})

    payload = _recommend(
        client,
        bid,
        management_grade="BBB0",
        quant_items={"performance": 12, "regional_participation": 0, "reputation": 4.25},
    )

    assert Decimal(payload["non_price_score"]) == Decimal(expected), payload


# 경기 2억~5억: 한도 27, 이행실적 10 + AAA 15 = 25 이므로 가점은 2 까지입니다.
@pytest.mark.parametrize(("bonus", "expected"), [(1.9, "29.9"), (2, "30"), (2.1, "30")])
def test_reputation_bonus_near_cap(client, isolated_db, as_user, bonus, expected):
    as_user(10)
    bid = _bid(isolated_db, "gg", estimated_price=300_000_000)

    payload = _recommend(
        client,
        bid,
        management_grade="AAA",
        quant_items={"performance": 10, "regional_participation": 3, "reputation": bonus},
    )

    assert Decimal(payload["non_price_score"]) == Decimal(expected), payload


@pytest.mark.parametrize(
    ("region", "performance", "floor", "expected"),
    [("gg", 12, -5, "25"), ("seoul", 7, -22, "8"), ("incheon", 12, -12, "17.4")],
)
def test_reputation_penalty_floor(
    client, isolated_db, as_user, region, performance, floor, expected
):
    as_user(10)
    bid = _bid(isolated_db, region, estimated_price=300_000_000)
    items = {"performance": performance, "regional_participation": 3}

    at_floor = _recommend(
        client, bid, management_grade="BBB0", quant_items={**items, "reputation": floor}
    )
    below = _recommend(
        client, bid, management_grade="BBB0", quant_items={**items, "reputation": floor - 0.1}
    )

    assert Decimal(at_floor["non_price_score"]) == Decimal(expected), at_floor
    assert below["status"] == "blocked", below
    assert "QUANT_" in below["blocked_reason"]


def test_over_limit_input_is_rejected(client, isolated_db, as_user):
    as_user(10)
    bid = _bid(isolated_db, "seoul", estimated_price=300_000_000)

    payload = _recommend(
        client,
        bid,
        management_grade="BBB0",
        quant_items={"performance": 8, "regional_participation": 3},
    )

    assert payload["status"] == "blocked"
    assert "QUANT_LIMIT_EXCEEDED" in payload["blocked_reason"]


def test_registered_tables_total_100_and_match_rule_price_limits():
    assert importlib.util.find_spec("src.app.services.evaluation_quant_local") is not None
    from src.app.services.evaluation_quant_local import LOCAL_QUANT_SCORE_TABLES
    from src.app.services.evaluation_rules import quant_band_scored_limit_total
    from src.app.services.evaluation_rules_local import (
        GG_744_RULES,
        GG_751_RULES,
        GN_HOUSEHOLD_SIMPLE_RULES,
        LOCAL_RULES,
    )

    rules = {
        rule.rule_id: rule
        for rule in (*LOCAL_RULES, *GG_744_RULES, *GG_751_RULES, *GN_HOUSEHOLD_SIMPLE_RULES)
    }
    waste_rule_ids = {
        "SERVC_LOCAL_DAEGU_20220930_ATTACH_04",
        "SERVC_LOCAL_DAEGU_20260511_ATTACH_04",
        "SERVC_LOCAL_GANGWON_20230611_ATTACH_02",
        "SERVC_LOCAL_GANGWON_20230611_ATTACH_03",
        "SERVC_LOCAL_JEONBUK_20240118_ATTACH_03",
        "SERVC_LOCAL_SEJONG_20251201_ATTACH_04",
        "SERVC_LOCAL_SEJONG_20251201_ATTACH_4_2",
        "SERVC_LOCAL_ULSAN_20220810_ATTACH_02",
    }
    assert waste_rule_ids <= LOCAL_QUANT_SCORE_TABLES.keys()
    for rule_id, table in LOCAL_QUANT_SCORE_TABLES.items():
        rule = rules[rule_id]
        lower = Decimal("0")
        for band in table.bands:
            limits = {item.item_key: item.limit for item in band.items}
            total = quant_band_scored_limit_total(band)
            assert total == Decimal("100"), (rule_id, band.band_key)
            price = band.upper_bound - 1 if band.upper_bound is not None else lower
            lower = band.upper_bound or lower
            price_band = next(
                row
                for row in rule.price_bands
                if row.upper_bound is None or price < row.upper_bound
            )
            assert limits["price"] == price_band.max_price_score, (rule_id, band.band_key)


def test_detail_template_uses_local_table_without_unloaded_wording():
    from pathlib import Path

    template = Path("src/app/templates/bids/detail.html").read_text(encoding="utf-8")

    assert "local_quant_input_table" in template
    assert "keepZero" in template
    assert "limit_kind === 'fixed'" in template
