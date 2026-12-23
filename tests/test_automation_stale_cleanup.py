"""오래된 running 자동화 실행 정리 기능 시험."""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.app.core.db import Base
from src.app.models.chatbot import PipelineExecution


class FakeRedis:
    def __init__(
        self,
        *,
        values: dict[str, Any] | None = None,
        queued: set[str] | None = None,
        fail: bool = False,
    ) -> None:
        self.values = values or {}
        self.queued = queued or set()
        self.fail = fail

    def get(self, key: str) -> Any:
        if self.fail:
            raise RuntimeError("redis down")
        return self.values.get(key)

    def exists(self, key: str) -> int:
        if self.fail:
            raise RuntimeError("redis down")
        return int(key in self.values)

    def zscore(self, key: str, member: str) -> float | None:
        if self.fail:
            raise RuntimeError("redis down")
        if key == "arq:queue" and member in self.queued:
            return 1.0
        return None


@pytest.fixture
def pipeline_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine, tables=[PipelineExecution.__table__])
    factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    yield factory
    engine.dispose()


def _add_execution(
    factory: Any,
    *,
    execution_id: str = "manual_full-old",
    run_mode: str = "manual_full",
    started_at: datetime | None,
    status: str = "running",
    payload: dict[str, Any] | None = None,
    logs_summary: str = "",
) -> None:
    session = factory()
    session.add(
        PipelineExecution(
            execution_id=execution_id,
            pipeline_name="refac_bid_box_pipeline",
            run_mode=run_mode,
            status=status,
            started_at=started_at,
            raw_status_payload=payload if payload is not None else {"action_key": "manual_full"},
            logs_summary=logs_summary,
            source="chatbot",
        )
    )
    session.commit()
    session.close()


def _fetch(factory: Any, execution_id: str) -> PipelineExecution:
    session = factory()
    try:
        return session.scalars(
            select(PipelineExecution).where(PipelineExecution.execution_id == execution_id)
        ).one()
    finally:
        session.close()


def test_default_setting_is_off() -> None:
    from src.app.core.config import settings
    from src.app.services import automation_stale_cleanup as cleanup

    assert settings.AUTOMATION_STALE_CLEANUP_ENABLED is False
    assert cleanup.STATUS_RUNNING == "running"


def test_disabled_changes_no_rows(pipeline_factory) -> None:
    from src.app.services.automation_stale_cleanup import cleanup_stale_executions

    now = datetime(2026, 12, 23, 12, 0, 0)
    old = now - timedelta(seconds=10800 + 1800 + 1)
    _add_execution(pipeline_factory, started_at=old, payload={"action_key": "manual_full"})
    session = pipeline_factory()
    summary = cleanup_stale_executions(
        session, now=now, enabled=False, grace_seconds=1800, redis_client=FakeRedis()
    )
    session.close()

    row = _fetch(pipeline_factory, "manual_full-old")
    assert summary.enabled is False
    assert summary.updated_count == 0
    assert len(summary.candidates) == 1
    assert row.status == "running"
    assert row.ended_at is None
    assert row.raw_status_payload == {"action_key": "manual_full"}


def test_old_running_becomes_failed_and_preserves_payload(pipeline_factory) -> None:
    from src.app.services.automation_stale_cleanup import cleanup_stale_executions

    now = datetime(2026, 12, 23, 12, 0, 0)
    old = now - timedelta(seconds=10800 + 1800 + 5)
    original_payload = {
        "action_key": "manual_full",
        "arq_job_id": "job-old",
        "nested": {"keep": True},
    }
    _add_execution(
        pipeline_factory,
        started_at=old,
        payload=original_payload,
        logs_summary="기존 요약",
    )
    session = pipeline_factory()
    summary = cleanup_stale_executions(
        session, now=now, enabled=True, grace_seconds=1800, redis_client=FakeRedis()
    )
    session.close()

    row = _fetch(pipeline_factory, "manual_full-old")
    assert summary.updated_count == 1
    assert len(summary.candidates) == 1
    assert row.status == "failed"
    assert row.started_at == old
    assert row.ended_at == now
    assert row.logs_summary.startswith("기존 요약\n")
    assert "stale_execution_cleanup" in row.logs_summary
    for key, value in original_payload.items():
        assert row.raw_status_payload[key] == value
    marker = row.raw_status_payload["stale_execution_cleanup"]
    assert marker["previous_status"] == "running"
    assert marker["reason"] == summary.candidates[0].reason
    assert summary.candidates[0].started_at == old.isoformat()


def test_recent_and_boundary_rows_are_unchanged(pipeline_factory) -> None:
    from src.app.services.automation_stale_cleanup import cleanup_stale_executions

    now = datetime(2026, 12, 23, 12, 0, 0)
    recent = now - timedelta(seconds=10800 + 1800 - 1)
    boundary = now - timedelta(seconds=10800 + 1800)
    _add_execution(pipeline_factory, execution_id="recent", started_at=recent)
    _add_execution(pipeline_factory, execution_id="boundary", started_at=boundary)
    session = pipeline_factory()
    summary = cleanup_stale_executions(
        session, now=now, enabled=True, grace_seconds=1800, redis_client=FakeRedis()
    )
    session.close()

    assert summary.updated_count == 0
    assert summary.skipped_recent == 2
    assert summary.candidates == ()
    assert _fetch(pipeline_factory, "recent").status == "running"
    assert _fetch(pipeline_factory, "boundary").status == "running"


@pytest.mark.parametrize(
    ("redis_client", "run_mode", "payload"),
    [
        (FakeRedis(values={"arq:in-progress:job-1": "1"}), "manual_full", {"arq_job_id": "job-1"}),
        (FakeRedis(queued={"job-1"}), "manual_full", {"arq_job_id": "job-1"}),
        (
            FakeRedis(values={"bidbox:schedule:collection_claim": "owned"}),
            "nightly_schedule",
            {"scheduled": True},
        ),
        (
            FakeRedis(values={"bidbox:schedule:weekly_retrain_claim": "owned"}),
            "retrain_only",
            {},
        ),
        (FakeRedis(fail=True), "manual_full", {"arq_job_id": "job-1"}),
        (None, "manual_full", {"arq_job_id": "job-1"}),
    ],
)
def test_live_or_unverifiable_rows_are_unchanged(
    pipeline_factory, redis_client, run_mode, payload
) -> None:
    from src.app.services.automation_stale_cleanup import cleanup_stale_executions

    now = datetime(2026, 12, 23, 12, 0, 0)
    old = now - timedelta(seconds=10800 + 1800 + 3600)
    _add_execution(
        pipeline_factory,
        execution_id="target",
        run_mode=run_mode,
        started_at=old,
        payload=payload,
    )
    session = pipeline_factory()
    summary = cleanup_stale_executions(
        session, now=now, enabled=True, grace_seconds=1800, redis_client=redis_client
    )
    session.close()

    assert summary.updated_count == 0
    assert _fetch(pipeline_factory, "target").status == "running"


def test_local_heavy_lock_evidence_protects_row(pipeline_factory, monkeypatch) -> None:
    from src.app.services.automation_stale_cleanup import cleanup_stale_executions
    from src.tasks import worker

    monkeypatch.setattr(worker, "get_running_heavy_tasks", lambda: {"collect_bids_task"})
    monkeypatch.setattr(
        worker,
        "get_heavy_task_lock",
        lambda: type("Lock", (), {"locked": lambda self: True})(),
    )
    now = datetime(2026, 12, 23, 12, 0, 0)
    old = now - timedelta(seconds=10800 + 1800 + 3600)
    _add_execution(
        pipeline_factory,
        execution_id="target",
        run_mode="collect_only",
        started_at=old,
        payload={},
    )
    session = pipeline_factory()
    summary = cleanup_stale_executions(
        session, now=now, enabled=True, grace_seconds=1800, redis_client=FakeRedis()
    )
    session.close()

    assert summary.updated_count == 0
    assert summary.skipped_live == 1
    assert _fetch(pipeline_factory, "target").status == "running"


def test_unknown_run_mode_and_missing_started_at_are_unchanged(pipeline_factory) -> None:
    from src.app.services.automation_stale_cleanup import cleanup_stale_executions

    now = datetime(2026, 12, 23, 12, 0, 0)
    old = now - timedelta(days=3)
    _add_execution(
        pipeline_factory,
        execution_id="unknown-mode",
        run_mode="mystery_mode",
        started_at=old,
        payload={},
    )
    _add_execution(
        pipeline_factory,
        execution_id="no-start",
        run_mode="manual_full",
        started_at=None,
        payload={},
    )
    session = pipeline_factory()
    summary = cleanup_stale_executions(
        session, now=now, enabled=True, grace_seconds=1800, redis_client=FakeRedis()
    )
    session.close()

    assert summary.updated_count == 0
    assert summary.skipped_unknown == 2
    assert _fetch(pipeline_factory, "unknown-mode").status == "running"
    assert _fetch(pipeline_factory, "no-start").status == "running"


def test_preview_is_read_only_and_reports_identity_time_reason(pipeline_factory) -> None:
    from src.app.services.automation_stale_cleanup import preview_stale_executions

    now = datetime(2026, 12, 23, 12, 0, 0)
    old = now - timedelta(seconds=10800 + 1800 + 60)
    _add_execution(
        pipeline_factory,
        execution_id="manual_full-preview",
        started_at=old,
        payload={"action_key": "manual_full", "keep": 1},
    )
    session = pipeline_factory()
    candidates = preview_stale_executions(
        session, now=now, grace_seconds=1800, redis_client=FakeRedis()
    )
    session.close()

    assert len(candidates) == 1
    entry = candidates[0].as_dict()
    assert entry["execution_id"] == "manual_full-preview"
    assert entry["started_at"] == old.isoformat()
    assert "stale_execution_cleanup" in str(entry["reason"])
    row = _fetch(pipeline_factory, "manual_full-preview")
    assert row.status == "running"
    assert row.raw_status_payload == {"action_key": "manual_full", "keep": 1}


def test_preview_script_outputs_json_without_writes(pipeline_factory, capsys, monkeypatch) -> None:
    import scripts.automation_stale_preview as script

    now = datetime(2026, 12, 23, 12, 0, 0)
    old = now - timedelta(seconds=10800 + 1800 + 60)
    _add_execution(
        pipeline_factory,
        execution_id="manual_full-script",
        started_at=old,
        payload={"action_key": "manual_full"},
    )
    monkeypatch.setattr(script, "SessionLocal", pipeline_factory)
    monkeypatch.setattr(script, "get_cleanup_redis_client", lambda: FakeRedis())
    code = script.main(["--now", now.isoformat(), "--grace-seconds", "1800"])

    assert code == 0
    output = json.loads(capsys.readouterr().out)
    assert output["dry_run"] is True
    assert output["read_only"] is True
    assert output["count"] == 1
    assert output["candidates"][0]["execution_id"] == "manual_full-script"
    assert _fetch(pipeline_factory, "manual_full-script").status == "running"


def test_worker_startup_cleanup_disabled_logs_target_count(pipeline_factory, caplog) -> None:
    from src.app.services.automation_stale_cleanup import run_worker_startup_cleanup

    now = datetime(2026, 12, 23, 12, 0, 0)
    old = now - timedelta(seconds=10800 + 1800 + 60)
    _add_execution(pipeline_factory, started_at=old, payload={"action_key": "manual_full"})
    with caplog.at_level("INFO"):
        summary = run_worker_startup_cleanup(
            pipeline_factory,
            now=now,
            enabled=False,
            grace_seconds=1800,
            redis_client=FakeRedis(),
        )

    assert summary.updated_count == 0
    assert "비활성: 대상 1건" in caplog.text
    assert _fetch(pipeline_factory, "manual_full-old").status == "running"


@pytest.mark.asyncio
async def test_worker_startup_invokes_cleanup_once(monkeypatch) -> None:
    from src.app.core.config import settings
    from src.tasks import worker

    calls: list[object] = []
    monkeypatch.setattr(settings, "OTEL_ENABLED", False)
    monkeypatch.setattr(settings, "AUTOMATION_SCHEDULE_CATCHUP_ENABLED", False)
    monkeypatch.setattr(worker, "record_worker_heartbeat", lambda: None)

    async def idle_loop() -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.Event().wait()

    monkeypatch.setattr(worker, "_heartbeat_loop", idle_loop)
    monkeypatch.setattr(
        worker, "run_worker_startup_cleanup", lambda *a, **k: calls.append(a), raising=False
    )
    ctx: dict[str, Any] = {}
    await worker._on_startup(ctx)
    await worker._on_shutdown(ctx)

    assert len(calls) == 1


@pytest.mark.asyncio
async def test_worker_startup_survives_cleanup_error(monkeypatch) -> None:
    from src.app.core.config import settings
    from src.tasks import worker

    calls: list[int] = []

    def boom(*args: Any, **kwargs: Any) -> None:
        calls.append(1)
        raise RuntimeError("cleanup failed")

    monkeypatch.setattr(settings, "OTEL_ENABLED", False)
    monkeypatch.setattr(settings, "AUTOMATION_SCHEDULE_CATCHUP_ENABLED", False)
    monkeypatch.setattr(worker, "record_worker_heartbeat", lambda: None)
    monkeypatch.setattr(worker, "run_worker_startup_cleanup", boom, raising=False)

    async def idle_loop() -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.Event().wait()

    monkeypatch.setattr(worker, "_heartbeat_loop", idle_loop)
    ctx: dict[str, Any] = {}
    await worker._on_startup(ctx)
    await worker._on_shutdown(ctx)

    assert calls == [1]
    assert "schedule_catchup_task" not in ctx
