"""
src/tasks/worker.py

Arq 워커 진입점. 원본 Harness 파이프라인 실행 백엔드를 대체합니다.

실행:
    arq src.tasks.worker.WorkerSettings
    arq src.tasks.worker.BackupWorkerSettings
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from arq import cron
from arq.connections import RedisSettings
from arq.worker import Function as ArqFunction
from arq.worker import func as arq_func
from sqlalchemy import select

from src.app.core.cache import CacheLayer
from src.app.core.config import settings
from src.app.core.db import SessionLocal
from src.app.core.logging_config import configure_logging
from src.app.core.observability import (
    arq_on_job_end,
    arq_on_job_start,
    setup_observability,
    traced_worker_task,
)
from src.app.core.timeutil import utcnow
from src.app.models.schedule_run_log import ScheduleRunLog
from src.app.services.automation_stale_cleanup import run_worker_startup_cleanup
from src.ml.core4_floor_monitor import (
    CORE4_FLOOR_COVERAGE_MONITOR_HOUR,
    CORE4_FLOOR_COVERAGE_MONITOR_JOB_TIMEOUT_SECONDS,
    CORE4_FLOOR_COVERAGE_MONITOR_MINUTE,
    core4_floor_coverage_monitor_task,
)
from src.ml.core4_prospective import (
    PREDICTION_HOUR as CORE4_PROSPECTIVE_PREDICTION_HOUR,
)
from src.ml.core4_prospective import (
    PREDICTION_MINUTE as CORE4_PROSPECTIVE_PREDICTION_MINUTE,
)
from src.ml.core4_prospective import (
    SCORING_HOUR as CORE4_PROSPECTIVE_SCORING_HOUR,
)
from src.ml.core4_prospective import (
    SCORING_MINUTE as CORE4_PROSPECTIVE_SCORING_MINUTE,
)
from src.tasks import notifier, schedule_run_markers
from src.tasks.automation_tasks import (
    collect_bids_task,
    manual_full_task,
    manual_retrain_task,
    preflight_check_task,
    refresh_data_task,
    update_kb_task,
    validate_model_task,
)
from src.tasks.basis_amount_task import (
    BASIS_AMOUNT_DAILY_CRON_HOUR,
    BASIS_AMOUNT_DAILY_CRON_MINUTE,
    BASIS_AMOUNT_DAILY_JOB_TIMEOUT_SECONDS,
    BASIS_AMOUNT_HOURLY_CRON_MINUTE,
    BASIS_AMOUNT_HOURLY_JOB_TIMEOUT_SECONDS,
    basis_amount_daily_task,
    basis_amount_hourly_task,
)
from src.tasks.coverage_tasks import result_coverage_monitor_task
from src.tasks.error_payload import summarize_error
from src.tasks.judge_daily_task import (
    JUDGE_DAILY_CRON_KST,
    JUDGE_DAILY_JOB_NAME,
    JUDGE_DAILY_JOB_TIMEOUT_SECONDS,
    judge_daily_task,
)
from src.tasks.retrain_task import run_retrain_pipeline_task
from src.tasks.scheduled_tasks import (
    BAND_REGIME_DAILY_HOUR,
    BAND_REGIME_DAILY_JOB_TIMEOUT_SECONDS,
    BAND_REGIME_DAILY_MINUTE,
    COMPARE_STATS_WARM_JOB_TIMEOUT_SECONDS,
    COMPARE_STATS_WARM_MINUTES,
    COPILOT_ATTACHMENT_PURGE_DAY,
    COPILOT_ATTACHMENT_PURGE_HOUR,
    COPILOT_ATTACHMENT_PURGE_JOB_TIMEOUT_SECONDS,
    COPILOT_ATTACHMENT_PURGE_MINUTE,
    COPILOT_EVENTS_PURGE_DAY,
    COPILOT_EVENTS_PURGE_HOUR,
    COPILOT_EVENTS_PURGE_JOB_TIMEOUT_SECONDS,
    COPILOT_EVENTS_PURGE_MINUTE,
    COPILOT_RISK_PREANALYZE_CRON_KST,
    COPILOT_RISK_PREANALYZE_JOB_TIMEOUT_SECONDS,
    CORE4_FLOOR_RETRAIN_HOUR,
    CORE4_FLOOR_RETRAIN_JOB_TIMEOUT_SECONDS,
    CORE4_FLOOR_RETRAIN_MINUTE,
    CORE4_PROSPECTIVE_JOB_TIMEOUT_SECONDS,
    CORE4_PROSPECTIVE_PREDICT_TASK_NAME,
    CORE4_PROSPECTIVE_SCORE_TASK_NAME,
    DRIFT_MONITOR_CATCHUP_JOB_NAME,
    DRIFT_MONITOR_JOB_TIMEOUT_SECONDS,
    HOME_SUMMARY_WARM_JOB_TIMEOUT_SECONDS,
    HOME_SUMMARY_WARM_MINUTES,
    INTRADAY_COLLECT_JOB_TIMEOUT_SECONDS,
    JUDGE_DRIFT_HOUR,
    JUDGE_DRIFT_JOB_TIMEOUT_SECONDS,
    JUDGE_DRIFT_MINUTE,
    JUDGE_DRIFT_WEEKDAY,
    ML_AUTO_PROMOTION_HOUR,
    ML_AUTO_PROMOTION_JOB_TIMEOUT_SECONDS,
    ML_AUTO_PROMOTION_MINUTE,
    PREARNG_DAILY_HOUR,
    PREARNG_DAILY_JOB_TIMEOUT_SECONDS,
    PREARNG_DAILY_MINUTE,
    RAG_STATS_WARM_HOUR,
    RAG_STATS_WARM_JOB_NAME,
    RAG_STATS_WARM_JOB_TIMEOUT_SECONDS,
    RAG_STATS_WARM_MINUTE,
    RESULT_COVERAGE_CATCHUP_JOB_NAME,
    RESULT_COVERAGE_JOB_TIMEOUT_SECONDS,
    SANCTION_SYNC_HOUR,
    SANCTION_SYNC_JOB_TIMEOUT_SECONDS,
    SANCTION_SYNC_MINUTE,
    WEEKLY_RETRAIN_CATCHUP_JOB_NAME,
    WEEKLY_RETRAIN_JOB_TIMEOUT_SECONDS,
    WIN_RECORDS_REFRESH_HOUR,
    WIN_RECORDS_REFRESH_JOB_TIMEOUT_SECONDS,
    WIN_RECORDS_REFRESH_MINUTE,
    analyze_stored_notice,
    attachment_purge_task,
    backup_schedule_task,
    band_regime_daily_task,
    collect_and_analyze_notice,
    compare_stats_snapshot_warm_task,
    copilot_events_purge_task,
    copilot_risk_preanalyze_task,
    core4_floor_retrain_task,
    core4_prospective_predict_task,
    core4_prospective_score_task,
    development_data_refresh_task,
    drift_monitor_task,
    drift_retrain_task,
    intraday_collect_task,
    judge_drift_monitor_task,
    ml_auto_promotion_task,
    nightly_schedule_task,
    prearng_daily_task,
    run_drift_monitor_catchup_task,
    run_result_coverage_catchup_task,
    run_schedule_catchup_task,
    run_weekly_retrain_catchup_task,
    sanction_sync_task,
    warm_bid_preference_task,
    warm_home_summary_task,
    warm_rag_region_stats_task,
    weekly_retrain_task,
    win_records_refresh_task,
)
from src.tasks.summary_tasks import (
    collect_demand_institutions_task,
    rebuild_dataset_summary_task,
    refresh_institution_catalog_task,
)

logger = logging.getLogger(__name__)

_heavy_task_lock: asyncio.Lock | None = None
_running_heavy_tasks: set[str] = set()
_in_heavy_task: ContextVar[bool] = ContextVar("_in_heavy_task", default=False)

HEAVY_TASK_NAMES: frozenset[str] = frozenset(
    {
        "collect_bids_task",
        "update_kb_task",
        "manual_full_task",
        "refresh_data_task",
        "manual_retrain_task",
        # 주간 크론이 카테고리마다 직접 부르고 수동 디스패치도 가능하다. 기본 1800초로는
        # 카테고리 fan-out 학습이 끝나기 전에 잡이 잘리므로 3시간 타임아웃을 받게 한다.
        "run_retrain_pipeline_task",
        # 스스로 무거운 일을 하지 않고 run_automation_pipeline 을 부른다. 그 하위 호출에서
        # run_mode 기반 잠금이 이미 걸리므로 동시 실행은 막힌다. 그럼에도 목록에 넣는 이유는
        # _apply_heavy_task_settings 의 3시간 타임아웃이 이 목록을 기준으로 적용되기 때문이다.
        # 빠지면 기본 1800초가 걸리는데, 잠금 대기 시간이 job_timeout 안에서 흐르므로 앞선
        # 무거운 작업이 길면 대기 중 타임아웃으로 실패해 재시도 큐로 되돌아간다.
        # 2026-09-09 실측에서 이 태스크가 966초를 썼고 1800초까지 여유가 크지 않았다.
        # nightly_schedule_task 는 여기에 넣지 않는다. cron 등록에서 timeout=10800 을
        # 직접 받고 있으며 WorkerSettings.functions 에는 없어 이 목록의 적용 대상이 아니다.
        "run_schedule_catchup_task",
        # 주간 재학습 따라잡기는 본문이 heavy_task_guard 안에서 돌아 잠금 대기가
        # job_timeout 안에서 흐른다. 기본 1800초로는 앞선 무거운 작업이 길 때 대기 중
        # 타임아웃되므로 원 태스크와 같은 3시간 상한을 받게 한다.
        "run_weekly_retrain_catchup_task",
        # 드리프트 감지로 요청되는 재학습도 주간 fan-out 과 같은 학습을 수행하므로
        # 기본 1800초 대신 3시간 타임아웃을 받게 한다.
        "drift_retrain_task",
        # 자동 승격은 표본 수천 건을 운영 경로로 예측하고 세대를 교체하므로
        # 무거운 작업 가드와 3시간 타임아웃을 받게 한다.
        "ml_auto_promotion_task",
        # 코어4 하한율 모델 재학습은 대용량 프레임 학습과 운영 경로 짝 비교를
        # 수행하므로 다른 무거운 작업과 같은 잠금·상한을 받게 한다.
        "core4_floor_retrain_task",
        # 하한율 모델 적중률 감시는 자동 승격과 같은 heavy_task_guard 를 잡아
        # 두 작업이 같은 프로세스에서 예측 특징 주입을 동시에 바꿔 끼우지 않게 한다.
        "core4_floor_coverage_monitor_task",
    }
)

HEAVY_RUN_MODES: frozenset[str] = frozenset(
    {
        "collect_only",
        "kb_only",
        "manual_full",
        "refresh_data",
        "retrain_only",
        "nightly_schedule",
    }
)


def get_heavy_task_lock() -> asyncio.Lock:
    """무거운 태스크 상호 배제 잠금을 반환합니다."""
    global _heavy_task_lock
    if _heavy_task_lock is None:
        _heavy_task_lock = asyncio.Lock()
    return _heavy_task_lock


def reset_heavy_task_lock(lock: asyncio.Lock | None = None) -> None:
    """테스트 격리를 위해 잠금 인스턴스를 재설정하거나 주입합니다."""
    global _heavy_task_lock
    _heavy_task_lock = lock
    _running_heavy_tasks.clear()


def get_running_heavy_tasks() -> set[str]:
    """현재 실행 중인 무거운 태스크 이름 집합을 반환합니다."""
    return set(_running_heavy_tasks)


def is_in_heavy_task() -> bool:
    """현재 비동기 컨텍스트가 무거운 태스크 가드 내부인지 확인합니다."""
    return _in_heavy_task.get()


@asynccontextmanager
async def heavy_task_guard(task_name: str) -> AsyncIterator[None]:
    """무거운 태스크 단일 실행 잠금 (Heavy Task Single Execution Lock).

    [설계 근거]
    1. 메모리 폭주 방지: update_kb_task, collect_bids_task, manual_full_task 등
       DB 전량 또는 KB 전량을 다루는 무거운 태스크는 단일 실행 시에도 수 GB의 메모리를 사용합니다.
       동시에 여러 건이 실행되면 컨테이너 메모리 한계(OOM)를 초과하여 워커가 소멸합니다.
       따라서 무거운 태스크 간에는 상호 배제(동시 실행 상한 = 1)가 필수적입니다.
    2. 가벼운 태스크 처리량 유지:
       WorkerSettings.max_jobs = 4 는 유지하며, preflight_check_task, validate_model_task 등
       가벼운 태스크는 잠금을 획득하지 않고 병렬 실행됩니다.
    3. 재시도 보존 (No Retry Burn):
       arq 의 Retry(defer) 예외를 사용해 재큐잉하면 arq.worker.run_job 내부의
       incr(retry_key_prefix + job_id) 로 인해 매번 job_try 가 증가하여
       기본 max_tries(5)를 빠르게 소진하고 태스크가 영구 소멸됩니다.
       실측 사례에서도 장애 재기동 시 태스크들이 이미 try=3, try=2 상태였으므로
       Retry(defer) 방식은 태스크 유실을 초래합니다.
       반면 asyncio 잠금 대기는 try 카운트를 소진하지 않고 안전하게 순차 실행합니다.

    [기각된 대안]
    - 대안 1 (max_jobs = 1 로 일괄 축소): 가벼운 태스크까지 직렬화되어 전체 처리량이 저하됨 (기각).
    - 대안 2 (태스크별 개별 세마포어): update_kb_task 와 collect_bids_task 가 동시에 돌면
      서로 다른 태스크라도 메모리 합산으로 워커가 사망하므로 태스크 간 상호 배제가 필수 (기각).
    - 대안 3 (중복 작업 조용한 폐기): 실패한 작업의 재시도는 시스템 일관성에 필수적이므로
      버려서는 안 됨 (기각).
    - 대안 4 (arq Retry deferral): retry_key_prefix 카운트 소진으로 재시도 한도 초과 실패 유발 (기각).
    """
    if _in_heavy_task.get():
        yield
        return

    lock = get_heavy_task_lock()
    if lock.locked():
        logger.info("무거운 태스크 '%s' 실행 잠금 대기 중...", task_name)
    async with lock:
        _in_heavy_task.set(True)
        _running_heavy_tasks.add(task_name)
        logger.info(
            "무거운 태스크 '%s' 실행 잠금 획득 (현재 실행 중인 무거운 태스크: %s)",
            task_name,
            list(_running_heavy_tasks),
        )
        try:
            yield
        finally:
            _running_heavy_tasks.discard(task_name)
            _in_heavy_task.set(False)
            logger.info("무거운 태스크 '%s' 실행 잠금 해제 완료", task_name)


WORKER_HEARTBEAT_KEY = "bidbox:worker:heartbeat"
BACKUP_WORKER_HEARTBEAT_KEY = "bidbox:backup_worker:heartbeat"
QUEUE_BACKLOG_KEY = "bidbox:worker:queue_backlog"
SCHEDULE_STATUS_KEY = "bidbox:worker:schedules"
OBSERVATION_TTL_SECONDS = 7 * 24 * 60 * 60
ARQ_QUEUE_KEY = "arq:queue"
SCHEDULE_CATCHUP_JOB_NAME = "run_schedule_catchup_task"
SCHEDULE_CATCHUP_JOB_ID = "schedule-catchup-startup"
# 스케줄 작업 타임아웃은 scheduled_tasks.py 의 단일 정의를 그대로 씁니다.
# 따라잡기 잡도 원 태스크와 같은 제한을 받도록 여기서 이름만 붙여 재사용합니다.
SCHEDULE_CATCHUP_JOB_TIMEOUT_SECONDS = WEEKLY_RETRAIN_JOB_TIMEOUT_SECONDS
MONITOR_CATCHUP_JOB_TIMEOUT_SECONDS = DRIFT_MONITOR_JOB_TIMEOUT_SECONDS
_worker_cache = CacheLayer()
_worker_id = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:12]}"


@dataclass(frozen=True)
class ScheduleRunTiming:
    """`_record_schedule` 이 넘기는 실행 구간 정보.

    `record_schedule_result` 의 기존 세 인자 시그니처를 쓰는 호출부가 남아 있어
    실행 정보는 인자가 아니라 ContextVar 로 넘깁니다. `asyncio.to_thread` 가
    컨텍스트를 복사하므로 기록 스레드에서도 같은 값을 읽습니다.
    """

    started_at: datetime
    finished_at: datetime
    duration_ms: int
    error_type: str | None = None
    error_message: str | None = None


schedule_run_timing: ContextVar[ScheduleRunTiming | None] = ContextVar(
    "schedule_run_timing", default=None
)

SCHEDULE_ERROR_MESSAGE_LIMIT = 1000


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _redis_queue_metrics(now_ms: int | None = None) -> dict[str, int] | None:
    """Arq 큐 적체 지표를 정렬 집합(ZSET) 기준으로 조회합니다.

    - pending: 현재 시각 이하 score (지금 즉시 실행 대기 중인 작업 수)
    - total: 큐의 전체 작업 수 (zcard)
    - deferred: 미래 예약 작업 수 (total - pending)

    Redis 장애는 관측 실패(None)로 처리합니다.
    """
    try:
        client = getattr(_worker_cache, "client", lambda: None)()
        if client is None and hasattr(_worker_cache, "_conn"):
            conn = _worker_cache._conn
            if hasattr(conn, "client"):
                client = conn.client()
        if client is None:
            return None

        current_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
        ready = int(client.zcount(ARQ_QUEUE_KEY, "-inf", current_ms))
        total = int(client.zcard(ARQ_QUEUE_KEY))
        deferred = max(0, total - ready)
        return {
            "pending": ready,
            "total": total,
            "deferred": deferred,
        }
    except Exception:
        return None


def _redis_queue_length() -> int | None:
    """Arq 큐의 즉시 실행 대기 작업 수(pending)를 반환합니다.

    하위 호환성을 위해 유지합니다.
    """
    metrics = _redis_queue_metrics()
    return metrics["pending"] if metrics is not None else None


def _observation_redis_client() -> Any | None:
    """관측 기록용 원시 Redis 클라이언트. 사용할 수 없으면 None 입니다.

    CacheLayer 의 메모리 대체값은 쓸 수 없습니다. Redis 가 없을 때 메모리
    값으로 생존 여부를 판정하면 다른 worker 의 살아 있는 실행을 죽은 것으로
    오판할 수 있습니다.
    """
    try:
        getter = getattr(_worker_cache, "client", None)
        if getter is None:
            return None
        return getter()
    except Exception:
        return None


def record_worker_heartbeat(key: str = WORKER_HEARTBEAT_KEY) -> None:
    """워커 생존 시각, 식별자와 관측 시점의 큐 적체를 기록합니다."""
    now = _now_iso()
    try:
        _worker_cache.set(
            key,
            {"worker_id": _worker_id, "last_seen_at": now},
            OBSERVATION_TTL_SECONDS,
        )
    except Exception:
        logger.debug("워커 heartbeat 기록 실패 (무시됨)")

    try:
        client = _observation_redis_client()
        if client is not None:
            schedule_run_markers.refresh_worker_liveness(client, _worker_id)
    except Exception:
        logger.debug("워커 생존 표식 갱신 실패 (무시됨)")

    if key != WORKER_HEARTBEAT_KEY:
        return

    try:
        metrics = _redis_queue_metrics()
        if metrics is not None:
            _worker_cache.set(
                QUEUE_BACKLOG_KEY,
                {
                    "status": "ok",
                    "pending": metrics["pending"],
                    "total": metrics["total"],
                    "deferred": metrics["deferred"],
                    "observed_at": now,
                },
                OBSERVATION_TTL_SECONDS,
            )
        else:
            _worker_cache.set(
                QUEUE_BACKLOG_KEY,
                {
                    "status": "unavailable",
                    "pending": None,
                    "total": None,
                    "deferred": None,
                    "observed_at": now,
                },
                OBSERVATION_TTL_SECONDS,
            )
    except Exception:
        # 관측 기록은 워커의 본 작업을 방해하지 않습니다.
        return


def record_schedule_result(schedule_name: str, outcome: Any, success: bool) -> None:
    """스케줄별 마지막 상태를 Redis 에, 실행 1건을 DB 에 기록합니다.

    Redis 기록은 기존 동작(TTL 7일)을 그대로 유지하고, 같은 호출에서
    `schedule_run_log` 에 한 행을 영구 보관합니다.
    """
    try:
        current = _worker_cache.get(SCHEDULE_STATUS_KEY)
        schedules = current if isinstance(current, dict) else {}
        schedules[schedule_name] = {
            "last_run_at": _now_iso(),
            "success": success,
        }
        _worker_cache.set(SCHEDULE_STATUS_KEY, schedules, OBSERVATION_TTL_SECONDS)
    except Exception:
        # 최근 상태 기록 실패가 영구 기록을 막지는 않습니다.
        logger.debug("스케줄 최근 상태 기록 실패 (무시됨): %s", schedule_name)
    _record_schedule_run(schedule_name, outcome, success)


def _trim_text(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    return str(value)[:limit]


def _record_schedule_run(schedule_name: str, outcome: Any, success: bool) -> None:
    """스케줄 실행 1건을 DB 에 남깁니다.

    기록 실패는 경고만 남기고 삼킵니다. 태스크 결과와 예외 전파는 바꾸지
    않습니다. 호출 자체가 `asyncio.to_thread` 안에서 일어나므로 INSERT 가
    이벤트 루프를 막지 않습니다.
    """
    timing = schedule_run_timing.get()
    finished_at = timing.finished_at if timing is not None else utcnow()
    status = outcome.get("status") if isinstance(outcome, dict) else None
    row = ScheduleRunLog(
        schedule_name=schedule_name,
        started_at=timing.started_at if timing is not None else finished_at,
        finished_at=finished_at,
        duration_ms=timing.duration_ms if timing is not None else None,
        success=success,
        status=_trim_text(status, 32),
        error_type=_trim_text(timing.error_type if timing is not None else None, 128),
        error_message=_trim_text(
            timing.error_message if timing is not None else None,
            SCHEDULE_ERROR_MESSAGE_LIMIT,
        ),
        worker_id=_worker_id,
    )
    try:
        session = SessionLocal()
        try:
            session.add(row)
            session.commit()
        finally:
            session.close()
    except Exception:
        logger.warning("스케줄 실행 이력 DB 기록 실패 (무시됨): %s", schedule_name, exc_info=True)


def record_schedule_success_with_times(
    schedule_name: str,
    *,
    started_at: datetime,
    finished_at: datetime,
    status: str = "success",
) -> None:
    """명시한 시작·종료 시각으로 성공 실행 1건을 DB 에 남깁니다.

    긴 태스크 안의 하위 작업(예: 검색 색인 동기화)처럼 태스크 전체와 다른
    구간을 성공 기록으로 남겨야 하는 경우에 씁니다. 기록 실패는 경고만 남기고
    삼킵니다.
    """
    duration_ms = max(0, int((finished_at - started_at).total_seconds() * 1000))
    row = ScheduleRunLog(
        schedule_name=schedule_name,
        started_at=started_at,
        finished_at=finished_at,
        duration_ms=duration_ms,
        success=True,
        status=_trim_text(status, 32),
        error_type=None,
        error_message=None,
        worker_id=_worker_id,
    )
    try:
        session = SessionLocal()
        try:
            session.add(row)
            session.commit()
        finally:
            session.close()
    except Exception:
        logger.warning("스케줄 실행 이력 DB 기록 실패 (무시됨): %s", schedule_name, exc_info=True)


def read_schedule_status() -> dict[str, Any]:
    """Redis 스케줄 상태를 읽습니다.

    조회 실패나 값 부재는 기록 없음으로 취급해 빈 dict 를 돌려줍니다. 모니터
    따라잡기 판정이 가벼운 읽기 전용이라 한 번 더 도는 편이 안전합니다.
    """
    try:
        current = _worker_cache.get(SCHEDULE_STATUS_KEY)
    except Exception:
        return {}
    return current if isinstance(current, dict) else {}


def start_schedule_run_marker(schedule_name: str, started_at: datetime) -> str | None:
    """스케줄 실행 시작 표식을 남깁니다. Redis 를 쓸 수 없으면 None 입니다."""
    client = _observation_redis_client()
    if client is None:
        return None
    try:
        return schedule_run_markers.register_schedule_run(
            client,
            schedule_name=schedule_name,
            started_at=started_at,
            worker_id=_worker_id,
            run_id=uuid.uuid4().hex,
        )
    except Exception:
        logger.debug("스케줄 실행 표식 기록 실패 (무시됨): %s", schedule_name)
        return None


def clear_schedule_run_marker(marker_key: str) -> None:
    """정상 종료한 스케줄 실행 표식을 지웁니다. 실패는 삼킵니다."""
    client = _observation_redis_client()
    if client is None:
        return
    try:
        schedule_run_markers.clear_schedule_run(client, marker_key)
    except Exception:
        logger.debug("스케줄 실행 표식 삭제 실패 (무시됨): %s", marker_key)


def claim_killed_schedule_runs() -> list[schedule_run_markers.ScheduleRunMarker]:
    """주인 worker 가 사라진 스케줄 실행 표식을 원자적으로 선점합니다.

    Redis 를 쓸 수 없거나 상태를 알 수 없으면 아무것도 실패로 처리하지
    않습니다.
    """
    client = _observation_redis_client()
    if client is None:
        return []
    try:
        return schedule_run_markers.find_and_claim_killed_runs(
            client,
            exclude_worker_id=_worker_id,
        )
    except Exception:
        logger.warning("죽은 스케줄 실행 표식 탐지 실패 (무시됨)", exc_info=True)
        return []


def _schedule_run_already_recorded(marker: schedule_run_markers.ScheduleRunMarker) -> bool:
    """같은 실행의 schedule_run_log 행이 이미 있는지 확인합니다.

    MySQL DATETIME 은 초 단위로 반올림되므로 시작 시각 차이 1초 이내를 같은
    실행으로 봅니다. 조회에 실패하면 확인하지 못한 것으로 보고 기록과 알림을
    진행합니다.
    """
    started_at = marker.started_at
    window_start = started_at - timedelta(seconds=1)
    window_end = started_at + timedelta(seconds=1)
    try:
        session = SessionLocal()
        try:
            stmt = (
                select(ScheduleRunLog.id)
                .where(
                    ScheduleRunLog.schedule_name == marker.schedule_name,
                    ScheduleRunLog.worker_id == marker.worker_id,
                    ScheduleRunLog.started_at >= window_start,
                    ScheduleRunLog.started_at <= window_end,
                )
                .limit(1)
            )
            return session.scalar(stmt) is not None
        finally:
            session.close()
    except Exception:
        logger.warning(
            "기존 스케줄 실행 기록 조회 실패 (기록과 알림 진행): %s",
            marker.schedule_name,
            exc_info=True,
        )
        return False


def _record_killed_schedule_run(marker: schedule_run_markers.ScheduleRunMarker) -> None:
    """강제 종료로 판정한 실행 1건을 실패 행으로 남깁니다."""
    finished_at = utcnow()
    duration_ms = max(0, int((finished_at - marker.started_at).total_seconds() * 1000))
    row = ScheduleRunLog(
        schedule_name=marker.schedule_name,
        started_at=marker.started_at,
        finished_at=finished_at,
        duration_ms=duration_ms,
        success=False,
        status="killed",
        error_type="WorkerKilled",
        error_message="worker 강제 종료로 실행 완료를 확인하지 못했습니다",
        worker_id=marker.worker_id,
    )
    try:
        session = SessionLocal()
        try:
            session.add(row)
            session.commit()
        finally:
            session.close()
    except Exception:
        logger.warning(
            "강제 종료 스케줄 실행 이력 DB 기록 실패 (무시됨): %s",
            marker.schedule_name,
            exc_info=True,
        )


async def _notify_killed_schedule_run(marker: schedule_run_markers.ScheduleRunMarker) -> None:
    await notifier.notify_task_failure(
        marker.schedule_name,
        "worker 강제 종료로 실행이 실패 처리되었습니다 (status=killed)",
        detail=(f"시작 시각: {marker.started_at.isoformat()} / worker: {marker.worker_id}"),
    )


async def detect_and_recover_killed_schedule_runs() -> None:
    """강제 종료로 남은 스케줄 실행 표식을 찾아 기록하고 알림을 보냅니다."""
    try:
        claimed = await asyncio.to_thread(claim_killed_schedule_runs)
    except Exception:
        logger.warning("죽은 스케줄 실행 탐지 실패 (무시됨)", exc_info=True)
        return
    for marker in claimed:
        try:
            already_recorded = await asyncio.to_thread(_schedule_run_already_recorded, marker)
        except Exception:
            already_recorded = False
        if already_recorded:
            logger.info(
                "이미 기록된 스케줄 실행 표식이라 강제 종료 처리를 건너뜁니다: %s",
                marker.schedule_name,
            )
            continue
        try:
            await asyncio.to_thread(_record_killed_schedule_run, marker)
        except Exception:
            logger.warning(
                "강제 종료 스케줄 실행 기록 실패 (무시됨): %s",
                marker.schedule_name,
                exc_info=True,
            )
        try:
            await _notify_killed_schedule_run(marker)
        except Exception:
            logger.warning(
                "강제 종료 스케줄 실행 알림 실패 (무시됨): %s",
                marker.schedule_name,
                exc_info=True,
            )


async def _heartbeat_loop(key: str = WORKER_HEARTBEAT_KEY) -> None:
    # 관측 기록은 동기 Redis 왕복을 포함하므로 이벤트 루프 밖 스레드에서 실행합니다.
    while True:
        await asyncio.to_thread(record_worker_heartbeat, key)
        try:
            await detect_and_recover_killed_schedule_runs()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("죽은 스케줄 실행 탐지 주기 실행 실패 (무시됨)", exc_info=True)
        await asyncio.sleep(settings.WORKER_HEARTBEAT_INTERVAL_SECONDS)


def _record_catchup_enqueue_failure(error: str) -> None:
    """큐 적재 실패를 원장에 남기되, 기록 실패가 워커를 죽이지 않게 합니다."""
    try:
        from src.tasks.scheduled_tasks import build_catchup_ledger, record_catchup_attempt

        record_catchup_attempt(
            ledger=build_catchup_ledger(
                status="failed",
                reason="enqueue_failed",
                failed=[{"name": "schedule_catchup", "error": error}],
            ),
            apply_cooldown=False,
        )
    except Exception:
        logger.debug("따라잡기 원장 기록 실패 (무시됨)")


async def _enqueue_startup_catchup(ctx: dict[str, Any]) -> None:
    """따라잡기를 Arq 큐에 넣어 max_jobs 상한 안에서 실행되게 합니다."""
    redis = ctx.get("redis")
    enqueue_job = getattr(redis, "enqueue_job", None)
    if redis is None or enqueue_job is None:
        message = "Arq redis 연결이 없어 따라잡기를 큐에 넣을 수 없습니다."
        logger.error(message)
        _record_catchup_enqueue_failure(message)
        return

    job = await enqueue_job(
        SCHEDULE_CATCHUP_JOB_NAME,
        _job_id=SCHEDULE_CATCHUP_JOB_ID,
    )
    if job is None:
        logger.info("스케줄 따라잡기 작업이 이미 큐에 있거나 결과가 남아 중복 등록을 건너뜁니다.")


async def _run_catchup_background(ctx: dict[str, Any]) -> None:
    """따라잡기 큐 적재를 백그라운드에서 수행하며 예외를 격리합니다.

    실제 수집은 Arq 정규 잡으로 돌아가 max_jobs 에 포함됩니다. 기동 경로에서
    run_schedule_catchup_task 를 직접 await 하지 않습니다.
    """
    catchup_ctx = dict(ctx)
    catchup_ctx["is_background_catchup"] = True
    try:
        await _enqueue_startup_catchup(catchup_ctx)
    except asyncio.CancelledError:
        logger.info("스케줄 따라잡기 백그라운드 태스크 정상 종료 (워커 셧다운)")
        raise
    except Exception as exc:
        # 따라잡기 실패가 워커 프로세스를 종료시켜서는 안 됩니다.
        logger.exception("스케줄 따라잡기 백그라운드 태스크 실행 중 예외 발생")
        _record_catchup_enqueue_failure(summarize_error(exc))


async def _on_startup(ctx: dict[str, Any]) -> None:
    configure_logging()
    if settings.OTEL_ENABLED:
        from src.app.core.db import engine

        setup_observability(engine=engine)
    await asyncio.to_thread(record_worker_heartbeat)
    ctx["worker_heartbeat_task"] = asyncio.create_task(_heartbeat_loop())
    try:
        await detect_and_recover_killed_schedule_runs()
    except Exception:
        logger.warning(
            "죽은 스케줄 실행 복구 실패 (워커 기동은 계속 진행)",
            exc_info=True,
        )
    try:
        await asyncio.to_thread(run_worker_startup_cleanup, SessionLocal)
    except Exception:
        logger.warning(
            "오래된 자동화 실행 정리 실패 (워커 기동은 계속 진행)",
            exc_info=True,
        )
    if settings.AUTOMATION_SCHEDULE_CATCHUP_ENABLED:
        ctx["schedule_catchup_task"] = asyncio.create_task(_run_catchup_background(ctx))


async def _on_shutdown(ctx: dict[str, Any]) -> None:
    ctx["worker_shutting_down"] = True
    heartbeat_task = ctx.pop("worker_heartbeat_task", None)
    if heartbeat_task is not None:
        heartbeat_task.cancel()
        await asyncio.gather(heartbeat_task, return_exceptions=True)

    catchup_task = ctx.pop("schedule_catchup_task", None)
    if catchup_task is not None and not catchup_task.done():
        catchup_task.cancel("worker_shutdown")
        await asyncio.gather(catchup_task, return_exceptions=True)


def _rag_stats_warm_cron_jobs() -> list[Any]:
    """챗봇 배경 작업이 켜진 경우에만 RAG 통계 예열 크론을 등록합니다."""
    if not settings.CHATBOT_BACKGROUND_ENABLED:
        return []
    return [
        cron(
            cast(Any, warm_rag_region_stats_task),
            hour=RAG_STATS_WARM_HOUR,
            minute=RAG_STATS_WARM_MINUTE,
            run_at_startup=False,
            timeout=RAG_STATS_WARM_JOB_TIMEOUT_SECONDS,
        )
    ]


class WorkerSettings:
    functions = [
        preflight_check_task,
        collect_bids_task,
        update_kb_task,
        validate_model_task,
        refresh_data_task,
        manual_full_task,
        manual_retrain_task,
        run_retrain_pipeline_task,
        development_data_refresh_task,
        drift_monitor_task,
        drift_retrain_task,
        judge_drift_monitor_task,
        ml_auto_promotion_task,
        core4_floor_retrain_task,
        core4_floor_coverage_monitor_task,
        core4_prospective_predict_task,
        core4_prospective_score_task,
        run_schedule_catchup_task,
        run_weekly_retrain_catchup_task,
        run_drift_monitor_catchup_task,
        run_result_coverage_catchup_task,
        rebuild_dataset_summary_task,
        refresh_institution_catalog_task,
        collect_demand_institutions_task,
        result_coverage_monitor_task,
        warm_bid_preference_task,
        warm_home_summary_task,
        compare_stats_snapshot_warm_task,
        warm_rag_region_stats_task,
        intraday_collect_task,
        judge_daily_task,
        collect_and_analyze_notice,
        analyze_stored_notice,
    ]
    # 원본 Harness 야간 트리거와 Airflow 주간 재학습 DAG 를 같은 시각으로 이식했습니다.
    # 워커가 여러 대여도 arq 는 크론을 한 번만 실행합니다.
    # 수집·색인과 전체 검증은 아래 job_timeout(30분)을 넘길 수 있어 개별 지정합니다.
    cron_jobs = [
        cron(
            cast(Any, development_data_refresh_task),
            hour=2,
            minute=0,
            run_at_startup=False,
            timeout=10800,
        ),
        cron(
            cast(Any, nightly_schedule_task), hour=2, minute=0, run_at_startup=False, timeout=10800
        ),
        cron(
            cast(Any, weekly_retrain_task),
            weekday="mon",
            hour=3,
            minute=0,
            run_at_startup=False,
            timeout=WEEKLY_RETRAIN_JOB_TIMEOUT_SECONDS,
        ),
        cron(
            cast(Any, drift_monitor_task),
            hour=4,
            minute=0,
            run_at_startup=False,
            timeout=DRIFT_MONITOR_JOB_TIMEOUT_SECONDS,
        ),
        cron(
            cast(Any, judge_drift_monitor_task),
            weekday=JUDGE_DRIFT_WEEKDAY,
            hour=JUDGE_DRIFT_HOUR,
            minute=JUDGE_DRIFT_MINUTE,
            run_at_startup=False,
            timeout=JUDGE_DRIFT_JOB_TIMEOUT_SECONDS,
        ),
        # 코파일럿 이용 이벤트 보존 삭제(설계서 6.1, 결정 D2-1: 13개월). 월 1회,
        # 매월 1일 04:10 KST 에 돌려 위 04:00 드리프트와 시각이 겹치지 않게 합니다.
        cron(
            cast(Any, copilot_events_purge_task),
            day=COPILOT_EVENTS_PURGE_DAY,
            hour=COPILOT_EVENTS_PURGE_HOUR,
            minute=COPILOT_EVENTS_PURGE_MINUTE,
            run_at_startup=False,
            timeout=COPILOT_EVENTS_PURGE_JOB_TIMEOUT_SECONDS,
        ),
        # 3단계 첨부 원본 90일 보존 정리(설계서 7.1, 결정 D3-3). 주 1회
        # 일요일 04:40 KST 로, 매일 04:00 드리프트 감시와 겹치지 않습니다.
        cron(
            cast(Any, attachment_purge_task),
            weekday=COPILOT_ATTACHMENT_PURGE_DAY,
            hour=COPILOT_ATTACHMENT_PURGE_HOUR,
            minute=COPILOT_ATTACHMENT_PURGE_MINUTE,
            run_at_startup=False,
            timeout=COPILOT_ATTACHMENT_PURGE_JOB_TIMEOUT_SECONDS,
        ),
        # 개찰 완료 지 28일 지난 주의 대형 낙찰결과 매칭률 감시. 재학습 크론 뒤인
        # 월요일 05:00 에 돌려 최신 수집 반영분을 본다.
        cron(
            cast(Any, result_coverage_monitor_task),
            weekday="mon",
            hour=5,
            minute=0,
            run_at_startup=False,
            timeout=RESULT_COVERAGE_JOB_TIMEOUT_SECONDS,
        ),
        # 4단계 부정당 제재 일일 수집(설계서 8.2). 만료·해제 건을 API 가
        # 돌려주지 않으므로 하루 한 번 응답을 누적해 이력을 남깁니다.
        # 월요일 05:00 낙찰결과 커버리지, 06:00 용역 예비가격과 겹치지 않습니다.
        cron(
            cast(Any, sanction_sync_task),
            hour=SANCTION_SYNC_HOUR,
            minute=SANCTION_SYNC_MINUTE,
            run_at_startup=False,
            timeout=SANCTION_SYNC_JOB_TIMEOUT_SECONDS,
        ),
        # 4단계 낙찰 실적 자동 산출(설계서 8.3). 사업자번호를 등록한 회원의
        # 2025-01-01 이후 낙찰을 하루 한 번 다시 집계합니다. 03:00 주간
        # 재학습과 04:00 드리프트 감시 사이의 빈 시각입니다.
        cron(
            cast(Any, win_records_refresh_task),
            hour=WIN_RECORDS_REFRESH_HOUR,
            minute=WIN_RECORDS_REFRESH_MINUTE,
            run_at_startup=False,
            timeout=WIN_RECORDS_REFRESH_JOB_TIMEOUT_SECONDS,
        ),
        # ML 자동 승격 엔진을 매일 한 번 실행합니다. 기본값은 꺼짐이며,
        # 꺼져 있으면 작업 안에서 판정·파일 쓰기 없이 건너뜁니다.
        cron(
            cast(Any, ml_auto_promotion_task),
            hour=ML_AUTO_PROMOTION_HOUR,
            minute=ML_AUTO_PROMOTION_MINUTE,
            run_at_startup=False,
            timeout=ML_AUTO_PROMOTION_JOB_TIMEOUT_SECONDS,
        ),
        # 코어4 하한율 초과분 모델 정기 재학습·자동 교체. 매일 00:30 KST 에
        # 대기 후보를 확인하고, 7일 주기가 되면 새 후보를 학습합니다. 02:00
        # 데이터 최신화, 03:00 주간 재학습, 04:00 드리프트, 05:30 자동 승격과
        # 시각이 겹치지 않으며 꺼져 있으면 작업 안에서 판정 없이 건너뜁니다.
        cron(
            cast(Any, core4_floor_retrain_task),
            hour=CORE4_FLOOR_RETRAIN_HOUR,
            minute=CORE4_FLOOR_RETRAIN_MINUTE,
            run_at_startup=False,
            timeout=CORE4_FLOOR_RETRAIN_JOB_TIMEOUT_SECONDS,
        ),
        # 4개 업종 하한율 모델(servc_core4_floor_v1) 예측 구간 적중률 일일 감시.
        # 05:30 자동 승격 뒤 KST 05:37 에 돌며, 매시 5분·5분 배수·10분 배수·매시 23분과
        # 겹치지 않는 분을 골랐습니다.
        cron(
            cast(Any, core4_floor_coverage_monitor_task),
            hour=CORE4_FLOOR_COVERAGE_MONITOR_HOUR,
            minute=CORE4_FLOOR_COVERAGE_MONITOR_MINUTE,
            run_at_startup=False,
            timeout=CORE4_FLOOR_COVERAGE_MONITOR_JOB_TIMEOUT_SECONDS,
        ),
        # 4개 업종 학습 범위 비교: 07:00 수집 뒤 매일 07:17 에 개찰 전 예측을
        # 별도 프로세스로 저장하고, 07:47 에 개찰 결과가 생긴 기록을 채점합니다.
        # 매시 5분·5분 배수·10분 배수·매시 23분과 겹치지 않는 분입니다.
        cron(
            cast(Any, core4_prospective_predict_task),
            hour=CORE4_PROSPECTIVE_PREDICTION_HOUR,
            minute=CORE4_PROSPECTIVE_PREDICTION_MINUTE,
            run_at_startup=False,
            timeout=CORE4_PROSPECTIVE_JOB_TIMEOUT_SECONDS,
        ),
        cron(
            cast(Any, core4_prospective_score_task),
            hour=CORE4_PROSPECTIVE_SCORING_HOUR,
            minute=CORE4_PROSPECTIVE_SCORING_MINUTE,
            run_at_startup=False,
            timeout=CORE4_PROSPECTIVE_JOB_TIMEOUT_SECONDS,
        ),
        # RAG 기관명 해석 목록. 매시 덮어써 요청 경로의 콜드 목록 생성을 없앱니다.
        cron(
            cast(Any, refresh_institution_catalog_task),
            minute=5,
            run_at_startup=False,
            timeout=3600,
        ),
        cron(
            cast(Any, collect_demand_institutions_task),
            hour=1,
            minute=30,
            run_at_startup=False,
            timeout=10800,
        ),
        # 신규 용역 공고 예비가격 일일 증분. 야간 수집(02:00) 뒤에 돌려 당일
        # 적재분을 본다. 과거 소급은 하지 않고 최근 개찰분만 단건 조회한다.
        cron(
            cast(Any, prearng_daily_task),
            hour=PREARNG_DAILY_HOUR,
            minute=PREARNG_DAILY_MINUTE,
            run_at_startup=False,
            timeout=PREARNG_DAILY_JOB_TIMEOUT_SECONDS,
        ),
        # 용역 기초금액·예비가격 범위 정기 수집. 매시 1회 최근 2일과 하루 1회 최근 7일을
        # 나라장터 등록일시 기준으로 다시 받습니다. UTC 크론에서 매시 10분 증분 수집,
        # 5분 배수 예열, 판정·야간 수집과 겹치지 않는 분으로 둡니다.
        cron(
            cast(Any, basis_amount_hourly_task),
            minute=BASIS_AMOUNT_HOURLY_CRON_MINUTE,
            run_at_startup=False,
            timeout=BASIS_AMOUNT_HOURLY_JOB_TIMEOUT_SECONDS,
        ),
        cron(
            cast(Any, basis_amount_daily_task),
            hour=BASIS_AMOUNT_DAILY_CRON_HOUR,
            minute=BASIS_AMOUNT_DAILY_CRON_MINUTE,
            run_at_startup=False,
            timeout=BASIS_AMOUNT_DAILY_JOB_TIMEOUT_SECONDS,
        ),
        # 메인 화면 365일·입찰 중 건수 캐시 예열. 요청 경로에서 대형 집계를
        # 돌리지 않게 10분마다 미리 채우고, 기동 직후에도 한 번 채웁니다.
        cron(
            cast(Any, warm_home_summary_task),
            minute=HOME_SUMMARY_WARM_MINUTES,
            run_at_startup=True,
            timeout=HOME_SUMMARY_WARM_JOB_TIMEOUT_SECONDS,
        ),
        # 비교 통계 스냅숏 보충. 요청 경로는 스냅숏이 없거나 낡으면 pending 으로
        # 즉시 답하므로, 5분마다 빠진 스냅숏만 채워 pending 구간을 줄입니다.
        cron(
            cast(Any, compare_stats_snapshot_warm_task),
            minute=COMPARE_STATS_WARM_MINUTES,
            run_at_startup=False,
            timeout=COMPARE_STATS_WARM_JOB_TIMEOUT_SECONDS,
        ),
        # 시·도 용역 통계 RAG 캐시 예열. 캐시가 비면 첫 질문이 1분을 넘기므로
        # 수집 뒤 훅과 함께 이른 아침 한 번 더 채웁니다. 챗봇 배경 작업이 꺼져
        # 있으면 등록하지 않습니다.
        *_rag_stats_warm_cron_jobs(),
        # 낮 시간 증분 수집. 야간 수집(02:00)까지 기다리지 않고 그날 공고를 웹에
        # 노출하기 위해 평일 07~20시 매시 10분, 주말 12:10 에 오늘(KST) 공고만
        # 수집합니다. 무거운 작업이 도는 중이면 대기하지 않고 건너뜁니다.
        cron(
            cast(Any, intraday_collect_task),
            weekday={0, 1, 2, 3, 4},
            hour=set(range(7, 21)),
            minute=10,
            run_at_startup=False,
            timeout=INTRADAY_COLLECT_JOB_TIMEOUT_SECONDS,
        ),
        cron(
            cast(Any, intraday_collect_task),
            weekday={5, 6},
            hour=12,
            minute=10,
            run_at_startup=False,
            timeout=INTRADAY_COLLECT_JOB_TIMEOUT_SECONDS,
        ),
    ]
    # 4개 업종 새 공고 일일 판정 고리. 수집 뒤 공고가 쌓이면 판정까지 자동으로
    # 이어지도록 KST 03:30·21:40 두 번 돕니다(JUDGE_DAILY_CRON_KST 는 KST 값).
    # 낮 증분 수집 뒤 미판정 후보가 있으면 intraday_collect_task 가 같은 잡을
    # Arq 큐에 한 번 더 넣으며, 중복 실행은 judge_daily_task 의 claim 잠금이 막습니다.
    # 첨부를 외부에서 내려받아 30분을 넘길 수 있어 타임아웃을 따로 줍니다.
    for _hour, _minute in JUDGE_DAILY_CRON_KST:
        cron_jobs.append(
            cron(
                cast(Any, judge_daily_task),
                hour=_hour,
                minute=_minute,
                run_at_startup=False,
                timeout=JUDGE_DAILY_JOB_TIMEOUT_SECONDS,
            )
        )
    # 입찰 중 공고 독소조항 사전 분석. 첨부를 한 건씩 내려받아 분석합니다.
    for _hour, _minute in COPILOT_RISK_PREANALYZE_CRON_KST:
        cron_jobs.append(
            cron(
                cast(Any, copilot_risk_preanalyze_task),
                hour=_hour,
                minute=_minute,
                run_at_startup=False,
                timeout=COPILOT_RISK_PREANALYZE_JOB_TIMEOUT_SECONDS,
            )
        )
    # 첨부 원문을 외부에서 내려받는 크론이라 플래그가 켜질 때만 등록합니다.
    if settings.BAND_REGIME_SCHEDULE_ENABLED:
        cron_jobs.append(
            cron(
                cast(Any, band_regime_daily_task),
                hour=BAND_REGIME_DAILY_HOUR,
                minute=BAND_REGIME_DAILY_MINUTE,
                run_at_startup=False,
                timeout=BAND_REGIME_DAILY_JOB_TIMEOUT_SECONDS,
            )
        )
    redis_settings = RedisSettings.from_dsn(settings.REDIS_URL)
    # 무거운 태스크 동시 실행 제한 정책:
    # 1. max_jobs = 4 유지:
    #    가벼운 태스크(preflight, validate 등)의 동시 처리량을 유지하기 위해
    #    워커 전체 max_jobs 를 1 로 축소하지 않고 4 로 유지합니다.
    # 2. 무거운 태스크 단일 실행 잠금 (Heavy Task Single Execution Lock):
    #    update_kb_task, collect_bids_task, manual_full_task 등 DB 전량 또는 KB 전량을 다루는
    #    무거운 태스크들은 heavy_task_guard 를 통해 단 1개만 실행되도록 상호 배제(동시성=1)합니다.
    # 3. 재시도 보존 (No Retry Burn):
    #    재시도 큐에서 태스크가 한꺼번에 되살아나도 순차 실행되어 메모리 폭주(OOM)를 방지하며,
    #    arq Retry(defer) 예외를 사용하지 않아 job_try 카운트 소진(5회 초과 실패)을 방어합니다.
    # 4. 기각된 대안:
    #    - max_jobs = 1 축소: 가벼운 태스크까지 직렬화되어 처리량 저하 (기각)
    #    - 태스크별 개별 세마포어: 서로 다른 무거운 작업 동시 실행 시 메모리 합산 폭주 (기각)
    #    - 재시도 작업 조용한 버림: 작업 유실 및 파이프라인 일관성 훼손 (기각)
    #    - Arq Retry deferral: 재시도 한도(max_tries=5) 조기 소진으로 작업 소멸 유발 (기각)
    max_jobs = 4
    job_timeout = 1800
    keep_result = 3600
    # 원본은 Harness abort API 로 실행 중인 파이프라인을 죽였습니다. 이식본에서
    # 같은 동작을 하려면 워커가 abort 신호를 받아들여야 합니다.
    allow_abort_jobs = True
    on_startup = _on_startup
    on_shutdown = _on_shutdown
    on_job_start = arq_on_job_start
    on_job_end = arq_on_job_end


BACKUP_QUEUE_NAME = "arq:queue:backup"


async def _on_backup_startup(ctx: dict[str, Any]) -> None:
    configure_logging()
    if settings.OTEL_ENABLED:
        from src.app.core.db import engine

        setup_observability(engine=engine)
    await asyncio.to_thread(record_worker_heartbeat, BACKUP_WORKER_HEARTBEAT_KEY)
    ctx["worker_heartbeat_task"] = asyncio.create_task(_heartbeat_loop(BACKUP_WORKER_HEARTBEAT_KEY))
    try:
        await detect_and_recover_killed_schedule_runs()
    except Exception:
        logger.warning(
            "죽은 스케줄 실행 복구 실패 (백업 워커 기동은 계속 진행)",
            exc_info=True,
        )


async def _on_backup_shutdown(ctx: dict[str, Any]) -> None:
    ctx["worker_shutting_down"] = True
    heartbeat_task = ctx.pop("worker_heartbeat_task", None)
    if heartbeat_task is not None:
        heartbeat_task.cancel()
        await asyncio.gather(heartbeat_task, return_exceptions=True)


class BackupWorkerSettings:
    """백업 전용 Arq 워커 설정입니다.

    수집·재학습 등 일반 작업과 격리된 전용 큐(arq:queue:backup)를 소비하며,
    functions 와 cron_jobs 에 백업 작업만 등록합니다.
    """

    functions = [
        backup_schedule_task,
    ]
    cron_jobs = [
        cron(
            cast(Any, backup_schedule_task),
            hour=3,
            minute=0,
            run_at_startup=False,
            timeout=10800,
        ),
    ]
    queue_name = BACKUP_QUEUE_NAME
    redis_settings = RedisSettings.from_dsn(settings.REDIS_URL)
    max_jobs = 4
    job_timeout = 1800
    keep_result = 3600
    allow_abort_jobs = True
    on_startup = _on_backup_startup
    on_shutdown = _on_backup_shutdown
    on_job_start = arq_on_job_start
    on_job_end = arq_on_job_end


def is_task_traced(fn: Any) -> bool:
    """태스크 함수가 trace_worker_task 로 계측되었는지 확인합니다."""
    target = getattr(fn, "coroutine", fn)
    return getattr(target, "__traced_worker_task__", False) is True


def get_all_worker_tasks() -> list[Any]:
    """WorkerSettings 에 등록된 모든 고유 태스크 함수(일반 + 크론)를 반환합니다."""
    seen = set()
    tasks = []
    all_raw = list(WorkerSettings.functions)
    for c in WorkerSettings.cron_jobs:
        all_raw.append(c)
    for item in all_raw:
        target = getattr(item, "coroutine", item)
        if target not in seen:
            seen.add(target)
            tasks.append(target)
    return tasks


def ensure_all_worker_tasks_traced() -> None:
    """새 태스크 등록 시 배선 누락을 방어하기 위해 WorkerSettings 와 BackupWorkerSettings 의 계측을 보장합니다."""
    new_functions = []
    for fn in WorkerSettings.functions:
        target = getattr(fn, "coroutine", fn)
        if not is_task_traced(target):
            wrapped = traced_worker_task(target)
            new_functions.append(wrapped)
        else:
            new_functions.append(fn)
    WorkerSettings.functions = new_functions

    new_backup_functions = []
    for fn in BackupWorkerSettings.functions:
        target = getattr(fn, "coroutine", fn)
        if not is_task_traced(target):
            wrapped = traced_worker_task(target)
            new_backup_functions.append(wrapped)
        else:
            new_backup_functions.append(fn)
    BackupWorkerSettings.functions = new_backup_functions


CATCHUP_JOB_TIMEOUTS: dict[str, int] = {
    SCHEDULE_CATCHUP_JOB_NAME: SCHEDULE_CATCHUP_JOB_TIMEOUT_SECONDS,
    WEEKLY_RETRAIN_CATCHUP_JOB_NAME: SCHEDULE_CATCHUP_JOB_TIMEOUT_SECONDS,
    DRIFT_MONITOR_CATCHUP_JOB_NAME: MONITOR_CATCHUP_JOB_TIMEOUT_SECONDS,
    RESULT_COVERAGE_CATCHUP_JOB_NAME: MONITOR_CATCHUP_JOB_TIMEOUT_SECONDS,
}


def _apply_catchup_job_timeout(functions: list[Any]) -> list[Any]:
    """따라잡기 잡은 야간 크론과 같은 3시간 제한을 쓰되 함수 목록의 __name__ 은 유지합니다."""
    updated: list[Any] = []
    for fn in functions:
        target = getattr(fn, "coroutine", fn)
        fn_name = getattr(target, "__name__", "")
        timeout = CATCHUP_JOB_TIMEOUTS.get(fn_name)
        if timeout is None or getattr(fn, "timeout_s", None) is not None:
            updated.append(fn)
            continue
        wrapped = arq_func(target, name=fn_name, timeout=timeout)
        cast(Any, wrapped).__name__ = fn_name
        updated.append(wrapped)
    return updated


FUNCTION_JOB_TIMEOUTS: dict[str, int] = {
    JUDGE_DAILY_JOB_NAME: JUDGE_DAILY_JOB_TIMEOUT_SECONDS,
    RAG_STATS_WARM_JOB_NAME: RAG_STATS_WARM_JOB_TIMEOUT_SECONDS,
    "core4_floor_retrain_task": CORE4_FLOOR_RETRAIN_JOB_TIMEOUT_SECONDS,
    CORE4_PROSPECTIVE_PREDICT_TASK_NAME: CORE4_PROSPECTIVE_JOB_TIMEOUT_SECONDS,
    CORE4_PROSPECTIVE_SCORE_TASK_NAME: CORE4_PROSPECTIVE_JOB_TIMEOUT_SECONDS,
}


class _TimeoutFunction(ArqFunction):
    """원본 코루틴 함수와 멤버십 비교도 유지하는 타임아웃 래퍼입니다."""

    def __eq__(self, other: object) -> bool:
        return other is self.coroutine or super().__eq__(other)


def _apply_function_job_timeout(functions: list[Any]) -> list[Any]:
    """큐에 직접 넣는 잡도 크론과 같은 타임아웃으로 실행되게 함수 등록을 감쌉니다."""
    updated: list[Any] = []
    for fn in functions:
        target = getattr(fn, "coroutine", fn)
        fn_name = getattr(target, "__name__", "")
        timeout = FUNCTION_JOB_TIMEOUTS.get(fn_name)
        if timeout is None or getattr(fn, "timeout_s", None) is not None:
            updated.append(fn)
            continue
        wrapped = arq_func(target, name=fn_name, timeout=timeout)
        wrapped.__class__ = _TimeoutFunction
        cast(Any, wrapped).__name__ = fn_name
        updated.append(wrapped)
    return updated


HEAVY_JOB_TIMEOUT_SECONDS = 10800  # 3시간 (야간 크론 및 따라잡기와 동일한 넉넉한 상한)


def _apply_heavy_task_settings(functions: list[Any]) -> list[Any]:
    """무거운 태스크는 큐 대기 시간과 실행 시간을 고려해 3시간 타임아웃을 적용합니다."""
    updated: list[Any] = []
    for fn in functions:
        target = getattr(fn, "coroutine", fn)
        fn_name = getattr(target, "__name__", "")
        if fn_name not in HEAVY_TASK_NAMES:
            updated.append(fn)
            continue
        if getattr(fn, "timeout_s", None) is not None:
            updated.append(fn)
            continue
        wrapped = arq_func(
            target,
            name=fn_name,
            timeout=HEAVY_JOB_TIMEOUT_SECONDS,
        )
        cast(Any, wrapped).__name__ = fn_name
        updated.append(wrapped)
    return updated


ensure_all_worker_tasks_traced()
WorkerSettings.functions = _apply_catchup_job_timeout(WorkerSettings.functions)
WorkerSettings.functions = _apply_function_job_timeout(WorkerSettings.functions)
WorkerSettings.functions = _apply_heavy_task_settings(WorkerSettings.functions)
