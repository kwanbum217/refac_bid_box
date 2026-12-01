"""AI 입찰 코파일럿 2단계 이용 이벤트 수집·보존 삭제 시험.

설계 정본 `docs/design/ai_bid_copilot_stages_design_20261130.md` 6.1 과
결정 D2-1(보존 13개월)을 고정합니다.

| 대상 | 단언 |
| --- | --- |
| `POST /api/v1/copilot/events` | 5종 기록, 6번째 종류 422, 미인증 401, 응답 204 |
| 한도 | 사용자당 분당 120건까지만 기록하고 121번째는 버림 |
| Redis 장애 | 한도를 확인할 수 없어도 기록을 계속함(500 없음) |
| 보존 삭제 | 13개월 정각 행은 남기고 그 직전 행만 지움 |
| 배치 | batch_size 단위로 끊어 여러 번 삭제함 |
| 크론 | 매월 1일 04:10 등록이 존재함 |

SQLite 인메모리 DB 와 인메모리 Redis 대역만 쓰고 운영 DB·Redis 에 붙지
않습니다. 새 심볼은 시험 함수 안에서 import 해 기준 코드에서 수집 오류가 아닌
단언 실패가 되게 합니다.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src.app.api.v1.accounts import require_current_user
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.copilot import CopilotUsageEvent

EVENTS_URL = "/api/v1/copilot/events"
FIXED_NOW = datetime(2026, 12, 1, 12, 0, 0)
EVENT_KINDS = ("chip_open", "card_view", "tab_open", "question_click", "report_print")


class _FakePipeline:
    """제한기가 쓰는 incr·expire 만 지원하는 인메모리 pipeline 대역."""

    def __init__(self, client: _FakeRedisClient) -> None:
        self._client = client
        self._ops: list[tuple[str, str, int]] = []

    def incr(self, key: str, amount: int = 1) -> _FakePipeline:
        self._ops.append(("incr", key, amount))
        return self

    def expire(self, key: str, seconds: int) -> _FakePipeline:
        self._ops.append(("expire", key, seconds))
        return self

    def execute(self) -> list[int]:
        results: list[int] = []
        for op, key, value in self._ops:
            if op == "incr":
                current = int(self._client.store.get(key, "0")) + value
                self._client.store[key] = str(current)
                results.append(current)
            else:
                self._client.ttls[key] = value
                results.append(1)
        self._ops.clear()
        return results


class _FakeRedisClient:
    """제한기의 운영 계약(pipeline)만 지원하는 인메모리 Redis 대역."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.ttls: dict[str, int] = {}

    def pipeline(self) -> _FakePipeline:
        return _FakePipeline(self)


class _BrokenRedisClient:
    """Redis 장애를 흉내 내는 대역. 어떤 호출도 ConnectionError 로 실패합니다."""

    def pipeline(self) -> Any:
        raise ConnectionError("테스트는 Redis 에 연결하지 않습니다")


@pytest.fixture
def copilot_user(isolated_db):
    user = CustomUser(
        username="copilot-b1",
        password="!",
        email="copilot-b1@example.com",
        nickname="이벤트",
        is_active=True,
        is_staff=False,
        is_superuser=False,
        date_joined=utcnow(),
    )
    isolated_db.add(user)
    isolated_db.commit()
    return user


@pytest.fixture
def authed_client(copilot_user, isolated_db):
    # 요청마다 get_db 의존성이 세션을 닫으므로 사용자 객체가 아니라 id 만
    # 넘깁니다(세션이 닫히면 ORM 객체 속성 접근이 DetachedInstanceError 가 됩니다).
    user_id = copilot_user.id
    app.dependency_overrides[require_current_user] = lambda: SimpleNamespace(
        id=user_id, is_active=True
    )
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(require_current_user, None)


@pytest.fixture
def rate_limit_store(monkeypatch):
    from src.app.services.copilot import events

    fake = _FakeRedisClient()
    monkeypatch.setattr(events._event_rate_conn, "client", lambda: fake)
    return fake


@pytest.fixture
def fixed_now(monkeypatch):
    monkeypatch.setattr("src.app.api.v1.copilot.utcnow", lambda: FIXED_NOW)
    return FIXED_NOW


def _stored_events(session) -> list[CopilotUsageEvent]:
    return list(session.query(CopilotUsageEvent).order_by(CopilotUsageEvent.id).all())


def test_records_all_five_event_kinds(authed_client, rate_limit_store, fixed_now, isolated_db):
    """화면 동작 5종이 모두 204 로 기록됩니다."""
    for kind in EVENT_KINDS:
        response = authed_client.post(
            EVENTS_URL,
            json={
                "event": kind,
                "bid_ntce_no": "R26BK00000001",
                "bid_ntce_ord": "000",
                "card": "qualification",
                "dwell_ms": 1200,
            },
        )
        assert response.status_code == 204
        assert response.content == b""

    rows = _stored_events(isolated_db)
    assert [row.event for row in rows] == list(EVENT_KINDS)
    assert {row.bid_ntce_no for row in rows} == {"R26BK00000001"}
    assert all(row.dwell_ms == 1200 for row in rows)


def test_rejects_unknown_event_kind(authed_client, rate_limit_store, fixed_now, isolated_db):
    """6번째 종류는 422 이고 아무 행도 남기지 않습니다."""
    response = authed_client.post(EVENTS_URL, json={"event": "download_click"})
    assert response.status_code == 422
    assert _stored_events(isolated_db) == []


def test_requires_authentication(isolated_db):
    """미인증 요청은 401 입니다."""
    client = TestClient(app)
    response = client.post(EVENTS_URL, json={"event": "chip_open"})
    assert response.status_code == 401
    assert _stored_events(isolated_db) == []


def test_drops_events_over_per_minute_limit(
    authed_client, rate_limit_store, fixed_now, isolated_db
):
    """121번째 이벤트는 기록되지 않고 120건만 남습니다."""
    for index in range(121):
        response = authed_client.post(
            EVENTS_URL,
            json={"event": "card_view", "bid_ntce_no": f"R26BK{index:08d}"},
        )
        assert response.status_code == 204

    rows = _stored_events(isolated_db)
    assert len(rows) == 120
    assert "R26BK00000120" not in {row.bid_ntce_no for row in rows}
    assert rate_limit_store.ttls, "한도 카운터에 TTL 이 걸려야 합니다"


def test_records_events_when_redis_is_unavailable(
    monkeypatch, authed_client, fixed_now, isolated_db
):
    """Redis 장애 시 한도를 판정할 수 없어도 기록은 계속합니다."""
    from src.app.services.copilot import events

    monkeypatch.setattr(events._event_rate_conn, "client", lambda: _BrokenRedisClient())

    response = authed_client.post(EVENTS_URL, json={"event": "report_print"})
    assert response.status_code == 204
    rows = _stored_events(isolated_db)
    assert [row.event for row in rows] == ["report_print"]


def test_purge_keeps_rows_at_retention_boundary(isolated_db):
    """13개월 정각 행은 남기고 정각 직전 행만 지웁니다."""
    from src.app.services.copilot import events

    cutoff = events.subtract_months(FIXED_NOW, 13)
    assert cutoff == datetime(2025, 11, 1, 12, 0, 0)

    for offset, label in (
        (timedelta(seconds=-1), "just_before"),
        (timedelta(0), "boundary"),
        (timedelta(seconds=1), "just_after"),
    ):
        isolated_db.add(
            CopilotUsageEvent(
                user_id=1,
                event="chip_open",
                bid_ntce_no=label,
                bid_ntce_ord="000",
                created_at=cutoff + offset,
            )
        )
    isolated_db.commit()

    deleted = events.purge_old_events(isolated_db, now=FIXED_NOW)
    assert deleted == 1
    remaining = {row.bid_ntce_no for row in _stored_events(isolated_db)}
    assert remaining == {"boundary", "just_after"}


def test_purge_deletes_in_repeated_batches(isolated_db, monkeypatch):
    """batch_size 단위로 끊어 여러 번 삭제하고 전부 지웁니다."""
    from src.app.services.copilot import events

    cutoff = events.subtract_months(FIXED_NOW, 13)
    for index in range(5):
        isolated_db.add(
            CopilotUsageEvent(
                user_id=1,
                event="tab_open",
                bid_ntce_no=f"OLD{index}",
                bid_ntce_ord="000",
                created_at=cutoff - timedelta(days=index + 1),
            )
        )
    isolated_db.add(
        CopilotUsageEvent(
            user_id=1,
            event="tab_open",
            bid_ntce_no="FRESH",
            bid_ntce_ord="000",
            created_at=cutoff + timedelta(days=1),
        )
    )
    isolated_db.commit()

    delete_calls: list[Any] = []
    original_execute = isolated_db.execute

    def spy(statement: Any, *args: Any, **kwargs: Any) -> Any:
        if getattr(statement, "is_delete", False):
            delete_calls.append(statement)
        return original_execute(statement, *args, **kwargs)

    monkeypatch.setattr(isolated_db, "execute", spy)

    deleted = events.purge_old_events(isolated_db, now=FIXED_NOW, batch_size=2)
    assert deleted == 5
    assert len(delete_calls) == 3
    assert {row.bid_ntce_no for row in _stored_events(isolated_db)} == {"FRESH"}


def test_monthly_purge_cron_is_registered():
    """매월 1일 04:10 코파일럿 이벤트 보존 삭제 크론이 등록되어 있습니다."""
    from src.tasks.worker import WorkerSettings

    matches = [
        job
        for job in WorkerSettings.cron_jobs
        if getattr(job, "name", None) == "cron:copilot_events_purge_task"
    ]
    assert len(matches) == 1
    job = matches[0]
    assert job.day == 1
    assert job.hour == 4
    assert job.minute == 10
    assert job.run_at_startup is False
