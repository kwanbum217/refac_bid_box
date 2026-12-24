"""재학습 메모리 가드 시험.

가용 메모리가 부족하면 데이터셋을 만들지 않고 이력과 알림을 한 번씩 남기고
건너뛰는지, 경계값·설정 0·meminfo 읽기 실패에서 막지 않는지 확인합니다.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pytest
from sqlalchemy import select


@pytest.fixture
def fresh_db(monkeypatch: pytest.MonkeyPatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from src.app.core.db import Base
    from src.app.models.bids import BidResult
    from src.app.models.predictions import RetrainLog
    from src.tasks import retrain_task, scheduled_tasks

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(
        engine,
        tables=[BidResult.__table__, RetrainLog.__table__],
    )
    factory = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(retrain_task, "SessionLocal", factory)
    monkeypatch.setattr(scheduled_tasks, "SessionLocal", factory)
    yield factory
    engine.dispose()


def _retrain_logs(factory: Any) -> list[Any]:
    from src.app.models.predictions import RetrainLog

    session = factory()
    try:
        return list(session.execute(select(RetrainLog)).scalars().all())
    finally:
        session.close()


def _write_meminfo(tmp_path: Path, available_kb: int) -> str:
    path = tmp_path / "meminfo"
    path.write_text(
        f"MemTotal:       16384000 kB\nMemFree:          200000 kB\n"
        f"MemAvailable:   {available_kb} kB\n",
        encoding="utf-8",
    )
    return str(path)


def _patch_pipeline(monkeypatch: pytest.MonkeyPatch, build: MagicMock) -> AsyncMock:
    from src.tasks import retrain_task

    notify = AsyncMock()
    monkeypatch.setattr(retrain_task, "_build_training_dataset_thread", build)
    monkeypatch.setattr(retrain_task, "notify_retrain_skipped_low_memory", notify, raising=False)
    monkeypatch.setattr(
        retrain_task, "notify_retrain_skipped_stale_data", AsyncMock(), raising=False
    )
    monkeypatch.setattr(retrain_task, "notify_empty_training_data", AsyncMock(), raising=False)
    monkeypatch.setattr(retrain_task, "notify_task_failure", AsyncMock(), raising=False)
    return notify


def test_memory_guard_default_setting_is_5000() -> None:
    from src.app.core.config import settings

    assert getattr(settings, "ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB", None) == 5000


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("trigger_source", "skip_freshness_check"),
    [
        ("weekly_schedule", False),
        ("drift_monitor_request", False),
        ("manual_api", True),
    ],
)
async def test_low_memory_skips_before_dataset_build(
    fresh_db: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    trigger_source: str,
    skip_freshness_check: bool,
) -> None:
    from src.app.core.config import settings
    from src.tasks import retrain_task

    if hasattr(settings, "ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB"):
        monkeypatch.setattr(settings, "ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB", 7000)
    monkeypatch.setattr(
        retrain_task,
        "PROC_MEMINFO_PATH",
        _write_meminfo(tmp_path, 512000),
        raising=False,
    )
    build = MagicMock()
    notify = _patch_pipeline(monkeypatch, build)

    outcome = await retrain_task.run_retrain_pipeline_task(
        {},
        trigger_source=trigger_source,
        category_code="Servc",
        skip_freshness_check=skip_freshness_check,
    )

    assert outcome["status"] == "skipped"
    assert outcome["reason"] == "insufficient_memory"
    assert outcome["category"] == "Servc"
    assert outcome["available_memory_mb"] == 500
    assert outcome["required_memory_mb"] == 7000
    build.assert_not_called()
    notify.assert_awaited_once()

    logs = _retrain_logs(fresh_db)
    assert len(logs) == 1
    log = logs[0]
    assert log.status == "skipped_memory"
    assert log.metrics_summary["reason"] == "insufficient_memory"
    assert log.metrics_summary["available_memory_mb"] == 500
    assert log.metrics_summary["required_memory_mb"] == 7000
    assert log.metrics_summary["category"] == "Servc"


@pytest.mark.asyncio
async def test_memory_skip_is_not_counted_as_recent_retrain(
    fresh_db: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.core.config import settings
    from src.app.core.timeutil import utcnow
    from src.tasks import retrain_task, scheduled_tasks

    if hasattr(settings, "ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB"):
        monkeypatch.setattr(settings, "ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB", 7000)
    monkeypatch.setattr(
        retrain_task,
        "PROC_MEMINFO_PATH",
        _write_meminfo(tmp_path, 512000),
        raising=False,
    )
    build = MagicMock()
    _patch_pipeline(monkeypatch, build)

    await retrain_task.run_retrain_pipeline_task(
        {}, trigger_source="weekly_schedule", category_code="Servc"
    )

    assert "skipped_memory" not in retrain_task.TRAINED_RETRAIN_STATUSES
    recent = scheduled_tasks._recent_retrain_for_category("Servc", now_utc=utcnow())
    assert recent["recent"] is False
    assert recent["latest_created_at"] is None


@pytest.mark.asyncio
async def test_exactly_required_memory_proceeds(
    fresh_db: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.core.config import settings
    from src.tasks import retrain_task

    if hasattr(settings, "ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB"):
        monkeypatch.setattr(settings, "ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB", 7000)
    # 7000MB 를 정확히 채웁니다.
    monkeypatch.setattr(
        retrain_task,
        "PROC_MEMINFO_PATH",
        _write_meminfo(tmp_path, 7000 * 1024),
        raising=False,
    )
    build = MagicMock(return_value=pd.DataFrame())
    notify = _patch_pipeline(monkeypatch, build)

    outcome = await retrain_task.run_retrain_pipeline_task(
        {}, trigger_source="weekly_schedule", category_code="Servc"
    )

    assert outcome["status"] == "skipped"
    assert outcome["reason"] == "no_training_data"
    build.assert_called_once()
    notify.assert_not_awaited()


@pytest.mark.asyncio
async def test_sufficient_memory_proceeds(
    fresh_db: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.core.config import settings
    from src.tasks import retrain_task

    if hasattr(settings, "ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB"):
        monkeypatch.setattr(settings, "ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB", 7000)
    monkeypatch.setattr(
        retrain_task,
        "PROC_MEMINFO_PATH",
        _write_meminfo(tmp_path, 8000 * 1024),
        raising=False,
    )
    build = MagicMock(return_value=pd.DataFrame())
    notify = _patch_pipeline(monkeypatch, build)

    outcome = await retrain_task.run_retrain_pipeline_task(
        {}, trigger_source="weekly_schedule", category_code="Servc"
    )

    assert outcome["status"] == "skipped"
    assert outcome["reason"] == "no_training_data"
    build.assert_called_once()
    notify.assert_not_awaited()


@pytest.mark.asyncio
async def test_zero_setting_disables_memory_check(
    fresh_db: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.core.config import settings
    from src.tasks import retrain_task

    if hasattr(settings, "ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB"):
        monkeypatch.setattr(settings, "ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB", 0)
    monkeypatch.setattr(
        retrain_task,
        "PROC_MEMINFO_PATH",
        _write_meminfo(tmp_path, 512000),
        raising=False,
    )
    build = MagicMock(return_value=pd.DataFrame())
    notify = _patch_pipeline(monkeypatch, build)

    outcome = await retrain_task.run_retrain_pipeline_task(
        {}, trigger_source="weekly_schedule", category_code="Servc"
    )

    assert outcome["status"] == "skipped"
    assert outcome["reason"] == "no_training_data"
    build.assert_called_once()
    notify.assert_not_awaited()


@pytest.mark.asyncio
async def test_unreadable_meminfo_proceeds_with_warning(
    fresh_db: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from src.app.core.config import settings
    from src.tasks import retrain_task

    if hasattr(settings, "ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB"):
        monkeypatch.setattr(settings, "ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB", 7000)
    monkeypatch.setattr(
        retrain_task,
        "PROC_MEMINFO_PATH",
        str(tmp_path / "missing_meminfo"),
        raising=False,
    )
    build = MagicMock(return_value=pd.DataFrame())
    notify = _patch_pipeline(monkeypatch, build)

    with caplog.at_level(logging.WARNING, logger="src.tasks.retrain_task"):
        outcome = await retrain_task.run_retrain_pipeline_task(
            {}, trigger_source="weekly_schedule", category_code="Servc"
        )

    assert outcome["status"] == "skipped"
    assert outcome["reason"] == "no_training_data"
    build.assert_called_once()
    notify.assert_not_awaited()
    assert "MemAvailable" in caplog.text
