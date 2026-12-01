"""코파일럿 관측(설계서 9.4) 시험.

Redis 카운터 집계·조회, KST 일 경계, EXPIRE, 판정 분포, Redis 오류 시 요청
정상, 관리자 권한 401/403 과 days 범위를 고정합니다. 운영 DB·Redis 에 붙지
않고 인메모리 Redis 대역만 씁니다.

기준 코드에는 `copilot/metrics.py` 와 `/copilot/admin/metrics` 라우트가 없어
관리자 API 시험은 404 로 단언 실패합니다. 새 모듈 심볼은 시험 함수 안에서
import 해 기준 코드에서 수집 오류로 멈추지 않게 합니다.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src.app.core.cache import RedisConnection
from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.bids import BidAnnouncement

NOTICE_NO = "R26BK00000001"
METRICS_URL = "/api/v1/copilot/admin/metrics"
CARDS_URL = f"/api/v1/copilot/notices/{NOTICE_NO}/cards"
CHIPS_URL = "/api/v1/copilot/chips"
TTL = 35 * 24 * 60 * 60


class _Pipeline:
    """hincrby·expire 만 재현하는 최소 파이프라인 대역."""

    def __init__(self, client: _FakeClient) -> None:
        self._client = client
        self._ops: list[tuple[Any, ...]] = []

    def hincrby(self, key: str, field: str, amount: int = 1) -> _Pipeline:
        self._ops.append(("hincrby", key, field, amount))
        return self

    def expire(self, key: str, ttl: int) -> _Pipeline:
        self._ops.append(("expire", key, ttl))
        return self

    def execute(self) -> list[Any]:
        results: list[Any] = []
        for op in self._ops:
            if op[0] == "hincrby":
                _, key, field, amount = op
                bucket = self._client.hashes.setdefault(key, {})
                bucket[field] = int(bucket.get(field, 0)) + int(amount)
                results.append(bucket[field])
            else:
                _, key, ttl = op
                self._client.ttls[key] = int(ttl)
                results.append(True)
        return results


class _FakeClient:
    """해시 카운터와 TTL 만 담는 인메모리 Redis 대역."""

    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, Any]] = {}
        self.ttls: dict[str, int] = {}

    def pipeline(self) -> _Pipeline:
        return _Pipeline(self)

    def hgetall(self, key: str) -> dict[str, Any]:
        return dict(self.hashes.get(key, {}))


class _MetricsConnection(RedisConnection):
    def __init__(self, client: _FakeClient | None = None) -> None:
        super().__init__(label="copilot_metrics_test")
        self._fake = client or _FakeClient()

    def client(self) -> Any:
        return self._fake

    def invalidate(self, exc: Exception) -> None:
        return None


class _BrokenClient:
    def pipeline(self) -> Any:
        raise RuntimeError("redis down")

    def hgetall(self, key: str) -> Any:
        raise RuntimeError("redis down")


class _BrokenConnection(RedisConnection):
    def __init__(self) -> None:
        super().__init__(label="copilot_metrics_broken")

    def client(self) -> Any:
        return _BrokenClient()

    def invalidate(self, exc: Exception) -> None:
        return None


def _metrics() -> Any:
    from src.app.services.copilot import metrics

    return metrics


def _seed_notice(db: Any, no: str = NOTICE_NO) -> None:
    now = utcnow()
    db.add(
        BidAnnouncement(
            bid_ntce_no=no,
            bid_ntce_ord="000",
            bid_ntce_nm="경비 용역",
            dminstt_nm="서울특별시교육청",
            category="Servc",
            presmpt_prce=100_000_000,
            base_amount=100_000_000,
            bid_ntce_dt=now,
            bid_clse_dt=now + timedelta(days=7),
            collected_at=now,
            raw_data={},
        )
    )
    db.commit()


def _make_user(db: Any, username: str, *, staff: bool) -> str:
    user = CustomUser(
        username=username,
        password=make_password("pw-metrics-1234"),
        email=f"{username}@example.com",
        nickname="지표시험",
        is_active=True,
        is_staff=staff,
        is_superuser=False,
        date_joined=utcnow(),
    )
    db.add(user)
    db.commit()
    return create_session(user.id, user.username)


@pytest.fixture
def user_clients(isolated_db: Any) -> dict[str, TestClient]:
    staff_token = _make_user(isolated_db, "metrics-staff", staff=True)
    regular_token = _make_user(isolated_db, "metrics-regular", staff=False)
    return {
        "anonymous": TestClient(app),
        "staff": TestClient(app, cookies={SESSION_COOKIE_NAME: staff_token}),
        "regular": TestClient(app, cookies={SESSION_COOKIE_NAME: regular_token}),
    }


# --------------------------------------------------------------------------- #
# 집계 단위
# --------------------------------------------------------------------------- #


def test_record_request_counts_buckets_errors_and_ttl() -> None:
    metrics = _metrics()
    client = _FakeClient()
    conn = _MetricsConnection(client)
    now = datetime(2026, 12, 1, 3, 0)

    metrics.record_request(conn, endpoint="cards", status_code=200, elapsed_ms=12.0, now=now)
    metrics.record_request(conn, endpoint="cards", status_code=404, elapsed_ms=120.0, now=now)
    metrics.record_request(conn, endpoint="cards", status_code=500, elapsed_ms=2500.0, now=now)

    key = metrics.metrics_key("20261201", "cards")
    raw = client.hashes[key]
    assert raw["count"] == 3
    assert raw["error_count"] == 1
    assert raw["lt_50"] == 1
    assert raw["lt_300"] == 1
    assert raw["gte_1000"] == 1
    assert raw["status_2xx"] == 1
    assert raw["status_4xx"] == 1
    assert raw["status_5xx"] == 1
    assert client.ttls[key] == TTL


def test_record_request_uses_kst_day_boundary() -> None:
    metrics = _metrics()
    client = _FakeClient()

    metrics.record_request(
        _MetricsConnection(client),
        endpoint="summary",
        status_code=200,
        elapsed_ms=5.0,
        now=datetime(2026, 12, 1, 14, 59),
    )
    metrics.record_request(
        _MetricsConnection(client),
        endpoint="summary",
        status_code=200,
        elapsed_ms=5.0,
        now=datetime(2026, 12, 1, 15, 0),
    )

    assert metrics.metrics_key("20261201", "summary") in client.hashes
    assert metrics.metrics_key("20261202", "summary") in client.hashes


def test_record_verdicts_counts_known_codes_only() -> None:
    metrics = _metrics()
    client = _FakeClient()
    now = datetime(2026, 12, 1, 3, 0)

    metrics.record_verdicts(
        _MetricsConnection(client),
        verdict_codes=["GO_SCOPE", "GO_SCOPE", "CHECK", "NO_GO", "UNKNOWN"],
        now=now,
    )

    key = metrics.verdict_key("20261201")
    assert client.hashes[key] == {"GO_SCOPE": 2, "CHECK": 1, "NO_GO": 1}
    assert client.ttls[key] == TTL


def test_read_metrics_reports_error_rate_p95_and_ratios() -> None:
    metrics = _metrics()
    client = _FakeClient()
    conn = _MetricsConnection(client)
    now = datetime(2026, 12, 1, 3, 0)

    for elapsed in (20.0, 20.0, 20.0):
        metrics.record_request(conn, endpoint="cards", status_code=200, elapsed_ms=elapsed, now=now)
    metrics.record_request(conn, endpoint="cards", status_code=500, elapsed_ms=500.0, now=now)
    metrics.record_verdicts(conn, verdict_codes=["GO_SCOPE", "GO_SCOPE", "CHECK", "NO_GO"], now=now)

    report = metrics.read_metrics(conn, days=1, now=now)

    assert report["available"] is True
    assert len(report["daily"]) == 1
    assert report["daily"][0]["date"] == "2026-12-01"
    cards = report["totals"]["endpoints"]["cards"]
    assert cards["count"] == 4
    assert cards["error_count"] == 1
    assert cards["error_rate"] == 0.25
    assert cards["p95_bucket"] == "lt_1000"
    assert report["totals"]["verdicts"] == {"GO_SCOPE": 2, "CHECK": 1, "NO_GO": 1}
    assert report["totals"]["verdict_ratios"]["GO_SCOPE"] == 0.5


def test_read_metrics_rejects_out_of_range_days() -> None:
    metrics = _metrics()
    conn = _MetricsConnection()

    with pytest.raises(ValueError):
        metrics.read_metrics(conn, days=0)
    with pytest.raises(ValueError):
        metrics.read_metrics(conn, days=36)


def test_read_metrics_swallows_redis_errors() -> None:
    metrics = _metrics()

    report = metrics.read_metrics(_BrokenConnection(), days=2)

    assert report["available"] is False
    assert report["totals"]["endpoints"]["cards"]["count"] == 0
    assert report["totals"]["verdicts"] == {"GO_SCOPE": 0, "CHECK": 0, "NO_GO": 0}


# --------------------------------------------------------------------------- #
# 관리자 API
# --------------------------------------------------------------------------- #


def test_admin_metrics_requires_authentication(user_clients: dict[str, TestClient]) -> None:
    response = user_clients["anonymous"].get(METRICS_URL)

    assert response.status_code == 401


def test_admin_metrics_rejects_non_staff(user_clients: dict[str, TestClient]) -> None:
    response = user_clients["regular"].get(METRICS_URL)

    assert response.status_code == 403


@pytest.mark.parametrize("days", [0, 36])
def test_admin_metrics_rejects_days_out_of_range(
    user_clients: dict[str, TestClient], days: int
) -> None:
    response = user_clients["staff"].get(METRICS_URL, params={"days": days})

    assert response.status_code == 422


def test_admin_metrics_returns_daily_totals(
    user_clients: dict[str, TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    metrics = _metrics()
    client = _FakeClient()
    conn = _MetricsConnection(client)
    now = utcnow()
    for elapsed in (10.0, 20.0, 30.0):
        metrics.record_request(conn, endpoint="cards", status_code=200, elapsed_ms=elapsed, now=now)
    metrics.record_request(conn, endpoint="cards", status_code=500, elapsed_ms=500.0, now=now)
    metrics.record_verdicts(conn, verdict_codes=["GO_SCOPE", "CHECK"], now=now)
    monkeypatch.setattr(metrics, "get_metrics_redis", lambda: conn)

    response = user_clients["staff"].get(METRICS_URL, params={"days": 1})

    assert response.status_code == 200
    payload = response.json()
    assert payload["available"] is True
    assert payload["days"] == 1
    assert payload["endpoints"] == ["summary", "cards", "chips", "events"]
    assert payload["daily"][0]["date"] == metrics.kst_now(now).date().isoformat()
    cards = payload["totals"]["endpoints"]["cards"]
    assert cards["count"] == 4
    assert cards["error_rate"] == 0.25
    assert payload["totals"]["verdicts"] == {"GO_SCOPE": 1, "CHECK": 1, "NO_GO": 0}
    assert payload["totals"]["verdict_ratios"]["CHECK"] == 0.5


# --------------------------------------------------------------------------- #
# API 계측
# --------------------------------------------------------------------------- #


def test_cards_and_chips_record_metrics_and_verdicts(
    user_clients: dict[str, TestClient],
    isolated_db: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    metrics = _metrics()
    client = _FakeClient()
    conn = _MetricsConnection(client)
    monkeypatch.setattr(metrics, "get_metrics_redis", lambda: conn)
    _seed_notice(isolated_db)
    day = metrics.day_key()

    cards = user_clients["regular"].get(CARDS_URL)
    chips = user_clients["regular"].post(CHIPS_URL, json={"notices": [{"no": NOTICE_NO}]})

    assert cards.status_code == 200
    assert chips.status_code == 200
    cards_key = metrics.metrics_key(day, "cards")
    chips_key = metrics.metrics_key(day, "chips")
    assert client.hashes[cards_key]["count"] == 1
    assert client.hashes[chips_key]["count"] == 1
    assert client.hashes[cards_key]["status_2xx"] == 1
    verdicts = client.hashes[metrics.verdict_key(day)]
    assert sum(verdicts.values()) == 2
    assert set(verdicts).issubset({"GO_SCOPE", "CHECK", "NO_GO"})


def test_cards_response_survives_metrics_redis_failure(
    user_clients: dict[str, TestClient],
    isolated_db: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    metrics = _metrics()
    monkeypatch.setattr(metrics, "get_metrics_redis", _BrokenConnection)
    _seed_notice(isolated_db)

    response = user_clients["regular"].get(CARDS_URL)

    assert response.status_code == 200
    assert response.json()["verdict_summary"]["code"] in {"GO_SCOPE", "CHECK", "NO_GO"}
