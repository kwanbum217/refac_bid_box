"""낙찰하한 미달 위험 비율과 위험 완화 참고 금액 표시 시험.

정본: .orca/capsules/task_floor_miss_risk_display_20261223/capsule.yaml
- 예정가격 사정률 분포로 AI 예측가의 낙찰하한 미달 위험 비율을 계산한다.
- 과거 예정가격 변동을 반영해 위험을 낮춘 참고 금액을 원 단위 올림으로 계산한다.
- 기관별 사정률 집계를 먼저 쓰고 표본이 부족하면 낙찰방법별 전체 분포로 물러난다.
- 대상은 낙찰하한율이 있는 낙030001·낙030022·낙030029 이고 복수예가·기준 금액이 있을 때만이다.
- 기준 금액 대비 예측가·위험 완화 금액 비율과 표본 수·집계 기간을 응답에 담는다.
- 표본이 부족하거나 기준 금액이 없으면 표시하지 않고, 단가 공고는 금액을 숨긴다.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import ROUND_CEILING, Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from src.app.api.v1 import evaluations
from src.app.api.v1.evaluations import require_current_user
from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.basis_amounts import BidBasisAmount
from src.app.models.bids import BidAnnouncement
from src.app.models.company_profiles import AccountQualificationFact
from src.app.models.prearng_prices import BidPrearngPrice, InstitutionSajeongRateStat
from src.app.schemas.predictions import PredictPriceResponse
from src.app.services.sajeong_rate_stats import rebuild_institution_sajeong_rate_stats

RECOMMEND_URL = "/api/v1/evaluations/recommend"
PPS_METHOD = "시설분야용역 적격심사 추정가격 5억원 미만"

_BASE_DISTRIBUTION = {
    "scope": "institution",
    "institution_name": "테스트 수요기관",
    "category": "Servc",
    "window_days": 1095,
    "sample_count": 120,
    "min_rate": 99.0,
    "p10_rate": 99.8,
    "p50_rate": 100.2,
    "p90_rate": 100.8,
    "max_rate": 101.4,
    "rebuilt_at": "2026-12-23T00:00:00",
}


def _stats_row(
    *,
    scope: str,
    institution_name: str,
    sample_count: int = 60,
    p90: Decimal = Decimal("100.8000"),
    max_rate: Decimal = Decimal("101.4000"),
) -> InstitutionSajeongRateStat:
    return InstitutionSajeongRateStat(
        scope=scope,
        institution_name=institution_name,
        category="Servc",
        window_days=1095,
        sample_count=sample_count,
        min_rate=Decimal("99.8000"),
        max_rate=max_rate,
        p10_rate=Decimal("100.0000"),
        p50_rate=Decimal("100.3000"),
        p90_rate=p90,
        rebuilt_at=utcnow(),
    )


# --------------------------------------------------------------------------- #
# 1. 공용 계산 함수
# --------------------------------------------------------------------------- #


def test_compute_floor_miss_risk_returns_measured_risk_and_ceiling_amount():
    """예측가의 하한 미달 위험 비율과 5% 목표 완화 금액을 원 단위 올림으로 계산한다."""
    from src.app.services.floor_miss_risk import compute_floor_miss_risk

    result = compute_floor_miss_risk(
        base_amount=100_000_000,
        predicted_price=85_500_000,
        lwlt_rate=85.0,
        distribution=_BASE_DISTRIBUTION,
        method_code="낙030001",
    )
    assert result is not None
    # threshold=100.588235% -> p50(100.2, 50%)~p90(100.8, 90%) 선형 보간 24.1%.
    assert result["risk_percent"] == pytest.approx(24.1, abs=0.1)
    # q95=101.1 -> ceil(100,000,000 * 1.011 * 0.85) = 85,935,000 (정확히 정수).
    assert result["risk_reduced_amount"] == 85_935_000
    assert result["risk_reduced_risk_percent"] == pytest.approx(5.0, abs=0.1)
    assert result["target_risk_percent"] == pytest.approx(5.0)
    assert result["sample_count"] == 120
    assert result["window_days"] == 1095
    assert result["reference_amount"] == 100_000_000
    # 기준 금액 대비 예측가 비율은 둘째 자리까지 내리고, 완화 금액 비율은 셋째 자리에서 올린다.
    assert result["predicted_rate_percent"] == pytest.approx(85.5)
    assert result["risk_reduced_rate_percent"] == pytest.approx(85.94)
    assert "120건" in result["basis"]
    assert "1095" in result["basis"]
    assert "2026-12-23" in result["basis"]
    assert "낙찰을 보장하지" in result["notice"]
    assert "가격 경쟁" in result["notice"]
    assert "amounts_hidden" not in result

    rounded = compute_floor_miss_risk(
        base_amount=100_000_003,
        predicted_price=85_500_000,
        lwlt_rate=85.0,
        distribution=_BASE_DISTRIBUTION,
        method_code="낙030001",
    )
    expected = int(
        (
            Decimal("100000003") * Decimal("101.1") * Decimal("85") / Decimal("10000")
        ).to_integral_value(rounding=ROUND_CEILING)
    )
    assert expected == 85_935_003
    assert rounded is not None
    assert rounded["risk_reduced_amount"] == expected

    already_low = compute_floor_miss_risk(
        base_amount=100_000_000,
        predicted_price=86_000_000,
        lwlt_rate=85.0,
        distribution=_BASE_DISTRIBUTION,
        method_code="낙030001",
    )
    assert already_low is not None
    assert already_low["risk_reduced_amount"] == 86_000_000
    assert already_low["risk_reduced_risk_percent"] <= 5.0


def test_compute_floor_miss_risk_rounds_predicted_down_and_reduced_up():
    """기준 금액 대비 비율은 예측가를 내리고 위험 완화 금액을 올린다."""
    from src.app.services.floor_miss_risk import compute_floor_miss_risk

    result = compute_floor_miss_risk(
        base_amount=400_000_000,
        predicted_price=360_000_001,
        lwlt_rate=89.995,
        distribution={
            "scope": "institution",
            "institution_name": "테스트 수요기관",
            "category": "Servc",
            "window_days": 1095,
            "sample_count": 120,
            "min_rate": 99.0,
            "p10_rate": 99.8,
            "p50_rate": 100.2,
            "p90_rate": 100.8,
            "max_rate": 101.4,
            "rebuilt_at": "2026-12-23T00:00:00",
        },
        method_code="낙030001",
    )
    assert result is not None
    assert result["reference_amount"] == 400_000_000
    # 360,000,001 / 400,000,000 = 90.00000025% -> 둘째 자리 내림 90.0%
    assert result["predicted_rate_percent"] == pytest.approx(90.0)
    expected_rate = float(
        (
            Decimal(str(result["risk_reduced_amount"])) * Decimal("100") / Decimal("400000000")
        ).quantize(Decimal("0.01"), rounding=ROUND_CEILING)
    )
    assert result["risk_reduced_rate_percent"] == pytest.approx(expected_rate)


def test_compute_floor_miss_risk_rejects_insufficient_or_invalid_distribution():
    """표본이 30건 미만이거나 분위수가 무효면 비율을 만들지 않는다."""
    from src.app.services.floor_miss_risk import compute_floor_miss_risk

    insufficient = dict(_BASE_DISTRIBUTION, sample_count=29)
    assert (
        compute_floor_miss_risk(
            base_amount=100_000_000,
            predicted_price=85_500_000,
            lwlt_rate=85.0,
            distribution=insufficient,
            method_code="낙030001",
        )
        is None
    )
    assert (
        compute_floor_miss_risk(
            base_amount=100_000_000,
            predicted_price=85_500_000,
            lwlt_rate=85.0,
            distribution=None,
            method_code="낙030001",
        )
        is None
    )
    invalid = dict(_BASE_DISTRIBUTION, p90_rate=None)
    assert (
        compute_floor_miss_risk(
            base_amount=100_000_000,
            predicted_price=85_500_000,
            lwlt_rate=85.0,
            distribution=invalid,
            method_code="낙030001",
        )
        is None
    )
    assert (
        compute_floor_miss_risk(
            base_amount=0,
            predicted_price=85_500_000,
            lwlt_rate=85.0,
            distribution=_BASE_DISTRIBUTION,
            method_code="낙030001",
        )
        is None
    )
    assert (
        compute_floor_miss_risk(
            base_amount=100_000_000,
            predicted_price=None,
            lwlt_rate=85.0,
            distribution=_BASE_DISTRIBUTION,
            method_code="낙030001",
        )
        is None
    )


# --------------------------------------------------------------------------- #
# 2. 분포 조회: 기관 우선, 표본 부족 시 낙찰방법 전체
# --------------------------------------------------------------------------- #


def test_lookup_floor_miss_distribution_prefers_institution_then_method(isolated_db):
    """기관 표본이 충분하면 기관 분포, 부족하면 낙찰방법 전체 분포를 쓴다."""
    from src.app.services.sajeong_rate_stats import lookup_floor_miss_distribution

    isolated_db.add_all(
        [
            _stats_row(scope="institution", institution_name="충분기관", sample_count=60),
            _stats_row(scope="institution", institution_name="부족기관", sample_count=10),
            _stats_row(scope="method", institution_name="낙030001", sample_count=45),
        ]
    )
    isolated_db.commit()

    preferred = lookup_floor_miss_distribution(
        session=isolated_db,
        institution_name="충분기관",
        category="Servc",
        method_code="낙030001",
    )
    assert preferred["scope"] == "institution"
    assert preferred["sample_count"] == 60

    fallback = lookup_floor_miss_distribution(
        session=isolated_db,
        institution_name="부족기관",
        category="Servc",
        method_code="낙030001",
    )
    assert fallback["scope"] == "method"
    assert fallback["institution_name"] == "낙030001"
    assert fallback["sample_count"] == 45

    none_found = lookup_floor_miss_distribution(
        session=isolated_db,
        institution_name="자료없는기관",
        category="Servc",
        method_code="낙030022",
    )
    assert none_found["scope"] == "none"
    assert none_found["sample_count"] == 0


def test_build_floor_miss_risk_gates_methods_prearng_and_base_amount(isolated_db):
    """대상 세 낙찰방법·복수예가·기초금액·낙찰하한율이 모두 있을 때만 표시한다."""
    from src.app.services.floor_miss_risk import build_floor_miss_risk

    isolated_db.add(_stats_row(scope="institution", institution_name="대상기관"))
    isolated_db.commit()

    def build(raw_data, *, base_amount=100_000_000, institution_name="대상기관"):
        return build_floor_miss_risk(
            session=isolated_db,
            institution_name=institution_name,
            category="Servc",
            base_amount=base_amount,
            predicted_price=85_500_000,
            raw_data=raw_data,
        )

    for code in ("낙030001", "낙030022", "낙030029"):
        result = build(
            {
                "prearngPrceDcsnMthdNm": "복수예가",
                "sucsfbidMthdCd": code,
                "sucsfbidLwltRate": "85.0",
            }
        )
        assert result is not None, code
        assert result["method_code"] == code
        assert result["scope"] == "institution"

    base_raw = {
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdCd": "낙030001",
        "sucsfbidLwltRate": "85.0",
    }
    assert build(dict(base_raw, prearngPrceDcsnMthdNm="단일예가")) is None
    assert build(dict(base_raw, prearngPrceDcsnMthdNm="비예가")) is None
    assert build({"sucsfbidMthdCd": "낙030001", "sucsfbidLwltRate": "85.0"}) is None
    assert build(dict(base_raw, sucsfbidMthdCd="낙030002")) is None
    assert build(dict(base_raw, sucsfbidMthdCd="낙030005")) is None
    assert build({"prearngPrceDcsnMthdNm": "복수예가", "sucsfbidMthdCd": "낙030001"}) is None
    assert build(base_raw, base_amount=None) is None
    assert build(base_raw, base_amount=0) is None
    assert build(base_raw, institution_name="자료없는기관") is None


def test_build_floor_miss_risk_hides_amounts_for_unit_price_announcement(isolated_db):
    """단가 공고 키워드가 공고명에 있으면 금액 단위가 달라 금액 표시를 숨긴다."""
    from src.app.services.floor_miss_risk import build_floor_miss_risk

    isolated_db.add(_stats_row(scope="institution", institution_name="대상기관"))
    isolated_db.commit()
    raw_data = {
        "prearngPrceDcsnMthdNm": "복수예가",
        "sucsfbidMthdCd": "낙030001",
        "sucsfbidLwltRate": "85.0",
    }

    unit_price = build_floor_miss_risk(
        session=isolated_db,
        institution_name="대상기관",
        category="Servc",
        base_amount=100_000_000,
        predicted_price=85_500_000,
        raw_data=raw_data,
        bid_name="2026학년도 학생복 단가 공고",
    )
    assert unit_price is not None
    assert unit_price["amounts_hidden"] is True
    assert unit_price["predicted_rate_percent"] == pytest.approx(85.5)

    normal = build_floor_miss_risk(
        session=isolated_db,
        institution_name="대상기관",
        category="Servc",
        base_amount=100_000_000,
        predicted_price=85_500_000,
        raw_data=raw_data,
        bid_name="일반 용역 공고",
    )
    assert normal is not None
    assert normal["amounts_hidden"] is False


def test_rebuild_builds_method_distribution_and_excludes_future_openings(isolated_db):
    """재집계는 공고 낙찰방법별 분포를 같은 표의 method scope 로 만들고 미래 개찰은 뺀다."""
    from sqlalchemy import select

    now = utcnow()
    method_raw = {
        "sucsfbidMthdCd": "낙030001",
        "sucsfbidMthdNm": "적격심사",
        "prearngPrceDcsnMthdNm": "복수예가",
    }
    isolated_db.add_all(
        [
            BidAnnouncement(
                bid_ntce_no="METHOD-STAT-001",
                bid_ntce_ord="000",
                bid_ntce_nm="낙찰방법 분포 집계 시험",
                dminstt_nm="집계기관",
                category="Servc",
                bid_ntce_dt=now - timedelta(days=2),
                collected_at=now,
                raw_data=method_raw,
            ),
            BidAnnouncement(
                bid_ntce_no="METHOD-STAT-FUTURE",
                bid_ntce_ord="000",
                bid_ntce_nm="미래 개찰 집계 제외 시험",
                dminstt_nm="집계기관",
                category="Servc",
                bid_ntce_dt=now + timedelta(days=10),
                collected_at=now,
                raw_data=method_raw,
            ),
        ]
    )
    for suffix, rate, opened_at in (
        ("1", Decimal("100.1000"), now - timedelta(days=1)),
        ("2", Decimal("100.5000"), now - timedelta(days=1)),
        ("3", Decimal("100.9000"), now - timedelta(days=1)),
        ("F", Decimal("150.0000"), now + timedelta(days=10)),
    ):
        no = "METHOD-STAT-FUTURE" if suffix == "F" else "METHOD-STAT-001"
        isolated_db.add(
            BidPrearngPrice(
                bid_ntce_no=no,
                bid_ntce_ord="000",
                bid_clsfc_no=suffix,
                rbid_no="000",
                category="Servc",
                dminstt_nm="집계기관",
                bssamt=100_000_000,
                plnprc=int(rate * Decimal("1000000")),
                sajeong_rate=rate,
                rl_openg_dt=opened_at,
            )
        )
    isolated_db.commit()

    outcome = rebuild_institution_sajeong_rate_stats(
        isolated_db, min_institution_samples=30, min_method_samples=2
    )
    assert outcome["method_rows"] == 1

    row = isolated_db.execute(
        select(InstitutionSajeongRateStat).where(
            InstitutionSajeongRateStat.scope == "method",
            InstitutionSajeongRateStat.institution_name == "낙030001",
            InstitutionSajeongRateStat.category == "Servc",
        )
    ).scalar_one()
    assert row.sample_count == 3
    assert row.max_rate == Decimal("100.9000")


# --------------------------------------------------------------------------- #
# 3. 추천 API 응답과 화면 계약
# --------------------------------------------------------------------------- #


@pytest.fixture
def as_user():
    def _set_user(user_id: int) -> None:
        app.dependency_overrides[require_current_user] = lambda: SimpleNamespace(id=user_id)

    yield _set_user
    app.dependency_overrides.pop(require_current_user, None)


@pytest.fixture
def stub_prediction(monkeypatch):
    def _fake_predict(payload, request, db, user=None):
        return PredictPriceResponse(
            status="success",
            optimal_price=360_000_000,
            prediction_rate=90.0,
            model_name="낙찰하한 시험 대역 모델",
            model_id=payload.selected_model or "default-model",
            requested_model=payload.selected_model or "default-model",
            fallback_used=False,
            fallback_reason=None,
            message="테스트용 예측 대역 응답",
        )

    monkeypatch.setattr(evaluations, "predict_price_api", _fake_predict)
    monkeypatch.setattr(
        evaluations,
        "load_serving_accuracy",
        lambda: {"available": False, "rmse_display": None, "promoted_date": None},
    )


@pytest.fixture
def auth_client(isolated_db):
    user = CustomUser(
        username="floor_miss_risk_tester",
        password=make_password("pw-test-1234"),
        email="floor_miss_risk@example.com",
        nickname="하한 미달 위험 검증",
        is_active=True,
        is_staff=False,
        is_superuser=False,
        date_joined=utcnow(),
    )
    isolated_db.add(user)
    isolated_db.commit()
    token = create_session(user.id, user.username)
    return TestClient(app, cookies={SESSION_COOKIE_NAME: token})


def _create_pps_bid(
    db,
    *,
    bid_ntce_no: str = "FLOOR-RISK-PPS-001",
    institution_name: str = "테스트 수요기관",
    prearng_method: str = "복수예가",
) -> BidAnnouncement:
    bid = BidAnnouncement(
        bid_ntce_nm="하한 미달 위험 표시 시험 공고",
        bid_ntce_no=bid_ntce_no,
        bid_ntce_ord="000",
        ntce_instt_nm="테스트 공고기관",
        dminstt_nm=institution_name,
        base_amount=400_000_000,
        presmpt_prce=400_000_000,
        bid_ntce_dt=utcnow(),
        bid_clse_dt=utcnow() + timedelta(days=7),
        openg_dt=utcnow() + timedelta(days=7),
        category="Servc",
        raw_data={
            "prearngPrceDcsnMthdNm": prearng_method,
            "bdgtAmt": 400_000_000,
            "sucsfbidMthdCd": "낙030001",
            "sucsfbidMthdNm": PPS_METHOD,
            "sucsfbidLwltRate": "89.995",
            "srvceDivNm": "일반용역",
            "totPrdprcNum": "12",
            "drwtPrdprcNum": "3",
        },
    )
    db.add(bid)
    db.commit()
    db.refresh(bid)
    return bid


def test_recommend_response_includes_floor_miss_risk_with_basis(
    client, isolated_db, as_user, stub_prediction
):
    """추천 응답의 AI 예측가에 하한 미달 위험·완화 금액·근거가 함께 실린다."""
    as_user(10)
    isolated_db.add(AccountQualificationFact(user_id=10, credit_grade="BBB+"))
    isolated_db.add(
        InstitutionSajeongRateStat(
            scope="institution",
            institution_name="테스트 수요기관",
            category="Servc",
            window_days=1095,
            sample_count=120,
            min_rate=Decimal("98.0000"),
            max_rate=Decimal("101.4000"),
            p10_rate=Decimal("99.0000"),
            p50_rate=Decimal("100.0000"),
            p90_rate=Decimal("100.8000"),
            rebuilt_at=utcnow(),
        )
    )
    isolated_db.commit()
    bid = _create_pps_bid(isolated_db)

    response = client.post(RECOMMEND_URL, json={"bid_id": bid.id, "overrides": {}})
    assert response.status_code == 200, response.text
    body = response.json()
    risk = body["prediction"]["floor_miss_risk"]
    assert risk is not None
    assert risk["scope"] == "institution"
    assert risk["method_code"] == "낙030001"
    assert risk["lwlt_rate"] == pytest.approx(89.995)
    assert risk["sample_count"] == 120
    assert risk["window_days"] == 1095
    assert risk["risk_reduced_amount"] == 363_939_780
    assert risk["reference_amount"] == 400_000_000
    assert risk["predicted_rate_percent"] == pytest.approx(90.0)
    assert risk["risk_reduced_rate_percent"] == pytest.approx(90.99)
    assert risk["amounts_hidden"] is False
    assert risk["risk_percent"] > 0
    assert risk["risk_reduced_risk_percent"] == pytest.approx(5.0, abs=0.1)
    assert "120건" in risk["basis"]
    assert "1095" in risk["basis"]
    assert "낙찰을 보장하지" in risk["notice"]
    assert "가격 경쟁" in risk["notice"]


def test_recommend_response_hides_amounts_for_unit_price_bid(
    client, isolated_db, as_user, stub_prediction
):
    """단가 공고 추천 응답은 비율을 유지하고 금액 숨김 플래그를 참으로 돌려준다."""
    as_user(10)
    isolated_db.add(AccountQualificationFact(user_id=10, credit_grade="BBB+"))
    isolated_db.add(
        InstitutionSajeongRateStat(
            scope="institution",
            institution_name="테스트 수요기관",
            category="Servc",
            window_days=1095,
            sample_count=120,
            min_rate=Decimal("98.0000"),
            max_rate=Decimal("101.4000"),
            p10_rate=Decimal("99.0000"),
            p50_rate=Decimal("100.0000"),
            p90_rate=Decimal("100.8000"),
            rebuilt_at=utcnow(),
        )
    )
    isolated_db.commit()
    bid = _create_pps_bid(isolated_db, bid_ntce_no="FLOOR-RISK-UNIT-001")
    bid.bid_ntce_nm = "2026학년도 교복 단가 구매 공고"
    isolated_db.commit()

    response = client.post(RECOMMEND_URL, json={"bid_id": bid.id, "overrides": {}})
    assert response.status_code == 200, response.text
    risk = response.json()["prediction"]["floor_miss_risk"]
    assert risk is not None
    assert risk["amounts_hidden"] is True
    assert risk["reference_amount"] == 400_000_000
    assert risk["predicted_rate_percent"] == pytest.approx(90.0)
    assert risk["risk_reduced_rate_percent"] == pytest.approx(90.99)


def test_recommend_response_omits_floor_miss_risk_for_single_prearng_or_missing_sample(
    client, isolated_db, as_user, stub_prediction
):
    """단일예가 공고이거나 표본이 부족하면 위험 필드를 내리지 않는다."""
    as_user(10)
    isolated_db.add(AccountQualificationFact(user_id=10, credit_grade="BBB+"))
    isolated_db.add(
        InstitutionSajeongRateStat(
            scope="institution",
            institution_name="표본부족기관",
            category="Servc",
            window_days=1095,
            sample_count=12,
            min_rate=Decimal("98.0000"),
            max_rate=Decimal("101.4000"),
            p10_rate=Decimal("99.0000"),
            p50_rate=Decimal("100.0000"),
            p90_rate=Decimal("100.8000"),
            rebuilt_at=utcnow(),
        )
    )
    isolated_db.commit()

    single_bid = _create_pps_bid(
        isolated_db,
        bid_ntce_no="FLOOR-RISK-SINGLE-001",
        institution_name="표본없는기관",
        prearng_method="단일예가",
    )
    single_body = client.post(RECOMMEND_URL, json={"bid_id": single_bid.id, "overrides": {}}).json()
    assert single_body["prediction"]["optimal_price"] == 360_000_000
    assert single_body["prediction"]["floor_miss_risk"] is None

    thin_bid = _create_pps_bid(
        isolated_db,
        bid_ntce_no="FLOOR-RISK-THIN-001",
        institution_name="표본부족기관",
        prearng_method="복수예가",
    )
    thin_body = client.post(RECOMMEND_URL, json={"bid_id": thin_bid.id, "overrides": {}}).json()
    assert thin_body["prediction"]["optimal_price"] == 360_000_000
    assert thin_body["prediction"]["floor_miss_risk"] is None


def test_detail_template_renders_floor_miss_risk_next_to_ai_prediction():
    """상세 화면은 AI 예측가 옆에 위험 비율·완화 금액·근거를 서버 값으로 그린다."""
    from pathlib import Path

    source = Path("src/app/templates/bids/detail.html").read_text(encoding="utf-8")
    for element_id in (
        "res-floor-miss-risk",
        "res-floor-miss-risk-percent",
        "res-floor-miss-risk-amount",
        "res-floor-miss-risk-residual",
        "res-floor-miss-risk-basis",
        "res-floor-miss-risk-notice",
        "res-restricted-floor-miss-risk",
        "res-restricted-floor-miss-risk-percent",
        "res-restricted-floor-miss-risk-amount",
    ):
        assert f'id="{element_id}"' in source
    assert "function renderFloorMissRisk" in source
    assert "renderFloorMissRisk('res-floor-miss-risk', prediction)" in source
    assert "renderFloorMissRisk('res-restricted-floor-miss-risk', prediction)" in source
    assert "prediction.floor_miss_risk" in source
    assert "낙찰하한 미달 위험" in source
    assert "위험 완화 참고 금액" in source
    for element_id in (
        "res-floor-miss-risk-predicted-rate",
        "res-floor-miss-risk-predicted-amount",
        "res-floor-miss-risk-rate",
        "res-floor-miss-risk-reference-amount",
        "res-floor-miss-risk-premise",
        "res-restricted-floor-miss-risk-predicted-rate",
        "res-restricted-floor-miss-risk-predicted-amount",
        "res-restricted-floor-miss-risk-rate",
        "res-restricted-floor-miss-risk-reference-amount",
        "res-restricted-floor-miss-risk-premise",
    ):
        assert f'id="{element_id}"' in source
    assert "나라장터에 공개된 기초금액과 같을 때의 금액이며" in source
    assert "공개된 기초금액에 이 비율을 곱해야 합니다" in source
    start = source.index("function renderFloorMissRisk(prefix, prediction)")
    end = source.index("function renderScoreRequirement(data)", start)
    block = source[start:end]
    for field in (
        "risk.predicted_rate_percent",
        "risk.risk_reduced_rate_percent",
        "risk.reference_amount",
        "risk.amounts_hidden",
    ):
        assert field in block
    # 비율을 금액에서 다시 계산하지 않고 서버 값을 그대로 쓴다.
    assert "risk.reference_amount) * 100" not in block


def test_recommend_floor_miss_risk_uses_public_basis_without_hiding_amounts(
    client, isolated_db, as_user, stub_prediction
):
    """공개 기초금액을 쓰면 위험 상자의 기준 금액 출처가 공개 기초금액이고 금액을 숨기지 않는다."""
    as_user(10)
    isolated_db.add(AccountQualificationFact(user_id=10, credit_grade="BBB+"))
    isolated_db.add(
        InstitutionSajeongRateStat(
            scope="institution",
            institution_name="공개기초 수요기관",
            category="Servc",
            window_days=1095,
            sample_count=120,
            min_rate=Decimal("98.0000"),
            max_rate=Decimal("101.4000"),
            p10_rate=Decimal("99.0000"),
            p50_rate=Decimal("100.0000"),
            p90_rate=Decimal("100.8000"),
            rebuilt_at=utcnow(),
        )
    )
    isolated_db.commit()
    bid = _create_pps_bid(
        isolated_db,
        bid_ntce_no="FLOOR-RISK-PUBLIC-001",
        institution_name="공개기초 수요기관",
    )
    isolated_db.add(
        BidBasisAmount(
            bid_ntce_no=bid.bid_ntce_no,
            bid_ntce_ord="000",
            category="Servc",
            bssamt=380_000_000,
            collected_at=utcnow(),
        )
    )
    isolated_db.commit()

    response = client.post(RECOMMEND_URL, json={"bid_id": bid.id, "overrides": {}})
    assert response.status_code == 200, response.text
    risk = response.json()["prediction"]["floor_miss_risk"]
    assert risk is not None
    assert risk["reference_amount"] == 380_000_000
    assert risk["reference_amount_source"] == "public_basis"
    assert risk["reference_amount_is_public_basis"] is True
    assert risk["is_unit_price_basis"] is False
    assert risk["amounts_hidden"] is False


def test_recommend_floor_miss_risk_flags_unit_price_basis_and_keeps_amounts(
    client, isolated_db, as_user, monkeypatch
):
    """공개 기초금액이 예산금액의 50% 미만이면 단가 기준을 알리고 금액을 숨기지 않는다."""
    as_user(10)
    isolated_db.add(AccountQualificationFact(user_id=10, credit_grade="BBB+"))
    isolated_db.add(
        InstitutionSajeongRateStat(
            scope="institution",
            institution_name="단가 수요기관",
            category="Servc",
            window_days=1095,
            sample_count=120,
            min_rate=Decimal("98.0000"),
            max_rate=Decimal("101.4000"),
            p10_rate=Decimal("99.0000"),
            p50_rate=Decimal("100.0000"),
            p90_rate=Decimal("100.8000"),
            rebuilt_at=utcnow(),
        )
    )
    isolated_db.commit()
    bid = _create_pps_bid(
        isolated_db,
        bid_ntce_no="FLOOR-RISK-UNIT-001",
        institution_name="단가 수요기관",
    )
    isolated_db.add(
        BidBasisAmount(
            bid_ntce_no=bid.bid_ntce_no,
            bid_ntce_ord="000",
            category="Servc",
            bssamt=788,
            collected_at=utcnow(),
        )
    )
    isolated_db.commit()

    def _fake_predict(payload, request, db, user=None):
        return PredictPriceResponse(
            status="success",
            optimal_price=710,
            prediction_rate=89.995,
            model_name="단가 시험 대역 모델",
            model_id=payload.selected_model or "default-model",
            requested_model=payload.selected_model or "default-model",
            fallback_used=False,
            fallback_reason=None,
            message="테스트용 예측 대역 응답",
        )

    monkeypatch.setattr(evaluations, "predict_price_api", _fake_predict)
    monkeypatch.setattr(
        evaluations,
        "load_serving_accuracy",
        lambda: {"available": False, "rmse_display": None, "promoted_date": None},
    )
    response = client.post(RECOMMEND_URL, json={"bid_id": bid.id, "overrides": {}})
    assert response.status_code == 200, response.text
    risk = response.json()["prediction"]["floor_miss_risk"]
    assert risk is not None
    assert risk["reference_amount"] == 788
    assert risk["reference_amount_source"] == "public_basis"
    assert risk["is_unit_price_basis"] is True
    assert risk["comparison_amount"] == 400_000_000
    assert "1단위 단가 기준이며 총사업비가 아닙니다" in risk["unit_price_notice"]
    assert risk["amounts_hidden"] is False
    assert risk["predicted_rate_percent"] >= 89.995
