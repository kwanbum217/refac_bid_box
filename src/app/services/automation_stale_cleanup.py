"""워커 강제 종료 뒤 running 으로 남은 자동화 실행 기록 정리.

기본값은 비활성이다. 비활성 상태에서는 어떤 행도 변경하지 않고 대상 건수만 남긴다.
대상 판정은 실행 종류별 최대 실행 시간에 여유를 더한 시간을 넘겼고, Redis 의
스케줄 claim 과 Arq 진행 표시, 현재 프로세스의 무거운 작업 잠금 어디에도
실행 중 증거가 없을 때로 제한한다. 확인 자체가 불가능하면 보수적으로 건드리지 않는다.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from src.app.core.config import settings
from src.app.core.timeutil import utcnow
from src.app.models.chatbot import PipelineExecution

logger = logging.getLogger(__name__)

STATUS_RUNNING = "running"
STATUS_FAILED = "failed"

# worker.HEAVY_JOB_TIMEOUT_SECONDS 와 기본 WorkerSettings.job_timeout 을 실행 종류별로
# 반영한다. 여기에 없는 실행 종류는 최대 시간을 확인할 수 없으므로 건드리지 않는다.
LIGHT_JOB_TIMEOUT_SECONDS = 1800
HEAVY_JOB_TIMEOUT_SECONDS = 10800
MAX_EXECUTION_SECONDS_BY_RUN_MODE: dict[str, int] = {
    "preflight_only": LIGHT_JOB_TIMEOUT_SECONDS,
    "predict_only": LIGHT_JOB_TIMEOUT_SECONDS,
    "collect_only": HEAVY_JOB_TIMEOUT_SECONDS,
    "kb_only": HEAVY_JOB_TIMEOUT_SECONDS,
    "refresh_data": HEAVY_JOB_TIMEOUT_SECONDS,
    "manual_full": HEAVY_JOB_TIMEOUT_SECONDS,
    "retrain_only": HEAVY_JOB_TIMEOUT_SECONDS,
    "nightly_schedule": HEAVY_JOB_TIMEOUT_SECONDS,
    "development_data_refresh": HEAVY_JOB_TIMEOUT_SECONDS,
}

SCHEDULE_COLLECTION_CLAIM_KEY = "bidbox:schedule:collection_claim"
WEEKLY_RETRAIN_CLAIM_KEY = "bidbox:schedule:weekly_retrain_claim"
RUN_MODE_CLAIM_KEYS: dict[str, tuple[str, ...]] = {
    "nightly_schedule": (SCHEDULE_COLLECTION_CLAIM_KEY,),
    "development_data_refresh": (SCHEDULE_COLLECTION_CLAIM_KEY,),
    "refresh_data": (SCHEDULE_COLLECTION_CLAIM_KEY,),
    "collect_only": (SCHEDULE_COLLECTION_CLAIM_KEY,),
    "retrain_only": (WEEKLY_RETRAIN_CLAIM_KEY,),
}

ARQ_IN_PROGRESS_KEY_PREFIX = "arq:in-progress:"
ARQ_QUEUE_KEY = "arq:queue"
HEAVY_RUN_MODES = frozenset(
    {
        "collect_only",
        "kb_only",
        "manual_full",
        "refresh_data",
        "retrain_only",
        "nightly_schedule",
        "development_data_refresh",
    }
)
CLEANUP_PAYLOAD_KEY = "stale_execution_cleanup"
DEFAULT_GRACE_SECONDS = 1800

_UNSET = object()


@dataclass(frozen=True)
class StaleCandidate:
    """정리 대상으로 판정된 실행의 미리보기 정보다."""

    execution_id: str
    started_at: str
    run_mode: str
    reason: str
    arq_job_id: str | None = None

    def as_dict(self) -> dict[str, str | None]:
        return {
            "execution_id": self.execution_id,
            "started_at": self.started_at,
            "run_mode": self.run_mode,
            "reason": self.reason,
            "arq_job_id": self.arq_job_id,
        }


@dataclass(frozen=True)
class CleanupSummary:
    enabled: bool
    candidates: tuple[StaleCandidate, ...]
    updated_count: int
    skipped_recent: int
    skipped_live: int
    skipped_unknown: int


@dataclass(frozen=True)
class _PendingUpdate:
    candidate: StaleCandidate
    row_id: int
    payload: dict[str, Any]
    logs_summary: str
    now: datetime


@dataclass(frozen=True)
class _Evidence:
    live: bool | None
    signals: tuple[str, ...] = ()


def _naive_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _iso(value: datetime) -> str:
    return _naive_utc(value).isoformat()


def max_execution_seconds(run_mode: str) -> int | None:
    return MAX_EXECUTION_SECONDS_BY_RUN_MODE.get(run_mode)


def stale_threshold_seconds(run_mode: str, grace_seconds: int) -> int | None:
    max_seconds = max_execution_seconds(run_mode)
    if max_seconds is None:
        return None
    return max_seconds + max(int(grace_seconds), 0)


def format_stale_reason(
    *,
    run_mode: str,
    started_at: datetime,
    max_seconds: int,
    grace_seconds: int,
    now: datetime,
) -> str:
    elapsed = int((_naive_utc(now) - _naive_utc(started_at)).total_seconds())
    return (
        "stale_execution_cleanup: "
        f"run_mode={run_mode} started_at={_iso(started_at)} "
        f"최대 실행 시간 {max_seconds}초 + 여유 {grace_seconds}초 ({max_seconds + grace_seconds}초)를 "
        f"경과({elapsed}초)했고 진행 증거가 없어 failed 로 정리"
    )


def get_cleanup_redis_client() -> Any:
    """스케줄 claim 조회에 쓰는 Redis 클라이언트. 연결 불가면 None."""
    try:
        from src.tasks.scheduled_tasks import get_schedule_redis_conn

        return get_schedule_redis_conn().client()
    except Exception:
        logger.warning("오래된 자동화 실행 정리: Redis 연결 확인 실패", exc_info=True)
        return None


def _local_heavy_lock_evidence(run_mode: str) -> bool | None:
    """같은 프로세스에서 무거운 작업이 실제로 잠금을 잡고 있는지 본다.

    다른 워커 프로세스의 로컬 잠금은 볼 수 없으므로, 그 실행들은 별도로 Arq 진행
    표시와 스케줄 claim 으로 보호한다. 확인 자체가 실패하면 None 을 돌려준다.
    """
    try:
        from src.tasks.worker import get_heavy_task_lock, get_running_heavy_tasks
    except Exception:
        return None
    if run_mode not in HEAVY_RUN_MODES:
        return False
    try:
        if get_running_heavy_tasks():
            return True
        return bool(get_heavy_task_lock().locked())
    except Exception:
        return None


def _probe_evidence(
    *,
    run_mode: str,
    arq_job_id: str | None,
    redis_client: Any,
) -> _Evidence:
    local_live = _local_heavy_lock_evidence(run_mode)
    if local_live is True:
        return _Evidence(True, ("heavy_task_lock",))
    if local_live is None:
        return _Evidence(None)
    if redis_client is None:
        return _Evidence(None)
    signals: list[str] = []
    try:
        if arq_job_id:
            if redis_client.exists(f"{ARQ_IN_PROGRESS_KEY_PREFIX}{arq_job_id}"):
                return _Evidence(True, ("arq_in_progress",))
            if redis_client.zscore(ARQ_QUEUE_KEY, arq_job_id) is not None:
                return _Evidence(True, ("arq_queue",))
        for claim_key in RUN_MODE_CLAIM_KEYS.get(run_mode, ()):
            if redis_client.get(claim_key):
                return _Evidence(True, (*signals, f"schedule_claim:{claim_key}"))
    except Exception:
        return _Evidence(None)
    return _Evidence(False, tuple(signals))


def _resolve_pending(
    row: PipelineExecution,
    *,
    now: datetime,
    grace_seconds: int,
    redis_client_resolver: Callable[[], Any],
    redis_client_cache: dict[str, Any],
) -> tuple[_PendingUpdate | None, str]:
    """행 하나를 판정해 (갱신안, 상태)를 돌려준다.

    상태는 "candidate", "recent", "live", "unknown" 중 하나다.
    """
    started_at = row.started_at
    if started_at is None:
        return None, "unknown"
    started = _naive_utc(started_at)
    run_mode = row.run_mode or ""
    max_seconds = max_execution_seconds(run_mode)
    if max_seconds is None:
        return None, "unknown"
    grace = max(int(grace_seconds), 0)
    elapsed = (now - started).total_seconds()
    # 경계값과 같으면 아직 최대 실행 시간을 넘지 않은 것으로 본다.
    if elapsed <= max_seconds + grace:
        return None, "recent"

    payload_raw = row.raw_status_payload
    if payload_raw is None:
        original_payload: dict[str, Any] = {}
    elif isinstance(payload_raw, dict):
        original_payload = dict(payload_raw)
    else:
        return None, "unknown"

    if "redis_client" not in redis_client_cache:
        redis_client_cache["redis_client"] = redis_client_resolver()
    redis_client = redis_client_cache["redis_client"]

    arq_job_id_raw = original_payload.get("arq_job_id")
    arq_job_id = str(arq_job_id_raw) if arq_job_id_raw else None
    evidence = _probe_evidence(
        run_mode=run_mode,
        arq_job_id=arq_job_id,
        redis_client=redis_client,
    )
    if evidence.live is None:
        return None, "unknown"
    if evidence.live:
        return None, "live"

    reason = format_stale_reason(
        run_mode=run_mode,
        started_at=started,
        max_seconds=max_seconds,
        grace_seconds=grace,
        now=now,
    )
    candidate = StaleCandidate(
        execution_id=row.execution_id,
        started_at=_iso(started),
        run_mode=run_mode,
        reason=reason,
        arq_job_id=arq_job_id,
    )
    new_payload = dict(original_payload)
    new_payload.setdefault(
        CLEANUP_PAYLOAD_KEY,
        {
            "reason": reason,
            "cleaned_at": now.isoformat(),
            "previous_status": STATUS_RUNNING,
            "run_mode": run_mode,
            "started_at": _iso(started),
            "max_execution_seconds": max_seconds,
            "grace_seconds": grace,
        },
    )
    pending = _PendingUpdate(
        candidate=candidate,
        row_id=row.id,
        payload=new_payload,
        logs_summary=row.logs_summary or "",
        now=now,
    )
    return pending, "candidate"


def _scan(
    session: Session,
    *,
    now: datetime,
    grace_seconds: int,
    redis_client: Any,
    apply: bool,
    enabled: bool,
) -> CleanupSummary:
    now_naive = _naive_utc(now)
    use_default_redis = redis_client is _UNSET
    redis_client_cache: dict[str, Any] = {}

    def resolve_redis() -> Any:
        if use_default_redis:
            return get_cleanup_redis_client()
        return redis_client

    rows = session.scalars(
        select(PipelineExecution)
        .where(PipelineExecution.status == STATUS_RUNNING)
        .order_by(PipelineExecution.id)
    ).all()

    candidates: list[StaleCandidate] = []
    pending_updates: list[_PendingUpdate] = []
    skipped_recent = 0
    skipped_live = 0
    skipped_unknown = 0
    for row in rows:
        pending, state = _resolve_pending(
            row,
            now=now_naive,
            grace_seconds=grace_seconds,
            redis_client_resolver=resolve_redis,
            redis_client_cache=redis_client_cache,
        )
        if state == "recent":
            skipped_recent += 1
        elif state == "live":
            skipped_live += 1
        elif state == "unknown":
            skipped_unknown += 1
        if pending is not None:
            candidates.append(pending.candidate)
            pending_updates.append(pending)

    updated_count = 0
    if apply and pending_updates:
        try:
            for pending in pending_updates:
                reason = pending.candidate.reason
                logs_summary = (
                    f"{pending.logs_summary}\n{reason}" if pending.logs_summary else reason
                )
                result = cast(
                    CursorResult[Any],
                    session.execute(
                        update(PipelineExecution)
                        .where(
                            PipelineExecution.id == pending.row_id,
                            PipelineExecution.status == STATUS_RUNNING,
                        )
                        .values(
                            status=STATUS_FAILED,
                            ended_at=func.coalesce(PipelineExecution.ended_at, pending.now),
                            logs_summary=logs_summary,
                            raw_status_payload=pending.payload,
                            updated_at=pending.now,
                        )
                    ),
                )
                updated_count += int(result.rowcount or 0)
            session.commit()
        except Exception:
            session.rollback()
            raise

    return CleanupSummary(
        enabled=enabled,
        candidates=tuple(candidates),
        updated_count=updated_count,
        skipped_recent=skipped_recent,
        skipped_live=skipped_live,
        skipped_unknown=skipped_unknown,
    )


def cleanup_stale_executions(
    session: Session,
    *,
    now: datetime | None = None,
    enabled: bool | None = None,
    grace_seconds: int | None = None,
    redis_client: Any = _UNSET,
) -> CleanupSummary:
    """running 으로 남은 오래된 실행을 정리한다. 비활성이면 아무 행도 바꾸지 않는다."""
    effective_enabled = (
        bool(settings.AUTOMATION_STALE_CLEANUP_ENABLED) if enabled is None else bool(enabled)
    )
    effective_grace = (
        int(settings.AUTOMATION_STALE_CLEANUP_GRACE_SECONDS)
        if grace_seconds is None
        else int(grace_seconds)
    )
    return _scan(
        session,
        now=_naive_utc(now) if now is not None else _naive_utc(utcnow()),
        grace_seconds=effective_grace,
        redis_client=redis_client,
        apply=effective_enabled,
        enabled=effective_enabled,
    )


def preview_stale_executions(
    session: Session,
    *,
    now: datetime | None = None,
    grace_seconds: int | None = None,
    redis_client: Any = _UNSET,
) -> tuple[StaleCandidate, ...]:
    """읽기 전용 미리보기. 설정과 무관하게 어떤 행도 변경하지 않는다."""
    effective_grace = (
        int(settings.AUTOMATION_STALE_CLEANUP_GRACE_SECONDS)
        if grace_seconds is None
        else int(grace_seconds)
    )
    summary = _scan(
        session,
        now=_naive_utc(now) if now is not None else _naive_utc(utcnow()),
        grace_seconds=effective_grace,
        redis_client=redis_client,
        apply=False,
        enabled=False,
    )
    return summary.candidates


def run_worker_startup_cleanup(
    session_factory: Callable[[], Session],
    *,
    now: datetime | None = None,
    enabled: bool | None = None,
    grace_seconds: int | None = None,
    redis_client: Any = _UNSET,
) -> CleanupSummary:
    """워커 기동 시 한 번 실행한다. 비활성이면 대상 건수만 로그로 남긴다."""
    effective_enabled = (
        bool(settings.AUTOMATION_STALE_CLEANUP_ENABLED) if enabled is None else bool(enabled)
    )
    session = session_factory()
    try:
        summary = cleanup_stale_executions(
            session,
            now=now,
            enabled=effective_enabled,
            grace_seconds=grace_seconds,
            redis_client=redis_client,
        )
    finally:
        session.close()

    if effective_enabled:
        logger.info(
            "오래된 자동화 실행 정리: 대상 %d건, 갱신 %d건 (최근 %d, 진행 중 %d, 확인 불가 %d)",
            len(summary.candidates),
            summary.updated_count,
            summary.skipped_recent,
            summary.skipped_live,
            summary.skipped_unknown,
        )
    else:
        logger.info(
            "오래된 자동화 실행 정리 비활성: 대상 %d건, 변경 없음 (최근 %d, 진행 중 %d, 확인 불가 %d)",
            len(summary.candidates),
            summary.skipped_recent,
            summary.skipped_live,
            summary.skipped_unknown,
        )
    return summary
