"""드리프트 재학습 요청 표식 TTL 과 메모리 부족 재시도 계약 시험."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


@pytest.fixture
def fresh_db(monkeypatch: pytest.MonkeyPatch):
    from src.app.core.db import Base
    from src.app.models.predictions import RetrainLog
    from src.tasks import retrain_task

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine, tables=[RetrainLog.__table__])
    factory = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(retrain_task, "SessionLocal", factory)
    yield factory
    engine.dispose()


def _write_meminfo(
    tmp_path: Path,
    *,
    available_mb: int,
    total_mb: int = 16384,
    anon_pages_mb: int = 900,
    cached_mb: int = 400,
    swap_free_mb: int = 2048,
) -> Path:
    path = tmp_path / "meminfo"
    path.write_text(
        "\n".join(
            [
                f"MemTotal:        {total_mb * 1024} kB",
                f"MemAvailable:    {available_mb * 1024} kB",
                f"AnonPages:       {anon_pages_mb * 1024} kB",
                f"Cached:          {cached_mb * 1024} kB",
                f"SwapFree:        {swap_free_mb * 1024} kB",
            ]
        ),
        encoding="utf-8",
    )
    return path


def _write_status(tmp_path: Path, *, rss_mb: int) -> Path:
    path = tmp_path / "status"
    path.write_text(
        f"Name:\tpython\nVmRSS:\t{rss_mb * 1024} kB\n",
        encoding="utf-8",
    )
    return path


class _FakeClockRedis:
    def __init__(self, clock: list[datetime]) -> None:
        self.clock = clock
        self.markers: dict[str, str] = {}
        self.expires: dict[str, datetime] = {}
        self.enqueue_calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def _purge(self, key: str) -> None:
        expires = self.expires.get(key)
        if expires is not None and self.clock[0] >= expires:
            self.markers.pop(key, None)
            self.expires.pop(key, None)

    async def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None):
        self._purge(key)
        if nx and key in self.markers:
            return False
        self.markers[key] = value
        if ex is not None:
            self.expires[key] = self.clock[0] + timedelta(seconds=ex)
        return True

    async def delete(self, key: str) -> None:
        self.markers.pop(key, None)
        self.expires.pop(key, None)

    async def enqueue_job(self, name: str, *args: Any, **kwargs: Any):
        self.enqueue_calls.append((name, args, kwargs))
        return object()


@pytest.mark.asyncio
async def test_marker_expires_after_20_hours_not_still_blocking_next_day(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.core.config import settings
    from src.tasks import scheduled_tasks

    monkeypatch.setattr(settings, "ML_DRIFT_AUTO_RETRAIN_ENABLED", True)
    monkeypatch.setattr(settings, "ML_WEEKLY_RETRAIN_CATEGORIES", "Servc")
    monkeypatch.setattr(
        scheduled_tasks,
        "_recent_retrain_for_category",
        lambda category: {"recent": False, "latest_created_at": None, "interval_days": 3},
    )
    first_day = datetime(2026, 12, 23, 4, 0, 10, 800000)
    clock = [first_day]
    redis = _FakeClockRedis(clock)

    first = await scheduled_tasks._request_drift_retrain({"redis": redis}, "Servc")
    assert first["requested"] is True

    next_day = datetime(2026, 12, 24, 4, 0, 9)
    clock[0] = next_day
    second = await scheduled_tasks._request_drift_retrain({"redis": redis}, "Servc")
    assert second["requested"] is True
    assert second["reason"] == "enqueued"

    clock[0] = next_day + timedelta(hours=3)
    duplicate = await scheduled_tasks._request_drift_retrain({"redis": redis}, "Servc")
    assert duplicate["requested"] is False
    assert duplicate["reason"] == "already_requested"


class _RetryRedis:
    def __init__(self, *, fail: bool = False, return_none: bool = False) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.fail = fail
        self.return_none = return_none

    async def enqueue_job(self, name: str, *args: Any, **kwargs: Any):
        self.calls.append((name, args, kwargs))
        if self.fail:
            raise RuntimeError("enqueue down")
        return None if self.return_none else object()


def _fanout_outcome(
    category_result: dict[str, Any],
    *,
    outer_status: str = "success",
) -> dict[str, Any]:
    return {
        "status": outer_status,
        "trigger_source": "drift_monitor_request",
        "categories": {"Servc": category_result},
    }


def _prepare_drift_task(monkeypatch: pytest.MonkeyPatch, outcome: dict[str, Any]) -> AsyncMock:
    from src.app.core.config import settings
    from src.tasks import scheduled_tasks

    monkeypatch.setattr(settings, "ML_DRIFT_AUTO_RETRAIN_ENABLED", True)
    monkeypatch.setattr(settings, "ML_WEEKLY_RETRAIN_CATEGORIES", "Servc")
    monkeypatch.setattr(
        scheduled_tasks,
        "_recent_retrain_for_category",
        lambda category: {"recent": False, "latest_created_at": None, "interval_days": 3},
    )
    fanout = AsyncMock(return_value=outcome)
    monkeypatch.setattr(scheduled_tasks, "run_retrain_category_fanout", fanout)
    return fanout


@pytest.mark.asyncio
async def test_memory_skip_retries_after_60_minutes_with_round_job_ids_and_stops_at_three(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.tasks import scheduled_tasks

    outcome = _fanout_outcome(
        {"status": "skipped", "reason": "insufficient_memory", "category": "Servc"}
    )
    _prepare_drift_task(monkeypatch, outcome)
    redis = _RetryRedis()

    first = await scheduled_tasks.drift_retrain_task({"redis": redis}, "Servc")
    assert first is outcome
    assert len(redis.calls) == 1
    name, args, kwargs = redis.calls[0]
    assert name == scheduled_tasks.DRIFT_RETRAIN_JOB_NAME
    assert args == ("Servc", 1)
    defer = kwargs["_defer_by"]
    delay_seconds = defer.total_seconds() if hasattr(defer, "total_seconds") else defer
    assert delay_seconds == 60 * 60
    initial_job_id = f"{scheduled_tasks.DRIFT_RETRAIN_JOB_ID_PREFIX}:Servc"
    assert kwargs["_job_id"] != initial_job_id

    for expected_retry in (2, 3):
        await scheduled_tasks.drift_retrain_task(
            {"redis": redis}, "Servc", retry_count=expected_retry - 1
        )
        _, retry_args, retry_kwargs = redis.calls[-1]
        assert retry_args == ("Servc", expected_retry)
        assert retry_kwargs["_job_id"] != initial_job_id

    job_ids = [kwargs["_job_id"], *[call[2]["_job_id"] for call in redis.calls[1:]]]
    assert len(job_ids) == 3
    assert len(set(job_ids)) == 3

    await scheduled_tasks.drift_retrain_task({"redis": redis}, "Servc", retry_count=3)
    assert len(redis.calls) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome",
    [
        _fanout_outcome({"status": "skipped", "reason": "stale_bid_results", "category": "Servc"}),
        _fanout_outcome({"status": "skipped", "reason": "recent_retrain", "category": "Servc"}),
        _fanout_outcome({"status": "success", "category": "Servc"}),
        _fanout_outcome({"status": "failed", "category": "Servc", "error": "boom"}),
        {"status": "skipped", "reason": "already_running"},
    ],
)
async def test_non_memory_outcomes_are_not_retried(
    monkeypatch: pytest.MonkeyPatch,
    outcome: dict[str, Any],
) -> None:
    from src.tasks import scheduled_tasks

    _prepare_drift_task(monkeypatch, outcome)
    redis = _RetryRedis()

    result = await scheduled_tasks.drift_retrain_task({"redis": redis}, "Servc")

    assert result is outcome
    assert redis.calls == []


@pytest.mark.asyncio
async def test_retry_enqueue_failure_logs_warning_and_returns_original_result(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from src.tasks import scheduled_tasks

    outcome = _fanout_outcome(
        {"status": "skipped", "reason": "insufficient_memory", "category": "Servc"}
    )
    _prepare_drift_task(monkeypatch, outcome)
    redis = _RetryRedis(fail=True)

    with caplog.at_level("WARNING"):
        result = await scheduled_tasks.drift_retrain_task({"redis": redis}, "Servc")

    assert result is outcome
    assert len(redis.calls) == 1
    assert "큐 적재 실패" in caplog.text

    rejected = _RetryRedis(return_none=True)
    with caplog.at_level("WARNING"):
        result_none = await scheduled_tasks.drift_retrain_task({"redis": rejected}, "Servc")
    assert result_none is outcome
    assert len(rejected.calls) == 1
    assert "거절" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("trigger_source", ["weekly_schedule", "manual_api", "manual"])
async def test_memory_skip_record_has_diagnostics_and_weekly_manual_alert_is_unchanged(
    fresh_db: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    trigger_source: str,
) -> None:
    from src.app.core.config import settings
    from src.app.models.predictions import RetrainLog
    from src.tasks import notifier, retrain_task

    monkeypatch.setattr(settings, "ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB", 7000)
    monkeypatch.setattr(
        retrain_task,
        "PROC_MEMINFO_PATH",
        str(
            _write_meminfo(
                tmp_path,
                available_mb=512,
                total_mb=16384,
                anon_pages_mb=900,
                cached_mb=400,
                swap_free_mb=2048,
            )
        ),
        raising=False,
    )
    monkeypatch.setattr(
        retrain_task,
        "PROC_SELF_STATUS_PATH",
        str(_write_status(tmp_path, rss_mb=200)),
        raising=False,
    )
    build = MagicMock(return_value=pd.DataFrame())
    monkeypatch.setattr(retrain_task, "_build_training_dataset_thread", build)
    monkeypatch.setattr(
        retrain_task, "notify_retrain_skipped_stale_data", AsyncMock(), raising=False
    )
    monkeypatch.setattr(retrain_task, "notify_empty_training_data", AsyncMock(), raising=False)
    sent: list[tuple[str, list[str], dict[str, Any]]] = []

    async def fake_notify(title: str, lines: list[str], *, level: str = "info") -> None:
        sent.append((title, lines, {"level": level}))

    monkeypatch.setattr(notifier, "notify", fake_notify)

    outcome = await retrain_task.run_retrain_pipeline_task(
        {},
        trigger_source=trigger_source,
        category_code="Servc",
        skip_freshness_check=True,
    )

    assert outcome["status"] == "skipped"
    assert outcome.get("worker_rss_mb") == 200
    build.assert_not_called()
    session = fresh_db()
    try:
        logs = list(session.execute(select(RetrainLog)).scalars().all())
    finally:
        session.close()
    assert len(logs) == 1
    summary = logs[0].metrics_summary
    assert logs[0].status == "skipped_memory"
    assert summary["worker_rss_mb"] == 200
    assert summary["mem_total_mb"] == 16384
    assert summary["anon_pages_mb"] == 900
    assert summary["cached_mb"] == 400
    assert summary["swap_free_mb"] == 2048

    assert len(sent) == 1
    lines = sent[0][1]
    assert lines == [
        "대상 Servc / 트리거 " + trigger_source,
        "사유 insufficient_memory",
        "가용 메모리 512MB / 필요 메모리 7000MB",
        "메모리를 확보한 뒤 재실행하거나 ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB 를 조정하십시오.",
    ]


@pytest.mark.asyncio
async def test_drift_memory_skip_alert_adds_next_attempt_and_last_attempt_lines(
    fresh_db: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.core.config import settings
    from src.tasks import notifier, retrain_task

    monkeypatch.setattr(settings, "ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB", 7000)
    monkeypatch.setattr(
        retrain_task,
        "PROC_MEMINFO_PATH",
        str(_write_meminfo(tmp_path, available_mb=512)),
        raising=False,
    )
    monkeypatch.setattr(
        retrain_task,
        "PROC_SELF_STATUS_PATH",
        str(_write_status(tmp_path, rss_mb=180)),
        raising=False,
    )
    monkeypatch.setattr(retrain_task, "_build_training_dataset_thread", MagicMock(), raising=False)
    monkeypatch.setattr(
        retrain_task, "notify_retrain_skipped_stale_data", AsyncMock(), raising=False
    )
    monkeypatch.setattr(retrain_task, "notify_empty_training_data", AsyncMock(), raising=False)
    sent: list[list[str]] = []

    async def fake_notify(title: str, lines: list[str], *, level: str = "info") -> None:
        sent.append(lines)

    monkeypatch.setattr(notifier, "notify", fake_notify)

    await retrain_task.run_retrain_pipeline_task(
        {},
        trigger_source="drift_monitor_request",
        category_code="Servc",
        skip_freshness_check=True,
        retry_attempt=0,
    )
    await retrain_task.run_retrain_pipeline_task(
        {},
        trigger_source="drift_monitor_request",
        category_code="Servc",
        skip_freshness_check=True,
        retry_attempt=3,
    )

    assert len(sent) == 2
    assert any("다음 시도 예정" in line for line in sent[0])
    assert any("재시도 1/3" in line for line in sent[0])
    assert any("마지막 시도였습니다" in line for line in sent[1])
    assert any("worker 상주 메모리 180MB" in line for line in sent[0])
    assert any("worker 상주 메모리 180MB" in line for line in sent[1])


@pytest.mark.asyncio
async def test_unreadable_worker_rss_is_none_and_does_not_block_retraining(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.core.config import settings
    from src.tasks import retrain_task

    monkeypatch.setattr(settings, "ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB", 5000)
    monkeypatch.setattr(
        retrain_task,
        "PROC_MEMINFO_PATH",
        str(_write_meminfo(tmp_path, available_mb=9000)),
        raising=False,
    )
    monkeypatch.setattr(
        retrain_task,
        "PROC_SELF_STATUS_PATH",
        str(tmp_path / "missing-status"),
        raising=False,
    )

    result = retrain_task._assess_retrain_memory()

    assert "worker_rss_mb" in result
    assert result["worker_rss_mb"] is None
    assert result["mem_total_mb"] == 16384
    assert result["anon_pages_mb"] == 900
    assert result["cached_mb"] == 400
    assert result["swap_free_mb"] == 2048
    assert result["should_skip"] is False
    assert result["reason"] == "enough_memory"
