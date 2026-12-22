"""재학습 신선도 가드와 드리프트 기반 재학습 요청 시험."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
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


def _seed_retrain_log(
    factory: Any,
    *,
    category: str = "Servc",
    created_at: datetime,
    trigger_source: str = "weekly_schedule",
    status: str = "PROMOTE_CHALLENGER",
) -> None:
    from src.app.models.predictions import RetrainLog

    session = factory()
    try:
        session.add(
            RetrainLog(
                trigger_source=trigger_source,
                champion_version="v1",
                challenger_version="v2",
                status=status,
                metrics_summary={"category": category},
                created_at=created_at,
            )
        )
        session.commit()
    finally:
        session.close()


def _seed_bid_result(
    factory: Any,
    *,
    category: str = "Servc",
    opening_at: datetime,
    notice_no: str = "R1",
) -> None:
    from src.app.models.bids import BidResult

    session = factory()
    try:
        session.add(
            BidResult(
                bid_ntce_no=notice_no,
                bid_ntce_ord="00",
                category=category,
                bid_ntce_nm="시험 공고",
                sucsf_bid_rate=88.0,
                sucsf_bid_amt=100_000_000,
                rl_openg_dt=opening_at,
                collected_at=opening_at,
            )
        )
        session.commit()
    finally:
        session.close()


def _retrain_logs(factory: Any) -> list[Any]:
    from src.app.models.predictions import RetrainLog

    session = factory()
    try:
        return list(session.execute(select(RetrainLog)).scalars().all())
    finally:
        session.close()


@pytest.mark.asyncio
async def test_freshness_guard_skips_when_no_new_bid_results(
    fresh_db: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.core.timeutil import kst_now, utcnow
    from src.tasks import retrain_task

    now = utcnow()
    _seed_retrain_log(fresh_db, created_at=now - timedelta(days=2))
    _seed_bid_result(fresh_db, opening_at=kst_now(now) - timedelta(days=3))

    build = MagicMock()
    notify = AsyncMock()
    monkeypatch.setattr(retrain_task, "_build_training_dataset_thread", build)
    monkeypatch.setattr(retrain_task, "notify_retrain_skipped_stale_data", notify, raising=False)
    monkeypatch.setattr(retrain_task, "notify_empty_training_data", AsyncMock(), raising=False)

    outcome = await retrain_task.run_retrain_pipeline_task(
        {}, trigger_source="weekly_schedule", category_code="Servc"
    )

    assert outcome["status"] == "skipped"
    assert outcome["reason"] == "no_new_bid_results"
    assert outcome["new_sample_count"] == 0
    build.assert_not_called()
    notify.assert_awaited_once()

    logs = _retrain_logs(fresh_db)
    assert len(logs) == 2
    log = logs[-1]
    assert log.status == "skipped_freshness"
    assert log.metrics_summary["reason"] == "no_new_bid_results"
    assert log.metrics_summary["new_sample_count"] == 0
    assert log.metrics_summary["latest_opening_at"] is not None
    assert log.metrics_summary["category"] == "Servc"


@pytest.mark.asyncio
async def test_freshness_guard_skips_stale_opening_even_with_new_samples(
    fresh_db: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.core.timeutil import kst_now, utcnow
    from src.tasks import retrain_task

    now = utcnow()
    _seed_retrain_log(fresh_db, created_at=now - timedelta(days=20))
    # 직전 재학습 이후 새 표본이지만 최근 개찰일이 7일 기준보다 오래됐습니다.
    _seed_bid_result(fresh_db, opening_at=kst_now(now) - timedelta(days=10))

    build = MagicMock()
    monkeypatch.setattr(retrain_task, "_build_training_dataset_thread", build)
    notify = AsyncMock()
    monkeypatch.setattr(retrain_task, "notify_retrain_skipped_stale_data", notify, raising=False)
    monkeypatch.setattr(retrain_task, "notify_empty_training_data", AsyncMock(), raising=False)

    outcome = await retrain_task.run_retrain_pipeline_task(
        {}, trigger_source="weekly_schedule", category_code="Servc"
    )

    assert outcome["status"] == "skipped"
    assert outcome["reason"] == "stale_bid_results"
    assert outcome["new_sample_count"] == 1
    build.assert_not_called()

    log = _retrain_logs(fresh_db)[-1]
    assert log.status == "skipped_freshness"
    assert log.metrics_summary["reason"] == "stale_bid_results"
    assert log.metrics_summary["latest_opening_at"] is not None
    assert log.metrics_summary["max_age_days"] == 7


@pytest.mark.asyncio
async def test_freshness_guard_allows_recent_new_bid_results(
    fresh_db: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.core.timeutil import kst_now, utcnow
    from src.tasks import retrain_task

    now = utcnow()
    _seed_retrain_log(fresh_db, created_at=now - timedelta(days=2))
    _seed_bid_result(fresh_db, opening_at=kst_now(now) - timedelta(hours=3))

    build = MagicMock(return_value=pd.DataFrame())
    monkeypatch.setattr(retrain_task, "_build_training_dataset_thread", build)
    notify_empty = AsyncMock()
    monkeypatch.setattr(retrain_task, "notify_empty_training_data", notify_empty)

    outcome = await retrain_task.run_retrain_pipeline_task(
        {}, trigger_source="weekly_schedule", category_code="Servc"
    )

    assert outcome["status"] == "skipped"
    assert outcome["reason"] == "no_training_data"
    build.assert_called_once()
    # 신선도 사유가 아니라 데이터셋 빌드까지 진입했음을 확인합니다.
    logs = _retrain_logs(fresh_db)
    assert len(logs) == 2
    latest = logs[-1]
    assert latest.status == "skipped"
    assert latest.metrics_summary["reason"] == "학습 데이터가 비었습니다."


@pytest.mark.asyncio
async def test_freshness_guard_allows_explicit_manual_skip(
    fresh_db: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.core.timeutil import kst_now, utcnow
    from src.tasks import retrain_task

    now = utcnow()
    _seed_retrain_log(fresh_db, created_at=now - timedelta(days=2))
    _seed_bid_result(fresh_db, opening_at=kst_now(now) - timedelta(days=10))

    build = MagicMock(return_value=pd.DataFrame())
    monkeypatch.setattr(retrain_task, "_build_training_dataset_thread", build)
    monkeypatch.setattr(
        retrain_task, "notify_retrain_skipped_stale_data", AsyncMock(), raising=False
    )
    monkeypatch.setattr(retrain_task, "notify_empty_training_data", AsyncMock())

    outcome = await retrain_task.run_retrain_pipeline_task(
        {},
        trigger_source="manual_api",
        category_code="Servc",
        skip_freshness_check=True,
    )

    assert outcome["status"] == "skipped"
    assert outcome["reason"] == "no_training_data"
    build.assert_called_once()


@pytest.mark.asyncio
async def test_freshness_query_failure_blocks_training_and_records_failure(
    fresh_db: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.tasks import retrain_task

    build = MagicMock(return_value=pd.DataFrame())
    notify_failure = AsyncMock()
    monkeypatch.setattr(retrain_task, "_build_training_dataset_thread", build)
    monkeypatch.setattr(
        retrain_task,
        "_assess_retrain_freshness",
        MagicMock(side_effect=RuntimeError("freshness db down")),
        raising=False,
    )
    monkeypatch.setattr(retrain_task, "notify_task_failure", notify_failure)

    with pytest.raises(RuntimeError, match="freshness db down"):
        await retrain_task.run_retrain_pipeline_task(
            {}, trigger_source="weekly_schedule", category_code="Servc"
        )

    build.assert_not_called()
    logs = _retrain_logs(fresh_db)
    assert len(logs) == 1
    assert logs[0].status == "failed"
    assert logs[0].metrics_summary["reason"] == "freshness_check_failed"
    assert logs[0].metrics_summary["category"] == "Servc"
    assert "freshness db down" in logs[0].metrics_summary["error"]
    notify_failure.assert_awaited_once()


@pytest.mark.asyncio
async def test_fanout_propagates_skip_freshness_check(
    fresh_db: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.core.timeutil import kst_now, utcnow
    from src.tasks import scheduled_tasks

    now = utcnow()
    _seed_retrain_log(fresh_db, created_at=now - timedelta(days=2))
    _seed_bid_result(fresh_db, opening_at=kst_now(now) - timedelta(days=10))

    called_kwargs: list[dict[str, Any]] = []

    async def fake_pipeline(ctx, **kwargs):
        called_kwargs.append(kwargs)
        return {"status": "skipped", "reason": "no_training_data"}

    claim = MagicMock(status=scheduled_tasks.ScheduleClaimStatus.ACQUIRED, acquired=True, token="t")
    monkeypatch.setattr(scheduled_tasks.settings, "ML_WEEKLY_RETRAIN_CATEGORIES", "Servc")
    monkeypatch.setattr(scheduled_tasks, "_acquire_weekly_retrain_claim", lambda: claim)
    monkeypatch.setattr(scheduled_tasks, "release_schedule_claim", MagicMock())
    monkeypatch.setattr(scheduled_tasks, "run_retrain_pipeline_task", fake_pipeline)
    monkeypatch.setattr(scheduled_tasks, "notify_task_failure", AsyncMock())

    import src.tasks.worker as worker

    monkeypatch.setattr(worker, "heavy_task_guard", _noop_guard)

    outcome = await scheduled_tasks.run_retrain_category_fanout(
        {},
        trigger_source="manual_api",
        guard_name="manual_retrain_task",
        log_label="수동 재학습",
        notify_title="수동 재학습",
        skip_freshness_check=True,
    )

    assert outcome["status"] == "success"
    assert called_kwargs == [
        {
            "trigger_source": "manual_api",
            "category_code": "Servc",
            "skip_freshness_check": True,
        }
    ]


from contextlib import asynccontextmanager


@asynccontextmanager
async def _noop_guard(*args: Any, **kwargs: Any):
    yield None


def test_drift_auto_retrain_disabled_by_default() -> None:
    from src.app.core.config import settings

    assert settings.ML_DRIFT_AUTO_RETRAIN_ENABLED is False
    assert settings.ML_RETRAIN_FRESHNESS_MAX_AGE_DAYS == 7
    assert settings.ML_DRIFT_AUTO_RETRAIN_MIN_INTERVAL_DAYS == 3


@pytest.mark.asyncio
async def test_freshness_excludes_future_opening_dates(
    fresh_db: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.core.timeutil import kst_now, utcnow
    from src.tasks import retrain_task

    now = utcnow()
    _seed_retrain_log(fresh_db, created_at=now - timedelta(days=20))
    # 직전 재학습 이후이지만 7일보다 오래된 정상 개찰 표본입니다.
    _seed_bid_result(
        fresh_db,
        opening_at=kst_now(now) - timedelta(days=10),
        notice_no="R_PAST",
    )
    # 미래 개찰일 행은 아직 존재하지 않는 표본이므로 최신 개찰일과 신규 건수에서 빠져야 합니다.
    _seed_bid_result(
        fresh_db,
        opening_at=kst_now(now) + timedelta(days=5),
        notice_no="R_FUTURE",
    )

    build = MagicMock()
    monkeypatch.setattr(retrain_task, "_build_training_dataset_thread", build)
    monkeypatch.setattr(
        retrain_task, "notify_retrain_skipped_stale_data", AsyncMock(), raising=False
    )
    monkeypatch.setattr(retrain_task, "notify_empty_training_data", AsyncMock(), raising=False)

    outcome = await retrain_task.run_retrain_pipeline_task(
        {}, trigger_source="weekly_schedule", category_code="Servc"
    )

    assert outcome["status"] == "skipped"
    assert outcome["reason"] == "stale_bid_results"
    assert outcome["new_sample_count"] == 1
    assert datetime.fromisoformat(outcome["latest_opening_at"]) < kst_now(now)
    build.assert_not_called()


def test_recent_retrain_lookup_respects_interval_and_category(fresh_db: Any) -> None:
    from src.app.core.timeutil import utcnow
    from src.tasks import scheduled_tasks

    now = utcnow()
    _seed_retrain_log(fresh_db, category="Servc", created_at=now - timedelta(days=2))
    _seed_retrain_log(
        fresh_db,
        category="Thng",
        created_at=now - timedelta(days=10),
        trigger_source="weekly_schedule",
    )
    # 드리프트 감사 로그는 재학습 기록이 아니므로 최근 기록으로 치지 않습니다.
    _seed_retrain_log(
        fresh_db,
        category="Cnstwk",
        created_at=now - timedelta(hours=1),
        trigger_source="drift_monitor",
        status="DRIFT_DETECTED",
    )

    servc = scheduled_tasks._recent_retrain_for_category("Servc", now_utc=now)
    thng = scheduled_tasks._recent_retrain_for_category("Thng", now_utc=now)
    cnstwk = scheduled_tasks._recent_retrain_for_category("Cnstwk", now_utc=now)

    assert servc["recent"] is True
    assert servc["latest_created_at"] is not None
    assert thng["recent"] is False
    assert cnstwk["recent"] is False


def test_recent_retrain_lookup_ignores_skipped_and_failed_logs(fresh_db: Any) -> None:
    from src.app.core.timeutil import utcnow
    from src.tasks import scheduled_tasks

    now = utcnow()
    _seed_retrain_log(
        fresh_db,
        category="Servc",
        created_at=now - timedelta(hours=3),
        trigger_source="weekly_schedule",
        status="skipped_freshness",
    )
    _seed_retrain_log(
        fresh_db,
        category="Servc",
        created_at=now - timedelta(hours=1),
        trigger_source="weekly_schedule",
        status="failed",
    )

    recent = scheduled_tasks._recent_retrain_for_category("Servc", now_utc=now)

    assert recent["recent"] is False
    assert recent["latest_created_at"] is None


@pytest.mark.asyncio
async def test_drift_request_enqueues_four_days_after_weekly_retrain(
    fresh_db: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.core.config import settings
    from src.app.core.timeutil import utcnow
    from src.tasks import scheduled_tasks

    class FakeRedis:
        def __init__(self) -> None:
            self.markers: set[str] = set()
            self.enqueue_calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

        async def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None):
            if key in self.markers:
                return False
            self.markers.add(key)
            return True

        async def enqueue_job(self, name: str, *args: Any, **kwargs: Any):
            self.enqueue_calls.append((name, args, kwargs))
            return object()

    monkeypatch.setattr(settings, "ML_DRIFT_AUTO_RETRAIN_ENABLED", True)
    monkeypatch.setattr(settings, "ML_WEEKLY_RETRAIN_CATEGORIES", "Servc")
    # 주간 재학습(7일 주기) 뒤 4일이 지났으면 기본 간격(3일)을 넘겼으므로 요청해야 합니다.
    _seed_retrain_log(fresh_db, category="Servc", created_at=utcnow() - timedelta(days=4))
    redis = FakeRedis()

    result = await scheduled_tasks._request_drift_retrain({"redis": redis}, "Servc")

    assert result["requested"] is True
    assert result["reason"] == "enqueued"
    assert len(redis.enqueue_calls) == 1
    assert redis.enqueue_calls[0][1] == ("Servc",)


@pytest.mark.asyncio
async def test_drift_request_enqueues_once_for_target_category(
    fresh_db: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.core.config import settings
    from src.tasks import scheduled_tasks

    class FakeRedis:
        def __init__(self) -> None:
            self.markers: set[str] = set()
            self.enqueue_calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

        async def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None):
            assert nx is True
            assert ex is not None
            assert ex > 0
            if key in self.markers:
                return False
            self.markers.add(key)
            return True

        async def enqueue_job(self, name: str, *args: Any, **kwargs: Any):
            self.enqueue_calls.append((name, args, kwargs))
            return object()

    monkeypatch.setattr(settings, "ML_DRIFT_AUTO_RETRAIN_ENABLED", True)
    monkeypatch.setattr(settings, "ML_WEEKLY_RETRAIN_CATEGORIES", "")
    redis = FakeRedis()

    first = await scheduled_tasks._request_drift_retrain({"redis": redis}, "Servc")
    second = await scheduled_tasks._request_drift_retrain({"redis": redis}, "Servc")

    assert first["requested"] is True
    assert first["reason"] == "enqueued"
    assert first["job_name"] == scheduled_tasks.DRIFT_RETRAIN_JOB_NAME
    assert second["requested"] is False
    assert len(redis.enqueue_calls) == 1
    name, args, kwargs = redis.enqueue_calls[0]
    assert name == "drift_retrain_task"
    assert args == ("Servc",)
    assert kwargs["_job_id"].startswith("drift-retrain-request")


@pytest.mark.asyncio
async def test_drift_request_skips_recent_or_non_target_category(
    fresh_db: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.core.config import settings
    from src.app.core.timeutil import utcnow
    from src.tasks import scheduled_tasks

    class FakeRedis:
        def __init__(self) -> None:
            self.calls: list[Any] = []

        async def set(self, *args: Any, **kwargs: Any) -> bool:
            return True

        async def enqueue_job(self, *args: Any, **kwargs: Any):
            self.calls.append((args, kwargs))
            return object()

    monkeypatch.setattr(settings, "ML_DRIFT_AUTO_RETRAIN_ENABLED", True)
    monkeypatch.setattr(settings, "ML_WEEKLY_RETRAIN_CATEGORIES", "Servc,Thng")
    _seed_retrain_log(fresh_db, category="Servc", created_at=utcnow() - timedelta(days=1))
    redis = FakeRedis()

    recent = await scheduled_tasks._request_drift_retrain({"redis": redis}, "Servc")
    non_target = await scheduled_tasks._request_drift_retrain({"redis": redis}, "Frgcpt")

    assert recent["requested"] is False
    assert recent["reason"] == "recent_retrain"
    assert non_target["requested"] is False
    assert non_target["reason"] == "not_retrain_target"
    assert redis.calls == []


@pytest.mark.asyncio
async def test_drift_retrain_task_shares_weekly_claim_key(
    fresh_db: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.app.core.config import settings
    from src.tasks import scheduled_tasks

    monkeypatch.setattr(settings, "ML_DRIFT_AUTO_RETRAIN_ENABLED", True)
    monkeypatch.setattr(settings, "ML_WEEKLY_RETRAIN_CATEGORIES", "Servc")
    claim = scheduled_tasks.ScheduleClaimResult(
        status=scheduled_tasks.ScheduleClaimStatus.ALREADY_CLAIMED,
        key=scheduled_tasks.WEEKLY_RETRAIN_CLAIM_KEY,
        owner="weekly_retrain",
        ttl=scheduled_tasks.WEEKLY_RETRAIN_CLAIM_TTL_SECONDS,
        token=None,
    )
    monkeypatch.setattr(scheduled_tasks, "_acquire_weekly_retrain_claim", lambda: claim)

    import src.tasks.worker as worker

    monkeypatch.setattr(worker, "heavy_task_guard", _noop_guard)

    outcome = await scheduled_tasks.drift_retrain_task({}, category="Servc")

    assert outcome["status"] == "skipped"
    assert outcome["reason"] == "already_running"


def test_drift_monitor_requests_retrain_when_drift_detected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.tasks import scheduled_tasks

    drift_verdict = {
        "status": "DRIFT_DETECTED",
        "recent_samples": 100,
        "total_features_checked": 10,
        "drift_feature_count": 2,
        "drift_features": [{"name": "x", "psi": 0.3}],
        "window_drift": True,
        "by_subgroup": None,
        "drift_subgroup_type": None,
    }

    monkeypatch.setattr(
        scheduled_tasks,
        "_resolve_drift_monitor_targets",
        lambda: ({"Servc": "servc_model"}, {}),
    )
    monkeypatch.setattr(
        scheduled_tasks,
        "load_baseline_distributions",
        lambda baseline_dir: {"model_version": "v1"},
    )
    monkeypatch.setattr(
        scheduled_tasks,
        "_compute_drift_assessment_thread",
        lambda *args, **kwargs: drift_verdict,
    )
    monkeypatch.setattr(scheduled_tasks, "_previous_window_drift", lambda *args, **kwargs: False)
    monkeypatch.setattr(
        scheduled_tasks, "apply_drift_persistence", lambda verdict, previous: verdict
    )
    monkeypatch.setattr(scheduled_tasks, "_record_drift_log", lambda **kwargs: None)
    monkeypatch.setattr(scheduled_tasks, "notify_drift_detected", AsyncMock())
    request = AsyncMock(return_value={"requested": True, "reason": "enqueued"})
    monkeypatch.setattr(scheduled_tasks, "_request_drift_retrain", request)

    outcome = asyncio.run(scheduled_tasks._run_drift_monitor({}, 30, "/tmp/registry"))

    assert outcome["categories"]["Servc"]["status"] == "DRIFT_DETECTED"
    assert outcome["categories"]["Servc"]["retrain_request"] == {
        "requested": True,
        "reason": "enqueued",
    }
    request.assert_awaited_once()
    assert request.await_args.args[1] == "Servc"
