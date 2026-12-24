"""worker 강제 종료로 남은 스케줄 실행 표식 복구 검증.

실행 중 프로세스가 SIGKILL 등으로 사라지면 `_record_schedule` 의 끝 처리가
실행되지 않아 `schedule_run_log` 에 아무 행도 남지 않는다. 실행 시작 시 남긴
Redis 표식과 worker 생존 표식을 이용해 다음 기동 또는 하트비트 반복에서
killed 행 한 개와 알림 한 번을 남기는지 대역 Redis 로 확인합니다.
"""

from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import json
import threading
from collections.abc import Iterator
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from src.app.core.config import settings
from src.app.core.db import Base
from src.app.models.schedule_run_log import ScheduleRunLog
from src.tasks import notifier, worker
from src.tasks.scheduled_tasks import _record_schedule

MARKER_KEY_PREFIX = "bidbox:schedule:run:"


class FakeRedis:
    """TTL 과 원자적 delete 를 흉내 내는 최소 Redis 대역."""

    def __init__(self) -> None:
        self._values: dict[str, tuple[str, float | None]] = {}
        self.ttls: dict[str, int] = {}
        self._lock = threading.Lock()
        self.now = 0.0
        self._get_barrier: threading.Barrier | None = None
        self._barrier_prefix: str | None = None

    def advance(self, seconds: float) -> None:
        self.now += seconds

    def attach_get_barrier(self, parties: int, prefix: str) -> None:
        self._get_barrier = threading.Barrier(parties)
        self._barrier_prefix = prefix

    def _purge_locked(self, key: str) -> Any | None:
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
            self.ttls[key] = ttl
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
            expires_at = None if ex is None else self.now + ex
            self._values[key] = (value, expires_at)
            if ex is not None:
                self.ttls[key] = ex
        return True

    def get(self, key: str) -> str | None:
        with self._lock:
            value = self._purge_locked(key)
        barrier = self._get_barrier
        prefix = self._barrier_prefix
        if barrier is not None and prefix is not None and key.startswith(prefix):
            with contextlib.suppress(threading.BrokenBarrierError):
                barrier.wait(timeout=5)
            with self._lock:
                self._get_barrier = None
        return value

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
            keys = []
            for key in list(self._values):
                if self._purge_locked(key) is None:
                    continue
                if fnmatch.fnmatchcase(key, match):
                    keys.append(key)
        return iter(keys)

    def keys_with_prefix(self, prefix: str) -> list[str]:
        with self._lock:
            return [
                k
                for k in self._values
                if self._purge_locked(k) is not None and k.startswith(prefix)
            ]


class FakeCache:
    def __init__(self, redis_client: FakeRedis | None = None) -> None:
        self.values: dict[str, Any] = {}
        self._client = redis_client

    def client(self) -> FakeRedis | None:
        return self._client

    def get(self, key: str) -> Any:
        return self.values.get(key)

    def set(self, key: str, value: Any, ttl: int | None = None) -> None:
        self.values[key] = value

    def delete(self, key: str) -> None:
        self.values.pop(key, None)


@pytest.fixture
def session_factory() -> Iterator[sessionmaker[Session]]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine, tables=[ScheduleRunLog.__table__])
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


@pytest.fixture
def env(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
) -> SimpleNamespace:
    redis = FakeRedis()
    cache = FakeCache(redis)
    monkeypatch.setattr(worker, "_worker_cache", cache)
    monkeypatch.setattr(worker, "SessionLocal", session_factory)
    notifications: list[tuple[str, str, str]] = []

    async def fake_notify(task_name: str, error: str, *, detail: str = "") -> None:
        notifications.append((task_name, error, detail))

    monkeypatch.setattr(notifier, "notify_task_failure", fake_notify)
    from src.tasks import schedule_run_markers as markers

    markers.reset_missing_liveness_state()
    clock = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(markers, "_monotonic", lambda: clock.now)
    return SimpleNamespace(
        redis=redis,
        cache=cache,
        notifications=notifications,
        session_factory=session_factory,
        clock=clock,
    )


def _rows(env: SimpleNamespace) -> list[ScheduleRunLog]:
    with env.session_factory() as session:
        return list(session.scalars(select(ScheduleRunLog).order_by(ScheduleRunLog.id)))


def _seed_run(
    redis: FakeRedis,
    *,
    schedule_name: str,
    started_at: datetime,
    worker_id: str,
    run_id: str = "run-1",
) -> str:
    from src.tasks import schedule_run_markers as markers

    return markers.register_schedule_run(
        redis,
        schedule_name=schedule_name,
        started_at=started_at,
        worker_id=worker_id,
        run_id=run_id,
    )


async def _idle_heartbeat_loop(key: str = worker.WORKER_HEARTBEAT_KEY) -> None:
    await asyncio.Event().wait()


def _advance_detection_clock(env: SimpleNamespace, seconds: float | None = None) -> None:
    if seconds is None:
        seconds = 31.0
    env.clock.now += seconds


@pytest.mark.asyncio
async def test_startup_records_killed_row_and_alert_once(
    env: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started_at = datetime(2026, 12, 24, 2, 0, 0)
    _seed_run(
        env.redis,
        schedule_name="development_data_refresh",
        started_at=started_at,
        worker_id="dead-worker",
    )
    monkeypatch.setattr(settings, "OTEL_ENABLED", False)
    monkeypatch.setattr(settings, "AUTOMATION_SCHEDULE_CATCHUP_ENABLED", False)
    monkeypatch.setattr(worker, "run_worker_startup_cleanup", lambda *a, **k: None)
    monkeypatch.setattr(worker, "_heartbeat_loop", _idle_heartbeat_loop)

    ctx: dict[str, Any] = {}
    await worker._on_startup(ctx)
    try:
        # 기동 직후 첫 관측만으로는 죽은 실행으로 단정하지 않는다.
        assert _rows(env) == []
        assert env.notifications == []
        assert env.redis.keys_with_prefix(MARKER_KEY_PREFIX) != []
        # 첫 하트비트 탐지가 기동 직후 거의 동시에 돌아도 두 번으로 세지 않는다.
        _advance_detection_clock(env, 0.5)
        await worker.detect_and_recover_killed_schedule_runs()
        assert _rows(env) == []
        assert env.redis.keys_with_prefix(MARKER_KEY_PREFIX) != []

        _advance_detection_clock(env)
        await worker.detect_and_recover_killed_schedule_runs()
        rows = _rows(env)
        assert len(rows) == 1
        row = rows[0]
        assert row.schedule_name == "development_data_refresh"
        assert row.success is False
        assert row.status == "killed"
        assert row.started_at == started_at
        assert row.worker_id == "dead-worker"
        assert len(env.notifications) == 1
        assert env.notifications[0][0] == "development_data_refresh"
        assert env.redis.keys_with_prefix(MARKER_KEY_PREFIX) == []
    finally:
        await worker._on_shutdown(ctx)


@pytest.mark.asyncio
async def test_live_other_worker_run_is_not_marked_killed(
    env: SimpleNamespace,
) -> None:
    from src.tasks import schedule_run_markers as markers

    started_at = datetime(2026, 12, 24, 2, 0, 0)
    marker_key = _seed_run(
        env.redis,
        schedule_name="nightly_schedule",
        started_at=started_at,
        worker_id="live-worker",
    )
    markers.refresh_worker_liveness(env.redis, "live-worker")

    await worker.detect_and_recover_killed_schedule_runs()
    _advance_detection_clock(env)
    await worker.detect_and_recover_killed_schedule_runs()

    assert _rows(env) == []
    assert env.notifications == []
    assert marker_key in env.redis.keys_with_prefix(MARKER_KEY_PREFIX)


@pytest.mark.asyncio
async def test_fast_restart_finds_run_after_liveness_ttl_expires(
    env: SimpleNamespace,
) -> None:
    from src.tasks import schedule_run_markers as markers

    started_at = datetime(2026, 12, 24, 2, 0, 0)
    marker_key = _seed_run(
        env.redis,
        schedule_name="nightly_schedule",
        started_at=started_at,
        worker_id="old-worker",
    )
    markers.refresh_worker_liveness(env.redis, "old-worker")

    await worker.detect_and_recover_killed_schedule_runs()
    assert _rows(env) == []
    assert marker_key in env.redis.keys_with_prefix(MARKER_KEY_PREFIX)

    # 새 프로세스가 곧바로 기동해도 이전 프로세스 생존 표식은 TTL 동안 남는다.
    env.redis.advance(markers.worker_liveness_ttl_seconds() + 1)
    _advance_detection_clock(env, markers.worker_liveness_ttl_seconds() + 1)
    await worker.detect_and_recover_killed_schedule_runs()
    assert _rows(env) == []

    _advance_detection_clock(env)
    await worker.detect_and_recover_killed_schedule_runs()
    rows = _rows(env)
    assert len(rows) == 1
    assert rows[0].status == "killed"
    assert rows[0].success is False
    assert rows[0].started_at == started_at
    assert len(env.notifications) == 1


@pytest.mark.asyncio
async def test_concurrent_detectors_record_and_notify_once(
    env: SimpleNamespace,
) -> None:
    started_at = datetime(2026, 12, 24, 2, 0, 0)
    _seed_run(
        env.redis,
        schedule_name="nightly_schedule",
        started_at=started_at,
        worker_id="dead-worker",
    )
    await worker.detect_and_recover_killed_schedule_runs()
    assert _rows(env) == []
    _advance_detection_clock(env)
    # 두 탐지기가 같은 표식을 동시에 읽고 선점을 경쟁하도록 강제한다.
    env.redis.attach_get_barrier(2, MARKER_KEY_PREFIX)

    await asyncio.gather(
        worker.detect_and_recover_killed_schedule_runs(),
        worker.detect_and_recover_killed_schedule_runs(),
    )

    rows = _rows(env)
    assert len(rows) == 1
    assert rows[0].status == "killed"
    assert len(env.notifications) == 1


@pytest.mark.asyncio
async def test_normal_completion_exception_cancel_clear_marker_and_keep_records(
    env: SimpleNamespace,
) -> None:
    observed_markers_during_run: list[int] = []

    async def succeeding(_ctx: dict[str, Any]) -> dict[str, Any]:
        observed_markers_during_run.append(len(env.redis.keys_with_prefix(MARKER_KEY_PREFIX)))
        return {"status": "success"}

    result = await _record_schedule("nightly")(succeeding)({})
    assert result == {"status": "success"}
    assert observed_markers_during_run == [1]
    assert env.redis.keys_with_prefix(MARKER_KEY_PREFIX) == []

    class TaskFailure(RuntimeError):
        pass

    async def failing(_ctx: dict[str, Any]) -> dict[str, Any]:
        raise TaskFailure("boom")

    with pytest.raises(TaskFailure, match=r"^boom$"):
        await _record_schedule("weekly")(failing)({})
    assert env.redis.keys_with_prefix(MARKER_KEY_PREFIX) == []

    async def cancelled(_ctx: dict[str, Any]) -> dict[str, Any]:
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await _record_schedule("cancelled")(cancelled)({})
    assert env.redis.keys_with_prefix(MARKER_KEY_PREFIX) == []

    rows = _rows(env)
    assert [(row.schedule_name, row.success, row.status) for row in rows] == [
        ("nightly", True, "success"),
        ("weekly", False, None),
        ("cancelled", False, None),
    ]
    assert rows[1].error_type == "TaskFailure"
    assert rows[2].error_type == "CancelledError"
    assert env.notifications == []


@pytest.mark.asyncio
async def test_redis_unavailable_keeps_task_and_does_not_mark_runs(
    env: SimpleNamespace,
) -> None:
    env.cache._client = None
    env.cache.values[f"{MARKER_KEY_PREFIX}nightly:stale"] = json.dumps(
        {
            "schedule_name": "nightly",
            "started_at": "2026-12-24T02:00:00",
            "worker_id": "dead-worker",
            "run_id": "stale",
        }
    )

    async def succeeding(_ctx: dict[str, Any]) -> dict[str, Any]:
        return {"status": "success"}

    result = await _record_schedule("nightly")(succeeding)({})
    assert result == {"status": "success"}

    await worker.detect_and_recover_killed_schedule_runs()

    rows = _rows(env)
    assert len(rows) == 1
    assert rows[0].success is True
    assert env.notifications == []


@pytest.mark.asyncio
async def test_heartbeat_iteration_detects_dead_run(
    env: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.tasks import schedule_run_markers as markers

    _seed_run(
        env.redis,
        schedule_name="development_data_refresh",
        started_at=datetime(2026, 12, 24, 2, 0, 0),
        worker_id="dead-worker",
    )
    monkeypatch.setattr(settings, "WORKER_HEARTBEAT_INTERVAL_SECONDS", 0.05)

    def ticking_clock() -> float:
        env.clock.now += 30.0
        return env.clock.now

    monkeypatch.setattr(markers, "_monotonic", ticking_clock)

    recorded = asyncio.Event()
    original_notify = worker._notify_killed_schedule_run

    async def notify_and_signal(marker: Any) -> None:
        await original_notify(marker)
        recorded.set()

    monkeypatch.setattr(worker, "_notify_killed_schedule_run", notify_and_signal)
    task = asyncio.create_task(worker._heartbeat_loop())
    try:
        # 탐지 알림이 오는 사건을 기다리고, 상한은 무한 대기 방지용으로만 둡니다.
        await asyncio.wait_for(recorded.wait(), timeout=30)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    rows = _rows(env)
    assert len(rows) == 1
    assert rows[0].status == "killed"
    assert len(env.notifications) == 1


@pytest.mark.asyncio
async def test_worker_heartbeat_refreshes_liveness_for_both_worker_types(
    env: SimpleNamespace,
) -> None:
    from src.tasks import schedule_run_markers as markers

    liveness_key = markers.worker_liveness_key(worker._worker_id)
    expected_ttl = markers.worker_liveness_ttl_seconds()

    worker.record_worker_heartbeat()
    assert env.redis.ttls.get(liveness_key) == expected_ttl
    env.redis.delete(liveness_key)

    worker.record_worker_heartbeat(worker.BACKUP_WORKER_HEARTBEAT_KEY)
    assert env.redis.ttls.get(liveness_key) == expected_ttl


def test_marker_ttl_and_payload_contract(env: SimpleNamespace) -> None:
    from src.tasks import schedule_run_markers as markers

    assert markers.SCHEDULE_RUN_MARKER_TTL_SECONDS > 3 * 60 * 60
    assert markers.WORKER_LIVENESS_MIN_TTL_SECONDS == 600
    assert markers.worker_liveness_ttl_seconds() >= 600
    assert markers.worker_liveness_ttl_seconds() > settings.WORKER_HEARTBEAT_INTERVAL_SECONDS * 2

    started_at = datetime(2026, 12, 24, 2, 0, 0)
    key = markers.register_schedule_run(
        env.redis,
        schedule_name="nightly",
        started_at=started_at,
        worker_id="worker-1",
        run_id="run-1",
    )
    assert env.redis.ttls[key] == markers.SCHEDULE_RUN_MARKER_TTL_SECONDS
    assert json.loads(env.redis.get(key)) == {
        "schedule_name": "nightly",
        "started_at": "2026-12-24T02:00:00",
        "worker_id": "worker-1",
        "run_id": "run-1",
    }
    markers.clear_schedule_run(env.redis, key)
    assert env.redis.get(key) is None


@pytest.mark.asyncio
async def test_existing_row_within_one_second_suppresses_killed_record_and_alert(
    env: SimpleNamespace,
) -> None:
    from src.tasks import schedule_run_markers as markers

    started_at = datetime(2026, 12, 24, 2, 0, 0, 600000)
    _seed_run(
        env.redis,
        schedule_name="nightly",
        started_at=started_at,
        worker_id="worker-x",
    )
    # MySQL DATETIME 초 단위 반올림을 흉내 내 0.4초 차이의 정상 기록을 남긴다.
    with env.session_factory() as session:
        session.add(
            ScheduleRunLog(
                schedule_name="nightly",
                started_at=datetime(2026, 12, 24, 2, 0, 0, 200000),
                finished_at=datetime(2026, 12, 24, 2, 5, 0),
                duration_ms=1000,
                success=True,
                status="success",
                error_type=None,
                error_message=None,
                worker_id="worker-x",
            )
        )
        session.commit()

    env.clock.now = 1000.0
    await worker.detect_and_recover_killed_schedule_runs()
    _advance_detection_clock(env, markers.missing_liveness_min_gap_seconds() + 1)
    await worker.detect_and_recover_killed_schedule_runs()

    rows = _rows(env)
    assert len(rows) == 1
    assert rows[0].success is True
    assert env.notifications == []
    assert env.redis.keys_with_prefix(MARKER_KEY_PREFIX) == []


@pytest.mark.asyncio
async def test_existing_row_outside_one_second_still_records_killed(
    env: SimpleNamespace,
) -> None:
    from src.tasks import schedule_run_markers as markers

    started_at = datetime(2026, 12, 24, 2, 0, 2, 500000)
    _seed_run(
        env.redis,
        schedule_name="nightly",
        started_at=started_at,
        worker_id="worker-x",
    )
    with env.session_factory() as session:
        session.add(
            ScheduleRunLog(
                schedule_name="nightly",
                started_at=datetime(2026, 12, 24, 2, 0, 0),
                finished_at=datetime(2026, 12, 24, 2, 5, 0),
                duration_ms=1000,
                success=True,
                status="success",
                error_type=None,
                error_message=None,
                worker_id="worker-x",
            )
        )
        session.commit()

    await worker.detect_and_recover_killed_schedule_runs()
    _advance_detection_clock(env, markers.missing_liveness_min_gap_seconds() + 1)
    await worker.detect_and_recover_killed_schedule_runs()

    rows = _rows(env)
    assert len(rows) == 2
    assert rows[1].status == "killed"
    assert rows[1].started_at == started_at
    assert len(env.notifications) == 1


@pytest.mark.asyncio
async def test_existing_row_query_failure_still_records_and_alerts(
    env: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.tasks import schedule_run_markers as markers

    _seed_run(
        env.redis,
        schedule_name="nightly",
        started_at=datetime(2026, 12, 24, 2, 0, 0),
        worker_id="worker-x",
    )

    def failing_lookup(marker: Any) -> bool:
        raise RuntimeError("db down")

    monkeypatch.setattr(worker, "_schedule_run_already_recorded", failing_lookup)

    await worker.detect_and_recover_killed_schedule_runs()
    _advance_detection_clock(env, markers.missing_liveness_min_gap_seconds() + 1)
    await worker.detect_and_recover_killed_schedule_runs()

    rows = _rows(env)
    assert len(rows) == 1
    assert rows[0].status == "killed"
    assert len(env.notifications) == 1


@pytest.mark.asyncio
async def test_own_worker_marker_is_never_claimed_even_without_liveness(
    env: SimpleNamespace,
) -> None:
    from src.tasks import schedule_run_markers as markers

    marker_key = _seed_run(
        env.redis,
        schedule_name="nightly",
        started_at=datetime(2026, 12, 24, 2, 0, 0),
        worker_id=worker._worker_id,
    )

    await worker.detect_and_recover_killed_schedule_runs()
    _advance_detection_clock(env, markers.missing_liveness_min_gap_seconds() + 1)
    await worker.detect_and_recover_killed_schedule_runs()

    assert _rows(env) == []
    assert env.notifications == []
    assert marker_key in env.redis.keys_with_prefix(MARKER_KEY_PREFIX)


@pytest.mark.asyncio
async def test_missing_liveness_needs_two_observations_at_least_heartbeat_interval_apart(
    env: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.tasks import schedule_run_markers as markers

    _seed_run(
        env.redis,
        schedule_name="nightly",
        started_at=datetime(2026, 12, 24, 2, 0, 0),
        worker_id="dead-worker",
    )
    monkeypatch.setattr(settings, "WORKER_HEARTBEAT_INTERVAL_SECONDS", 30)
    min_gap = markers.missing_liveness_min_gap_seconds()
    assert min_gap == 30

    await worker.detect_and_recover_killed_schedule_runs()
    assert _rows(env) == []
    assert env.notifications == []

    _advance_detection_clock(env, min_gap - 1.0)
    await worker.detect_and_recover_killed_schedule_runs()
    assert _rows(env) == []
    assert env.notifications == []
    assert env.redis.keys_with_prefix(MARKER_KEY_PREFIX) != []

    _advance_detection_clock(env, 2.0)
    await worker.detect_and_recover_killed_schedule_runs()
    rows = _rows(env)
    assert len(rows) == 1
    assert rows[0].status == "killed"
    assert len(env.notifications) == 1


@pytest.mark.asyncio
async def test_alive_observation_clears_first_missing_state(
    env: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.tasks import schedule_run_markers as markers

    _seed_run(
        env.redis,
        schedule_name="nightly",
        started_at=datetime(2026, 12, 24, 2, 0, 0),
        worker_id="worker-x",
    )
    monkeypatch.setattr(settings, "WORKER_HEARTBEAT_INTERVAL_SECONDS", 30)

    await worker.detect_and_recover_killed_schedule_runs()
    assert _rows(env) == []

    _advance_detection_clock(env, 10.0)
    markers.refresh_worker_liveness(env.redis, "worker-x")
    await worker.detect_and_recover_killed_schedule_runs()
    assert _rows(env) == []

    env.redis.delete(markers.worker_liveness_key("worker-x"))
    _advance_detection_clock(env, 25.0)
    await worker.detect_and_recover_killed_schedule_runs()
    assert _rows(env) == []
    assert env.redis.keys_with_prefix(MARKER_KEY_PREFIX) != []

    _advance_detection_clock(env, 29.0)
    await worker.detect_and_recover_killed_schedule_runs()
    assert _rows(env) == []

    _advance_detection_clock(env, 2.0)
    await worker.detect_and_recover_killed_schedule_runs()
    rows = _rows(env)
    assert len(rows) == 1
    assert rows[0].status == "killed"
    assert len(env.notifications) == 1


def test_liveness_minimum_ttl_stays_600_seconds_for_short_heartbeat_interval(
    env: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.tasks import schedule_run_markers as markers

    monkeypatch.setattr(settings, "WORKER_HEARTBEAT_INTERVAL_SECONDS", 10)
    assert markers.worker_liveness_ttl_seconds() == 600


@pytest.mark.asyncio
async def test_schedule_run_marker_exists_only_while_task_body_runs(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = FakeRedis()
    cache = FakeCache(redis)
    monkeypatch.setattr(worker, "_worker_cache", cache)
    monkeypatch.setattr(worker, "SessionLocal", session_factory)
    marker_counts_during_run: list[int] = []

    async def task(_ctx: dict[str, Any]) -> dict[str, Any]:
        marker_counts_during_run.append(len(redis.keys_with_prefix(MARKER_KEY_PREFIX)))
        return {"status": "success"}

    result = await _record_schedule("nightly")(task)({})

    assert result == {"status": "success"}
    assert marker_counts_during_run == [1]
    assert redis.keys_with_prefix(MARKER_KEY_PREFIX) == []
    with session_factory() as session:
        rows = list(session.scalars(select(ScheduleRunLog)))
    assert [(row.schedule_name, row.success, row.status) for row in rows] == [
        ("nightly", True, "success")
    ]
