"""
tests/test_evaluations_quota.py

평가 API(/analyze, /recommend, 스냅샷 쓰기)에 챗봇·예측과 같은 인증 사용자 쿼터가
걸렸는지 검증합니다.

 - 한도를 넘으면 429 와 인증 쿼터 문구를 돌려주며, 비용이 큰 계산·DB 조회 전에 막습니다.
 - 쿼터 버킷은 api:ratelimit:user:<user_id> 로 챗봇·예측과 같습니다.
 - 한도 안에서는 쿼터를 쓰지 않던 종전 응답과 같습니다.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.app.api.v1 import evaluations
from src.app.api.v1.accounts import get_current_user, require_current_user
from src.app.core.security import (
    AUTHENTICATED_API_RATE_LIMIT_EXCEEDED_DETAIL,
    AUTHENTICATED_API_RATE_LIMIT_PREFIX,
    authenticated_api_rate_limiter,
    enforce_anonymous_api_quota,
)
from src.app.main import app
from src.app.schemas.predictions import PredictPriceResponse
from tests.conftest import InMemoryRedis
from tests.test_evaluations_api import SCORE_TABLE, _analysis_payload, _create_bid

ANALYZE_URL = "/api/v1/evaluations/analyze"
RECOMMEND_URL = "/api/v1/evaluations/recommend"
SNAPSHOTS_URL = "/api/v1/evaluations/snapshots"
USER_ID = 7

_QUOTA_ACQUIRE_SCRIPT = """
for i = 1, #KEYS do
  local current = tonumber(redis.call('GET', KEYS[i]) or '0')
  if current >= tonumber(ARGV[i]) then
    return {0, i, current}
  end
end
local result = {1}
for i = 1, #KEYS do
  local updated = redis.call('INCR', KEYS[i])
  if updated == 1 or redis.call('TTL', KEYS[i]) < 0 then
    redis.call('EXPIRE', KEYS[i], tonumber(ARGV[#KEYS + 1]))
  end
  table.insert(result, updated)
end
return result
"""


class _RecordingRedis(InMemoryRedis):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.eval_calls = []

    def eval(self, script, numkeys, *args):
        self.eval_calls.append((script, numkeys, args))
        return super().eval(script, numkeys, *args)


def _assert_quota_bucket_eval(fake: _RecordingRedis, user_key: str) -> None:
    assert len(fake.eval_calls) == 1
    script, numkeys, args = fake.eval_calls[0]
    assert script == _QUOTA_ACQUIRE_SCRIPT
    assert numkeys == 1
    keys = args[:numkeys]
    arguments = args[numkeys:]
    assert keys == (user_key,)
    assert arguments == (
        str(authenticated_api_rate_limiter.max_requests),
        str(authenticated_api_rate_limiter.window_seconds),
    )


@pytest.fixture
def as_user():
    """실제 인증·Redis 없이 요청 사용자만 바꾸는 대역."""

    def _set_user(user_id: int) -> None:
        app.dependency_overrides[require_current_user] = lambda: SimpleNamespace(id=user_id)

    yield _set_user
    app.dependency_overrides.pop(require_current_user, None)


@pytest.fixture
def as_predict_user():
    """예측 API 의 get_current_user 를 인증 사용자로 바꾸는 대역."""

    def _set_user(user_id: int) -> None:
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=user_id)

    yield _set_user
    app.dependency_overrides.pop(get_current_user, None)


@pytest.fixture(autouse=True)
def _stub_prediction(monkeypatch):
    """실제 모델 가중치를 로드하지 않도록 예측 API 를 대역으로 덮습니다.

    /recommend 는 라우트 진입에서 쿼터를 차감하지 않고 내부 predict_price_api 의
    차감 한 번에 맡깁니다. 대역도 실제 엔드포인트처럼 인증 사용자일 때 쿼터를
    한 번 적용해야 버킷 증가 횟수를 그대로 검증할 수 있습니다.
    """

    def _fake_predict(payload, request, db, user=None):
        if user is not None:
            enforce_anonymous_api_quota(request, user)
        return PredictPriceResponse(
            status="success",
            optimal_price=440_000_000,
            prediction_rate=88.0,
            model_name="쿼터 시험 대역 모델",
            model_id=payload.selected_model or "default-model",
            requested_model=payload.selected_model or "default-model",
            fallback_used=False,
            fallback_reason=None,
            message="테스트용 예측 대역 응답",
        )

    monkeypatch.setattr(evaluations, "predict_price_api", _fake_predict)


def _recommend_payload(bid_id: int) -> dict:
    return {
        "bid_id": bid_id,
        "selected_model": "quota-test-model",
        "overrides": {
            "quant_items": {"performance": 20, "labor_plan": 10},
            "management_grade": "AAA ~ A-",
            "max_price_score": 60,
            "multiplier": 2,
            "pass_threshold": 95,
        },
    }


def _snapshot_payload(bid_id: int) -> dict:
    return {
        "bid_id": bid_id,
        "rule_id": "SERVC_QUOTA_TEST",
        "model_id": "quota-test-model",
        "model_version": "1.0",
        "input_json": {"bid_id": bid_id},
        "result_json": {"status": "success"},
    }


@pytest.mark.parametrize(
    ("url", "payload_factory"),
    [
        (ANALYZE_URL, lambda bid_id: _analysis_payload(bid_id, score_table=SCORE_TABLE)),
        (SNAPSHOTS_URL, _snapshot_payload),
    ],
)
def test_over_limit_evaluation_route_returns_429(
    client, as_user, monkeypatch, url, payload_factory
):
    """한도를 넘으면 비용이 큰 작업 전에 429 로 막고 인증 버킷을 쓴다."""
    as_user(USER_ID)
    user_key = f"{AUTHENTICATED_API_RATE_LIMIT_PREFIX}{USER_ID}"
    fake = _RecordingRedis(store={user_key: "999"})
    monkeypatch.setattr(authenticated_api_rate_limiter._conn, "client", lambda: fake)

    # 공고가 없는 bid_id 를 써서 쿼터가 조회보다 먼저 실행되는지도 함께 본다.
    response = client.post(url, json=payload_factory(987_654))

    assert response.status_code == 429, response.text
    assert response.json()["detail"] == AUTHENTICATED_API_RATE_LIMIT_EXCEEDED_DETAIL
    assert fake.store[user_key] == "999"
    _assert_quota_bucket_eval(fake, user_key)


def test_over_limit_recommend_returns_429(client, isolated_db, as_user, monkeypatch):
    """recommend 는 내부 예측의 차감이 한도를 넘으면 429 로 응답한다."""
    as_user(USER_ID)
    bid = _create_bid(isolated_db)
    user_key = f"{AUTHENTICATED_API_RATE_LIMIT_PREFIX}{USER_ID}"
    fake = _RecordingRedis(store={user_key: "999"})
    monkeypatch.setattr(authenticated_api_rate_limiter._conn, "client", lambda: fake)

    response = client.post(RECOMMEND_URL, json=_recommend_payload(bid.id))

    assert response.status_code == 429, response.text
    assert response.json()["detail"] == AUTHENTICATED_API_RATE_LIMIT_EXCEEDED_DETAIL
    assert fake.store[user_key] == "999"
    _assert_quota_bucket_eval(fake, user_key)


def test_recommend_increments_authenticated_bucket_once(client, isolated_db, as_user, monkeypatch):
    """/recommend 1회는 같은 인증 사용자 버킷을 정확히 1 증가시킨다."""
    as_user(USER_ID)
    bid = _create_bid(isolated_db)
    user_key = f"{AUTHENTICATED_API_RATE_LIMIT_PREFIX}{USER_ID}"
    fake = _RecordingRedis()
    monkeypatch.setattr(authenticated_api_rate_limiter._conn, "client", lambda: fake)

    response = client.post(RECOMMEND_URL, json=_recommend_payload(bid.id))

    assert response.status_code == 200, response.text
    assert list(fake.store) == [user_key]
    assert fake.store[user_key] == "1"
    _assert_quota_bucket_eval(fake, user_key)


def test_predict_price_increments_authenticated_bucket_once(client, as_predict_user, monkeypatch):
    """/predict-price 1회도 같은 인증 사용자 버킷을 정확히 1 증가시킨다."""
    as_predict_user(USER_ID)
    user_key = f"{AUTHENTICATED_API_RATE_LIMIT_PREFIX}{USER_ID}"
    fake = _RecordingRedis()
    monkeypatch.setattr(authenticated_api_rate_limiter._conn, "client", lambda: fake)

    # 공고가 없어도 쿼터 차감은 조회보다 먼저 일어나므로 증가 횟수를 볼 수 있다.
    response = client.post(
        "/api/v1/predictions/predict-price",
        json={"bid_id": 987_654, "user_price": "1000000"},
    )

    assert response.status_code == 404, response.text
    assert list(fake.store) == [user_key]
    assert fake.store[user_key] == "1"
    _assert_quota_bucket_eval(fake, user_key)


def _comparable(payload: dict) -> dict:
    """스냅샷 저장처럼 호출마다 달라지는 식별자·시각을 뺀 응답 본문."""
    return {key: value for key, value in payload.items() if key not in ("id", "created_at")}


def test_allowed_requests_keep_previous_response(client, isolated_db, as_user, monkeypatch):
    """한도 안의 요청은 쿼터 도입 전(제한기 비활성) 응답과 같다."""
    as_user(USER_ID)
    bid = _create_bid(isolated_db)
    cases = [
        (ANALYZE_URL, _analysis_payload(bid.id, score_table=SCORE_TABLE)),
        (RECOMMEND_URL, _recommend_payload(bid.id)),
        (SNAPSHOTS_URL, _snapshot_payload(bid.id)),
    ]

    for url, payload in cases:
        monkeypatch.setattr(authenticated_api_rate_limiter._conn, "client", lambda: None)
        baseline = client.post(url, json=payload)

        user_key = f"{AUTHENTICATED_API_RATE_LIMIT_PREFIX}{USER_ID}"
        fake = _RecordingRedis()
        monkeypatch.setattr(authenticated_api_rate_limiter._conn, "client", lambda fake=fake: fake)
        allowed = client.post(url, json=payload)

        assert allowed.status_code == baseline.status_code, url
        assert _comparable(allowed.json()) == _comparable(baseline.json()), url
        assert list(fake.store) == [user_key]
        assert fake.store[user_key] == "1"
        _assert_quota_bucket_eval(fake, user_key)
