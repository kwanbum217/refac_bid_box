"""공고 상세 분포 단독 렌더 계약 시험 (2026-12-04).

정본: .orca/capsules/task_q2d_distribution_only_curve_20261204/capsule.yaml

사용자 결정: 추천 계산이 차단되거나 회원 하한(내 조건 추천가)이 없어도 과거
낙찰 실적 분포(분위 곡선, 25~75% 낙찰 가능 구간, 낙찰하한율, AI 예측가와 오차
띠)는 그린다. 내 추천가 선과 요약 둘째 줄은 추천이 있을 때만 표시한다.

분위표는 SQLite 인메모리 픽스처의 `win_interval_stats` 행으로 직접 만든다.
호스트 DB 에 붙지 않으며 실제 모델 추론도 호출하지 않는다.
"""

from __future__ import annotations

from decimal import Decimal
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
NOTICE_NO = "DISTRIBUTION-ONLY-001"
INSTITUTION_NAME = "분포 단독 시험 수요기관"
CATEGORY = "Servc"
BASE_AMOUNT = 500_000_000
LWLT_RATE = "89.995"
STUB_OPTIMAL_PRICE = 440_000_000
MEMBER_CREDIT_GRADE = "AAA ~ A-"
TEMPLATE_PATH = Path("src/app/templates/bids/detail.html")

# p05 90.0% 에서 0.4%p 씩 올라 p95 97.2% 가 되는 분위표. 회원 하한 89.995% 보다
# 위에 있어 25~75% 구간이 분위표 그대로 나온다.
QUANTILE_RATES = tuple(Decimal("90.0") + Decimal("0.4") * index for index in range(19))
QUANTILE_COLUMNS = tuple(f"p{percentile:02d}" for percentile in range(5, 100, 5))
QUANTILE_PERCENTILES = list(range(5, 100, 5))

SCORE_OVERRIDES = {
    "quant_items": {"performance": 20.0, "labor_plan": 10.0},
    "max_price_score": 60.0,
    "multiplier": 2.0,
    "pass_threshold": 95.0,
}

TECH_METHOD_BELOW_1B = "적격심사제-추정가격이 10억원 미만 5억원 이상인 P.Q 대상 기술용역의 평가기준"
TECH_LWLT_RATE = "87.495"


@pytest.fixture
def as_user():
    """실제 인증·Redis 없이 요청 사용자만 바꾸는 대역."""

    def _set_user(user_id: int) -> None:
        app.dependency_overrides[require_current_user] = lambda: SimpleNamespace(id=user_id)

    yield _set_user
    app.dependency_overrides.pop(require_current_user, None)


@pytest.fixture(autouse=True)
def auto_stub_prediction(monkeypatch):
    """어떤 시험도 실제 모델 가중치를 로드하지 않도록 예측 API 를 대역으로 덮는다."""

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


def _create_bid(
    db,
    *,
    notice_no: str = NOTICE_NO,
    lwlt_rate: str = LWLT_RATE,
    method: str = "시설분야용역 적격심사 추정가격 5억원 이상",
) -> BidAnnouncement:
    bid = BidAnnouncement(
        bid_ntce_nm="분포 단독 시험 공고",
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
            "sucsfbidMthdNm": method,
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


def _create_tech_bid(db, *, notice_no: str) -> BidAnnouncement:
    """비가격 점수 입력이 없어 TECH_NON_PRICE_REQUIRED 로 막히는 기술용역 공고."""
    bid = BidAnnouncement(
        bid_ntce_nm="분포 단독 차단 시험 공고",
        bid_ntce_no=notice_no,
        bid_ntce_ord="000",
        ntce_instt_nm="테스트 공고기관",
        dminstt_nm=INSTITUTION_NAME,
        base_amount=600_000_000,
        presmpt_prce=600_000_000,
        bid_ntce_dt=utcnow(),
        bid_clse_dt=utcnow(),
        openg_dt=utcnow(),
        collected_at=utcnow(),
        category=CATEGORY,
        raw_data={
            "prearngPrceDcsnMthdNm": "복수예가",
            "sucsfbidMthdNm": TECH_METHOD_BELOW_1B,
            "sucsfbidLwltRate": TECH_LWLT_RATE,
            "srvceDivNm": "기술용역",
            "bidNtceDt": "2026-11-01 10:00:00",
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


def _add_win_interval_stats(
    db,
    *,
    lwlt_rate: str = LWLT_RATE,
    institution_name: str = INSTITUTION_NAME,
    rates=QUANTILE_RATES,
) -> None:
    row = {
        "scope": "institution",
        "institution_name": institution_name,
        "category": CATEGORY,
        "lwlt_rate": Decimal(lwlt_rate),
        "window_days": 365,
        "sample_count": 120,
        "rebuilt_at": utcnow(),
    }
    row.update(dict(zip(QUANTILE_COLUMNS, rates, strict=True)))
    db.add(WinIntervalStat(**row))
    db.commit()


def _recommend(client, bid, *, overrides: dict | None = None):
    return client.post(
        RECOMMEND_URL,
        json={"bid_id": bid.id, "overrides": dict(overrides or {})},
    )


@pytest.fixture
def auth_client(isolated_db):
    user = CustomUser(
        username="distribution_only_tester",
        password=make_password("pw-test-1234"),
        email="distribution_only@example.com",
        nickname="분포 단독 검증",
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
# (1) 추천 계산이 차단돼 dispersed_bid 가 없어도 성공 응답은 분포를 싣는다
# --------------------------------------------------------------------------- #
def test_success_keeps_distribution_when_recommendation_calculation_fails(
    client, isolated_db, as_user, monkeypatch
) -> None:
    bid = _create_bid(isolated_db)
    _add_member_facts(isolated_db, 10)
    _add_win_interval_stats(isolated_db)

    def _failing_dispersed(*args, **kwargs):
        raise ValueError("분산 추천가 계산 불가")

    monkeypatch.setattr(evaluations, "user_dispersed_bid", _failing_dispersed)

    as_user(10)
    response = _recommend(client, bid, overrides=SCORE_OVERRIDES)
    payload = response.json()

    assert response.status_code == 200, response.text
    assert payload["status"] == "success", payload
    assert payload.get("dispersed_bid") is None, payload.get("dispersed_bid")
    distribution = payload.get("win_distribution")
    assert distribution is not None, payload
    assert [Decimal(rate) for rate in distribution["quantile_rates"]] == list(QUANTILE_RATES)
    assert distribution["quantile_percentiles"] == QUANTILE_PERCENTILES
    assert distribution["sample_count"] == 120
    assert distribution["scope"] == "institution"
    assert distribution["band_low_rate"] is not None
    assert distribution["band_high_rate"] is not None
    assert distribution["band_low_amount"] is not None
    assert distribution["band_high_amount"] is not None


# --------------------------------------------------------------------------- #
# (2) 차단 응답도 하한율이 확정되면 분포를 싣고, 없으면 싣지 않는다
# --------------------------------------------------------------------------- #
def test_blocked_response_includes_distribution_when_lwlt_is_known(
    client, isolated_db, as_user
) -> None:
    bid = _create_tech_bid(isolated_db, notice_no="DISTRIBUTION-ONLY-BLOCKED-001")
    _add_win_interval_stats(isolated_db, lwlt_rate=TECH_LWLT_RATE)

    as_user(10)
    payload = _recommend(client, bid).json()

    assert payload["status"] == "blocked", payload
    assert payload["blocked"] is True
    assert "TECH_NON_PRICE_REQUIRED" in payload["blocked_reason"]
    distribution = payload.get("win_distribution")
    assert distribution is not None, payload
    assert [Decimal(rate) for rate in distribution["quantile_rates"]] == list(QUANTILE_RATES)
    assert Decimal(distribution["band_low_rate"]) == QUANTILE_RATES[4]
    assert Decimal(distribution["band_high_rate"]) == QUANTILE_RATES[14]
    assert distribution["band_low_amount"] is not None
    assert distribution["band_high_amount"] is not None
    assert payload["lower_bound_rate"] is not None


def test_blocked_response_without_lwlt_leaves_distribution_null(
    client, isolated_db, as_user
) -> None:
    bid = _create_bid(
        isolated_db,
        notice_no="DISTRIBUTION-ONLY-NOLWLT-001",
        method="알수없는특수용역적격심사방식",
    )
    _add_win_interval_stats(isolated_db)

    as_user(10)
    payload = _recommend(client, bid, overrides=SCORE_OVERRIDES).json()

    assert payload["blocked"] is True, payload
    assert payload["lower_bound_rate"] is None, payload
    assert payload.get("win_distribution") is None, payload.get("win_distribution")


# --------------------------------------------------------------------------- #
# (3) 같은 공고에서 분포와 분산 추천가의 분위·구간 투찰률이 일치한다
# --------------------------------------------------------------------------- #
def test_distribution_and_dispersed_share_quantiles_and_band(client, isolated_db, as_user) -> None:
    bid = _create_bid(isolated_db)
    _add_member_facts(isolated_db, 10)
    _add_win_interval_stats(isolated_db)

    as_user(10)
    payload = _recommend(client, bid, overrides=SCORE_OVERRIDES).json()

    distribution = payload.get("win_distribution")
    dispersed = payload.get("dispersed_bid")
    assert distribution is not None, payload
    assert dispersed is not None, payload
    # 회원 하한이 분위표 아래에 있어 두 필드의 구간은 원 분위 p25·p75 로 같다.
    assert distribution["quantile_rates"] == dispersed["quantile_rates"]
    assert distribution["quantile_percentiles"] == dispersed["quantile_percentiles"]
    assert distribution["band_low_rate"] == dispersed["band_low_rate"]
    assert distribution["band_high_rate"] == dispersed["band_high_rate"]
    assert Decimal(distribution["band_low_rate"]) == QUANTILE_RATES[4]
    assert Decimal(distribution["band_high_rate"]) == QUANTILE_RATES[14]


# --------------------------------------------------------------------------- #
# (4) 분위표가 없으면 분포도 null 이고 화면은 기존 가격 막대를 쓴다
# --------------------------------------------------------------------------- #
def test_missing_quantiles_leave_distribution_null(client, isolated_db, as_user) -> None:
    bid = _create_bid(isolated_db)
    _add_member_facts(isolated_db, 10)

    as_user(10)
    payload = _recommend(client, bid, overrides=SCORE_OVERRIDES).json()

    assert payload["status"] == "success", payload
    assert payload.get("win_distribution") is None, payload.get("win_distribution")


# --------------------------------------------------------------------------- #
# (5) 상세 템플릿은 win_distribution 을 우선 읽고 분포 단독 안내를 둔다
# --------------------------------------------------------------------------- #
def test_detail_script_reads_win_distribution_and_separates_member_line() -> None:
    template = TEMPLATE_PATH.read_text(encoding="utf-8")

    assert "data.win_distribution || null" in template
    assert "data.dispersed_bid || null" in template
    assert "myRate: dispersed ? dispersed.rate_percent : null" in template
    assert "myAmount: dispersed ? dispersed.amount : null" in template
    assert "myQuantile: dispersed ? dispersed.quantile : null" in template
    assert 'id="bid-quantile-distribution-only"' in template
    assert "내 조건 추천가는 계산되지 않아 분포만 표시합니다." in template
    # 분포 그래프는 차단 안내 뒤, 결과 카드 밖에 있어 차단 응답에서도 보인다.
    assert template.index('id="bid-quantile-curve"') < template.index('id="prediction-result"')


def test_detail_page_keeps_distribution_markup(auth_client, isolated_db) -> None:
    bid = _create_bid(isolated_db)

    body = auth_client.get(f"/bids/{bid.id}/").text

    assert 'id="bid-quantile-curve"' in body
    assert 'id="bid-quantile-distribution-only"' in body
    assert "내 조건 추천가는 계산되지 않아 분포만 표시합니다." in body
    assert "과거 낙찰 실적 분포" in body
    assert "낙찰 가능 구간" in body
