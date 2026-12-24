"""드리프트 감지 재학습 강제 종료 감지 표식과 실행 이력 기록 검증."""

from __future__ import annotations

import fnmatch
import json
import threading
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.app.core.config import settings
from src.app.core.db import Base
from src.app.models.schedule_run_log import ScheduleRunLog
from src.tasks import worker

MARKER_KEY_PREFIX = "bidbox:schedule:run:"


class FakeRedis:
    """TTL 삭제를 흉내 내는 최소 Redis 대역."""

    def __init__(self) -> None:
        self._values: dict[str, tuple[str, float | None]] = {}
        self._lock = threading.Lock()
        self.now = 0.0

    def _purge_locked(self, key: str) -> str | None:
        item = self._values.get(key)
        if item is None:
            return None
        value, expires_at = item
        if expires_at is not None and expires_at <= self.now:
            del self._values[key]
            return None
        return value

    def setex(self, key: str, ttl: int, value: str) -> bool:
        with self._lock:
            self._values[key] = (value, self.now + ttl)
        return True

    def set(
        self,
        key: str,
        value: str,
        ex: int | None = None,
        nx: bool = False,
        xx: bool = False,
    ) -> bool | None:
        with self._lock:
            exists = self._purge_locked(key) is not None
            if nx and exists:
                return None
            if xx and not exists:
                return None
            self._values[key] = (value, None if ex is None else self.now + ex)
        return True

    def get(self, key: str) -> str | None:
        with self._lock:
            return self._purge_locked(key)

    def delete(self, *keys: str) -> int:
        deleted = 0
        with self._lock:
            for key in keys:
                if self._purge_locked(key) is not None:
                    del self._values[key]
                    deleted += 1
        return deleted

    def scan_iter(self, match: str = "*", count: int | None = None) -> Iterator[str]:
        with self._lock:
            keys = [
                key
                for key in list(self._values)
                if self._purge_locked(key) is not None and fnmatch.fnmatchcase(key, match)
            ]
        return iter(keys)

    def keys_with_prefix(self, prefix: str) -> list[str]:
        with self._lock:
            return [
                key
                for key in self._values
                if self._purge_locked(key) is not None and key.startswith(prefix)
            ]


class FakeCache:
    def __init__(self, redis_client: FakeRedis) -> None:
        self.values: dict[str, Any] = {}
        self._client = redis_client

    def client(self) -> FakeRedis:
        return self._client

    def get(self, key: str) -> Any:
        return self.values.get(key)

    def set(self, key: str, value: Any, ttl: int | None = None) -> None:
        self.values[key] = value

    def delete(self, key: str) -> None:
        self.values.pop(key, None)


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine, tables=[ScheduleRunLog.__table__])
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    redis = FakeRedis()
    cache = FakeCache(redis)
    monkeypatch.setattr(worker, "_worker_cache", cache)
    monkeypatch.setattr(worker, "SessionLocal", session_factory)
    monkeypatch.setattr(settings, "ML_DRIFT_AUTO_RETRAIN_ENABLED", True)
    monkeypatch.setattr(settings, "ML_WEEKLY_RETRAIN_CATEGORIES", "Servc")
    from src.tasks import scheduled_tasks

    monkeypatch.setattr(
        scheduled_tasks,
        "_recent_retrain_for_category",
        lambda category: {"recent": False, "latest_created_at": None, "interval_days": 3},
    )
    try:
        yield SimpleNamespace(
            redis=redis,
            cache=cache,
            session_factory=session_factory,
        )
    finally:
        engine.dispose()


def _rows(env: SimpleNamespace) -> list[ScheduleRunLog]:
    with env.session_factory() as session:
        return list(session.scalars(select(ScheduleRunLog).order_by(ScheduleRunLog.id)))


def _run_marker_count(env: SimpleNamespace) -> int:
    return len(env.redis.keys_with_prefix(MARKER_KEY_PREFIX))


@pytest.mark.asyncio
async def test_drift_retrain_marker_present_during_body_and_cleared_after_success_and_exception(
    env: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.tasks import scheduled_tasks

    marker_counts: list[int] = []

    async def fake_fanout(_ctx: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        keys = env.redis.keys_with_prefix(MARKER_KEY_PREFIX)
        marker_counts.append(len(keys))
        assert len(keys) == 1
        payload = json.loads(str(env.redis.get(keys[0])))
        assert payload["schedule_name"] == "drift_retrain"
        return {"status": "success", "categories": {"Servc": {"status": "success"}}}

    monkeypatch.setattr(scheduled_tasks, "run_retrain_category_fanout", fake_fanout)

    result = await scheduled_tasks.drift_retrain_task({}, "Servc")

    assert result["status"] == "success"
    assert marker_counts == [1]
    assert _run_marker_count(env) == 0

    async def failing_fanout(_ctx: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        marker_counts.append(_run_marker_count(env))
        raise RuntimeError("boom")

    monkeypatch.setattr(scheduled_tasks, "run_retrain_category_fanout", failing_fanout)

    with pytest.raises(RuntimeError, match="boom"):
        await scheduled_tasks.drift_retrain_task({}, "Servc")

    assert marker_counts == [1, 1]
    assert _run_marker_count(env) == 0
    rows = _rows(env)
    assert [(row.schedule_name, row.success, row.status, row.error_type) for row in rows] == [
        ("drift_retrain", True, "success", None),
        ("drift_retrain", False, None, "RuntimeError"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "expected_success", "expected_status"),
    [
        (
            {"status": "success", "categories": {"Servc": {"status": "success"}}},
            True,
            "success",
        ),
        ({"status": "skipped", "reason": "already_running"}, True, "skipped"),
        ({"status": "failed", "error": "boom"}, False, "failed"),
        ({"status": "partial_failure", "error": "partial"}, False, "partial_failure"),
    ],
)
async def test_drift_retrain_status_records_drift_retrain_row(
    env: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    outcome: dict[str, Any],
    expected_success: bool,
    expected_status: str,
) -> None:
    from src.tasks import scheduled_tasks

    async def fake_fanout(_ctx: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        return outcome

    monkeypatch.setattr(scheduled_tasks, "run_retrain_category_fanout", fake_fanout)

    result = await scheduled_tasks.drift_retrain_task({}, "Servc")

    assert result is outcome
    rows = _rows(env)
    assert [(row.schedule_name, row.success, row.status) for row in rows] == [
        ("drift_retrain", expected_success, expected_status)
    ]
    assert _run_marker_count(env) == 0
    schedules = env.cache.get(worker.SCHEDULE_STATUS_KEY)
    assert set(schedules) == {"drift_retrain"}
    assert schedules["drift_retrain"]["success"] is expected_success


@pytest.mark.asyncio
async def test_drift_retrain_recent_retrain_skip_records_success(
    env: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.tasks import scheduled_tasks

    monkeypatch.setattr(
        scheduled_tasks,
        "_recent_retrain_for_category",
        lambda category: {"recent": True, "latest_created_at": None, "interval_days": 3},
    )

    async def unexpected_fanout(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("최근 재학습 건너뜀은 fan-out 을 호출하지 않습니다.")

    monkeypatch.setattr(scheduled_tasks, "run_retrain_category_fanout", unexpected_fanout)

    result = await scheduled_tasks.drift_retrain_task({}, "Servc")

    assert result["status"] == "skipped"
    assert result["reason"] == "recent_retrain"
    assert _run_marker_count(env) == 0
    rows = _rows(env)
    assert [(row.schedule_name, row.success, row.status) for row in rows] == [
        ("drift_retrain", True, "skipped")
    ]
