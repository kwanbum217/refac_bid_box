"""공고 상세 과거 낙찰 실적 분위 곡선 계약 시험 (2026-12-04).

정본: .orca/capsules/task_696bfd52c75d/capsule.yaml

화면은 추천 응답의 p05~p95 분위표를 투찰률 축에 그리고, 25~75% 낙찰 가능
구간을 같은 응답의 band 금액과 같은 기준으로 음영 처리한다. 이 시험은 공개
진입점(추천 API, 상세 페이지)으로만 동작을 확인하며 새 심볼을 파일 맨 위에서
import 하지 않는다.

분위표는 SQLite 인메모리 픽스처의 `win_interval_stats` 행으로 직접 만든다.
호스트 DB 에 붙지 않으며 실제 모델 추론도 호출하지 않는다.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from src.app.api.v1 import evaluations
from src.app.api.v1.evaluations import require_current_user
from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.bids import BidAnnouncement
from src.app.models.company_profiles import AccountQualificationFact
from src.app.models.prearng_prices import WinIntervalStat
from src.app.schemas.predictions import PredictPriceResponse

RECOMMEND_URL = "/api/v1/evaluations/recommend"
NOTICE_NO = "QUANTILE-CURVE-001"
INSTITUTION_NAME = "분위 곡선 시험 수요기관"
CATEGORY = "Servc"
BASE_AMOUNT = 500_000_000
STUB_OPTIMAL_PRICE = 440_000_000
MEMBER_CREDIT_GRADE = "AAA ~ A-"
SCRIPT_PATH = Path("src/app/static/js/bid-quantile-curve.js")

# p05 90.0% 에서 0.4%p 씩 올라 p95 97.2% 가 되는 분위표.
QUANTILE_RATES = tuple(Decimal("90.0") + Decimal("0.4") * index for index in range(19))
QUANTILE_COLUMNS = tuple(f"p{percentile:02d}" for percentile in range(5, 100, 5))
QUANTILE_PERCENTILES = list(range(5, 100, 5))

SCORE_OVERRIDES = {
    "quant_items": {"performance": 20.0, "labor_plan": 10.0},
    "max_price_score": 60.0,
    "multiplier": 2.0,
    "pass_threshold": 95.0,
}


@pytest.fixture
def as_user():
    """실제 인증·Redis 없이 요청 사용자만 바꾸는 대역."""

    def _set_user(user_id: int) -> None:
        app.dependency_overrides[require_current_user] = lambda: SimpleNamespace(id=user_id)

    yield _set_user
    app.dependency_overrides.pop(require_current_user, None)


@pytest.fixture(autouse=True)
def auto_stub_prediction(monkeypatch):
    """실제 모델 가중치를 로드하지 않도록 예측 API 를 구간 값이 있는 대역으로 덮는다."""

    def _fake_predict(payload, request, db, user=None):
        return PredictPriceResponse(
            status="success",
            optimal_price=STUB_OPTIMAL_PRICE,
            prediction_rate=88.0,
            rate_low=87.5,
            rate_high=88.5,
            price_low=437_500_000,
            price_high=442_500_000,
            model_name="기본 대역 모델",
            model_id="default-model",
            requested_model=payload.selected_model or "default-model",
            fallback_used=False,
            fallback_reason=None,
            message="테스트용 예측 대역 응답",
        )

    monkeypatch.setattr(evaluations, "predict_price_api", _fake_predict)


def _create_bid(db, *, notice_no: str = NOTICE_NO, lwlt_rate: str = "89.995"):
    bid = BidAnnouncement(
        bid_ntce_nm="분위 곡선 시험 공고",
        bid_ntce_no=notice_no,
        bid_ntce_ord="000",
        ntce_instt_nm="테스트 공고기관",
        dminstt_nm=INSTITUTION_NAME,
        base_amount=BASE_AMOUNT,
        presmpt_prce=BASE_AMOUNT,
        bid_ntce_dt=utcnow(),
        bid_clse_dt=utcnow(),
        openg_dt=utcnow(),
        collected_at=utcnow(),
        category=CATEGORY,
        raw_data={
            "prearngPrceDcsnMthdNm": "복수예가",
            "sucsfbidMthdNm": "시설분야용역 적격심사 추정가격 5억원 이상",
            "sucsfbidLwltRate": lwlt_rate,
            "srvceDivNm": "일반용역",
            "totPrdprcNum": "12",
            "drwtPrdprcNum": "3",
        },
    )
    db.add(bid)
    db.commit()
    db.refresh(bid)
    return bid


def _add_member_facts(db, user_id: int) -> None:
    db.add(
        AccountQualificationFact(
            user_id=user_id,
            version="1.0",
            credit_grade=MEMBER_CREDIT_GRADE,
        )
    )
    db.commit()


def _add_win_interval_stats(db, *, lwlt_rate: str = "89.995", rates=QUANTILE_RATES) -> None:
    row = {
        "scope": "institution",
        "institution_name": INSTITUTION_NAME,
        "category": CATEGORY,
        "lwlt_rate": Decimal(lwlt_rate),
        "window_days": 365,
        "sample_count": 120,
        "rebuilt_at": utcnow(),
    }
    row.update(dict(zip(QUANTILE_COLUMNS, rates, strict=True)))
    db.add(WinIntervalStat(**row))
    db.commit()


def _recommend(client, bid):
    return client.post(
        RECOMMEND_URL,
        json={"bid_id": bid.id, "overrides": dict(SCORE_OVERRIDES)},
    )


def _won(base: int, rate: str) -> int:
    return int(
        (Decimal(base) * Decimal(str(rate)) / Decimal("100")).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
    )


def _dispersed(payload: dict) -> dict:
    assert payload["status"] == "success", payload
    dispersed = payload.get("dispersed_bid")
    assert dispersed is not None, payload
    return dispersed


@pytest.fixture
def auth_client(isolated_db):
    user = CustomUser(
        username="quantile_curve_tester",
        password=make_password("pw-test-1234"),
        email="quantile_curve@example.com",
        nickname="분위 곡선 검증",
        is_active=True,
        is_staff=False,
        is_superuser=False,
        date_joined=utcnow(),
    )
    isolated_db.add(user)
    isolated_db.commit()
    token = create_session(user.id, user.username)
    return TestClient(app, cookies={SESSION_COOKIE_NAME: token})


# --------------------------------------------------------------------------- #
# (a) 추천 응답이 p05~p95 분위표를 싣고 밴드 투찰률이 밴드 금액과 맞는다
# --------------------------------------------------------------------------- #
def test_recommend_response_includes_sorted_quantile_rates(client, isolated_db, as_user) -> None:
    bid = _create_bid(isolated_db)
    _add_member_facts(isolated_db, 10)
    _add_win_interval_stats(isolated_db)

    as_user(10)
    dispersed = _dispersed(_recommend(client, bid).json())

    rates = dispersed.get("quantile_rates")
    assert rates is not None, dispersed
    assert len(rates) == 19
    assert dispersed.get("quantile_percentiles") == QUANTILE_PERCENTILES
    assert [Decimal(rate) for rate in rates] == list(QUANTILE_RATES)
    assert all(Decimal(later) >= Decimal(earlier) for earlier, later in pairwise(rates))
    assert dispersed.get("scope") == "institution"
    assert dispersed.get("scope_name") == INSTITUTION_NAME
    assert dispersed.get("window_days") == 365


def test_recommend_band_rates_and_amounts_share_the_same_basis(
    client, isolated_db, as_user
) -> None:
    bid = _create_bid(isolated_db)
    _add_member_facts(isolated_db, 10)
    _add_win_interval_stats(isolated_db)

    as_user(10)
    dispersed = _dispersed(_recommend(client, bid).json())

    # 회원 하한이 분위표 아래에 있는 경우에는 25~75% 원 분위가 그대로 구간이 된다.
    assert Decimal(dispersed["band_low_rate"]) == QUANTILE_RATES[4]
    assert Decimal(dispersed["band_high_rate"]) == QUANTILE_RATES[14]
    assert dispersed["band_low_amount"] == _won(BASE_AMOUNT, dispersed["band_low_rate"])
    assert dispersed["band_high_amount"] == _won(BASE_AMOUNT, dispersed["band_high_rate"])
    assert dispersed["band_low_amount"] <= dispersed["amount"]
    assert dispersed["amount"] <= dispersed["band_high_amount"]


@pytest.mark.parametrize(
    ("rates", "case"),
    [
        (QUANTILE_RATES, "floor_below_table"),
        (
            tuple(Decimal("88.0") + Decimal("0.4") * index for index in range(19)),
            "floor_inside_table",
        ),
        (
            tuple(Decimal("80.0") + Decimal("0.4") * index for index in range(19)),
            "floor_above_table",
        ),
    ],
)
def test_recommend_band_amounts_follow_band_rates_for_every_floor(
    client, isolated_db, as_user, rates, case
) -> None:
    """하한이 분위표 아래·중간·위인 세 경우 모두 음영 금액이 밴드 금액과 같다."""
    bid = _create_bid(isolated_db)
    _add_member_facts(isolated_db, 10)
    _add_win_interval_stats(isolated_db, rates=rates)

    as_user(10)
    payload = _recommend(client, bid).json()
    dispersed = _dispersed(payload)
    member_bid = payload["member_bid"]
    assert member_bid["bid_amount"] is not None

    low_rate = Decimal(dispersed["band_low_rate"])
    high_rate = Decimal(dispersed["band_high_rate"])
    assert dispersed["band_low_amount"] == _won(BASE_AMOUNT, dispersed["band_low_rate"])
    assert dispersed["band_high_amount"] == _won(BASE_AMOUNT, dispersed["band_high_rate"])
    assert dispersed["band_low_amount"] >= member_bid["bid_amount"]
    assert dispersed["band_low_amount"] <= dispersed["band_high_amount"]
    assert low_rate <= high_rate

    effective_floor_rate = Decimal(str(member_bid["bid_rate_percent"]))
    p05, p25, p75, p95 = rates[0], rates[4], rates[14], rates[18]
    if case == "floor_below_table":
        # 회원 하한이 역사적 분위표 아래에 있으면 25~75% 원 분위가 그대로 구간이다.
        assert low_rate == p25
        assert high_rate == p75
    elif case == "floor_above_table":
        # 전 구간이 하한 아래이면 역사적 폭을 하한 위로 평행이동한다.
        assert Decimal(dispersed["band_low_amount"]) >= Decimal(member_bid["bid_amount"])
        assert high_rate > p95
        assert abs(low_rate - effective_floor_rate) < Decimal("0.01")
    else:
        # 일부만 하한 위이면 하한에 닿는 지점부터 p75 까지가 구간이 된다.
        assert abs(low_rate - effective_floor_rate) < Decimal("0.01")
        assert high_rate == p75
        assert p05 < effective_floor_rate < p95


def test_recommend_forwards_prediction_interval_when_model_provides_it(
    client, isolated_db, as_user
) -> None:
    bid = _create_bid(isolated_db)
    _add_member_facts(isolated_db, 10)
    _add_win_interval_stats(isolated_db)

    as_user(10)
    payload = _recommend(client, bid).json()
    prediction = payload.get("prediction") or {}

    assert prediction.get("predicted_rate_low") == 87.5
    assert prediction.get("predicted_rate_high") == 88.5
    assert prediction.get("predicted_price_low") == 437_500_000
    assert prediction.get("predicted_price_high") == 442_500_000


def test_recommend_without_quantiles_keeps_dispersed_bid_null(client, isolated_db, as_user) -> None:
    bid = _create_bid(isolated_db)
    _add_member_facts(isolated_db, 10)

    as_user(10)
    payload = _recommend(client, bid).json()

    assert payload["status"] == "success", payload
    assert payload.get("dispersed_bid") is None


# --------------------------------------------------------------------------- #
# (b) 상세 화면이 캔버스와 스크립트를 싣고 금지 표현·위치 배지를 두지 않는다
# --------------------------------------------------------------------------- #
def test_detail_page_includes_quantile_curve_canvas_and_script(auth_client, isolated_db) -> None:
    bid = _create_bid(isolated_db)

    body = auth_client.get(f"/bids/{bid.id}/").text

    assert 'id="bid-quantile-canvas"' in body
    assert "js/bid-quantile-curve.js" in body
    assert "vendor/chartjs/4.5.1/chart.umd.min.js" in body
    assert "과거 낙찰 실적 분포" in body
    assert "낙찰 가능 구간" in body
    assert "누적 분위" in body or "bid-quantile-curve" in body
    assert "낙찰 확률" not in body
    assert "하위 25%" not in body
    assert "가운데 50%" not in body
    assert "상위 25%" not in body


def test_quantile_curve_script_uses_response_values_only() -> None:
    assert SCRIPT_PATH.exists(), "분위 곡선 스크립트가 없습니다."
    script = SCRIPT_PATH.read_text(encoding="utf-8")

    for field in (
        "bandLowRate",
        "bandHighRate",
        "myRate",
        "myQuantile",
        "lowerBoundRate",
        "aiRateLow",
        "aiRateHigh",
        "quantile",
    ):
        assert field in script
    # 예측 오차 범위 원천이 없으면 띠와 라벨을 그리지 않는다.
    assert "predLow !== null && predHigh !== null" in script
    assert "누적 분위" in script
    assert "낙찰 가능 구간 25~75%" in script
    assert "AI 예측 오차 범위" in script
    assert "Y_TICKS = [5, 25, 50, 75, 95]" in script
    assert "최근 1년" in script
    assert "낙찰 확률" not in script
    assert "하위 25%" not in script
