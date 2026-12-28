"""
src/tasks/scheduled_tasks.py

정기 실행 태스크. 원본의 두 스케줄을 Arq 크론으로 이식합니다.

| 원본 | 주기 | 이식본 |
| --- | --- | --- |
| 개발 데이터 최신화 | 매일 02:00 | `development_data_refresh_task` |
| Harness `BIDBOX_Personal_Nightly_Schedule` | 매일 02:00 | `nightly_schedule_task` |
| Airflow `narabid_weekly_retrain` | 매주 월요일 03:00 | `weekly_retrain_task` |

두 스케줄 모두 원본과 같은 시각을 유지하며, 환경 변수로 개별적으로 끌 수 있습니다.
개발 장비에서 새벽에 수집이 도는 것을 막기 위한 장치입니다.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import shutil
import sys
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from enum import StrEnum
from functools import wraps
from pathlib import Path
from typing import Any, Literal, cast

import pandas as pd
from sqlalchemy import case, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from scripts.backup_recovery_core import DEFAULT_SNAPSHOTS_DIR
from src.app.core import config as app_config
from src.app.core.cache import RedisConnection
from src.app.core.config import settings
from src.app.core.db import SessionLocal
from src.app.core.observability import traced_worker_task
from src.app.core.timeutil import kst_now, kst_today, utcnow
from src.app.models.bids import BidAnnouncement
from src.app.models.business import G2BSanction
from src.app.models.chatbot import PipelineExecution
from src.app.models.prearng_prices import BidPrearngPrice
from src.app.models.predictions import RetrainLog
from src.app.models.schedule_run_log import ScheduleRunLog
from src.app.services.api_collector import (
    RangeCollectionError,
    api_call_counter,
    is_prearng_notice_empty,
    mask_credentials,
    stream_servc_prearng_by_notices,
)
from src.app.services.automation_orchestrator import STATUS_RUNNING
from src.app.services.bid_preferences import warm_stored_bid_preference
from src.app.services.bid_queries import industry_code_match_clause
from src.app.services.collector_service import _bulk_insert, collect_bids
from src.app.services.home_summary import warm_home_summary_cache
from src.app.services.judge.drift import mark_alert_sent, run_judge_drift_monitor
from src.app.services.prearng_dminstt_link import link_prearng_dminstt
from src.app.services.sajeong_rate_stats import rebuild_institution_sajeong_rate_stats
from src.app.services.win_interval_stats import rebuild_win_interval_stats
from src.ml.dataset import build_training_dataset
from src.ml.drift_verdict import DRIFT_EVALUATION_WINDOW_DAYS
from src.ml.features import (
    apply_categorical_dtypes,
    build_feature_frame,
    collect_category_levels,
)
from src.ml.institution_history import attach_institution_history
from src.ml.model_registry import CATEGORY_DEFAULT_MODELS
from src.ml.monitoring import (
    apply_drift_persistence,
    check_dataset_drift,
    load_baseline_distributions,
)
from src.ml.repeat_history import attach_repeat_history
from src.ml.training_config import CATEGORY_MODEL_NAMES
from src.tasks.automation_tasks import run_automation_pipeline
from src.tasks.error_payload import safe_error, summarize_error
from src.tasks.notifier import (
    notify,
    notify_collection_gap,
    notify_drift_detected,
    notify_followup_failures,
    notify_schedule_catchup_failure,
    notify_task_failure,
)
from src.tasks.retrain_task import (
    DRIFT_RETRAIN_MAX_RETRIES,
    DRIFT_RETRAIN_RETRY_DELAY_SECONDS,
    MEMORY_REASON_LOW,
    TRAINED_RETRAIN_STATUSES,
    run_retrain_pipeline_task,
)

logger = logging.getLogger(__name__)

# 원본 run_local_automation_bundle 의 기본 source 라벨과 동일하게 맞춥니다.
SCHEDULER_SOURCE = "local_scheduler"

# 수집 실행 공백 알림 임계(시간). 3일 이상 수집이 멈추면 사람에게 닿아야 합니다.
COLLECTION_GAP_ALERT_HOURS = 72

# 코파일럿 이용 이벤트 보존 삭제(설계서 6.1, 결정 D2-1: 13개월).
# 매월 1일 04:10 KST 에 돌려 같은 날 02:00 수집·03:00 재학습·04:00 드리프트와
# 시각이 겹치지 않게 합니다.
COPILOT_EVENTS_PURGE_DAY = 1
COPILOT_EVENTS_PURGE_HOUR = 4
COPILOT_EVENTS_PURGE_MINUTE = 10
# 기본 job_timeout(1800초)보다 길어야 한다는 기존 크론 계약을 따릅니다. 배치가
# 많아도 한 번에 오래 잡지 않도록 상한은 1시간입니다.
COPILOT_EVENTS_PURGE_JOB_TIMEOUT_SECONDS = 3600

# 코파일럿 3단계 첨부 원본 보존 정리(설계서 7.1, 결정 D3-3: 90일). 주 1회
# 일요일 04:40 KST 로 돌려 매일 04:00 드리프트 감시·월요일 05:00 낙찰결과
# 커버리지와 시각이 겹치지 않게 합니다.
COPILOT_ATTACHMENT_PURGE_DAY: Literal["sun"] = "sun"
COPILOT_ATTACHMENT_PURGE_HOUR = 4
COPILOT_ATTACHMENT_PURGE_MINUTE = 40
COPILOT_ATTACHMENT_PURGE_JOB_TIMEOUT_SECONDS = 3600

# 입찰 중 공고 독소조항 사전 분석. 다른 정기 작업과 겹치지 않는 KST 시각입니다.
COPILOT_RISK_PREANALYZE_CRON_KST = ((8, 40), (13, 40))
COPILOT_RISK_PREANALYZE_JOB_TIMEOUT_SECONDS = 3600
ATTACHMENT_RETENTION_DAYS = 90

# 코파일럿 첨부 수집이 MySQL 일시 오류(1213 교착, 1205 잠금 대기 초과)로 실패하면
# 새 세션에서 처음부터 다시 시도합니다. 시도 사이 대기는 초 단위이며, 시험은
# `_wait_before_collect_retry` 를 대체해 대기를 0 으로 만듭니다.
COLLECT_TRANSIENT_DB_RETRY_DELAYS: tuple[float, ...] = (0.5, 1.0)
COLLECT_TRANSIENT_DB_ERROR_CODES = frozenset({1205, 1213})


def _operational_error_code(exc: BaseException) -> int | None:
    """SQLAlchemy OperationalError 의 DB 원인 코드를 꺼냅니다."""
    if not isinstance(exc, OperationalError):
        return None
    args = getattr(getattr(exc, "orig", None), "args", ())
    if not args:
        return None
    try:
        return int(args[0])
    except (TypeError, ValueError):
        return None


def is_transient_db_error(exc: BaseException) -> bool:
    """짧은 재시도로 풀릴 수 있는 MySQL 일시 오류인지 판단합니다."""
    return _operational_error_code(exc) in COLLECT_TRANSIENT_DB_ERROR_CODES


def _wait_before_collect_retry(seconds: float) -> None:
    """재시도 전에 잠깐 쉽니다. 시험은 이 함수를 대체해 대기를 없앱니다."""
    time.sleep(seconds)


def _schedule_failure_reason(outcome: Any) -> str | None:
    """비성공 결과 dict 에서 실행 이력에 남길 실패 사유를 만듭니다.

    파이프라인은 예외 없이 status 만 failed·partial_success 로 돌려주는 경로가
    있습니다(예: 수집 부분 성공). 그때 error_message 를 비워 두면 실행 이력만
    보고는 무엇이 실패했는지 알 수 없습니다.
    """
    if not isinstance(outcome, dict):
        return None
    status = str(outcome.get("status") or "failed")
    for key in ("error", "message", "reason", "detail"):
        value = outcome.get(key)
        if value:
            return f"{status}: {value}"
    failed_notices = outcome.get("failed_notices")
    if isinstance(failed_notices, list) and failed_notices:
        failed_types = outcome.get("failed_types")
        type_counts = (
            ", ".join(f"{name} {count}건" for name, count in sorted(failed_types.items()))
            if isinstance(failed_types, dict) and failed_types
            else "원인 미상"
        )
        error_types = outcome.get("failed_error_types")
        samples: list[str] = []
        for notice in failed_notices[:20]:
            code = error_types.get(str(notice)) if isinstance(error_types, dict) else None
            samples.append(f"{notice}[{code}]" if code else str(notice))
        suffix = f" 외 {len(failed_notices) - 20}건" if len(failed_notices) > 20 else ""
        return (
            f"{status}: 실패 공고 {len(failed_notices)}건 ({type_counts}): "
            f"{', '.join(samples)}{suffix}"
        )
    failed_followups = outcome.get("failed_followups")
    if isinstance(failed_followups, list) and failed_followups:
        return f"{status}: 후속 집계 실패 {', '.join(str(key) for key in failed_followups)}"
    return status


def _record_schedule(
    schedule_name: str,
    *,
    success_statuses: frozenset[str] = frozenset({"success", "skipped"}),
    skipped_statuses: frozenset[str] = frozenset(),
) -> Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]:
    """스케줄 결과를 기록하되 기록 실패가 작업을 방해하지 않게 합니다.

    success_statuses 는 반환 status 를 성공으로 볼 집합입니다. 스케줄마다 성공
    규약이 다를 수 있어(낙찰결과 커버리지는 'ok') 필요한 스케줄만 명시적으로
    지정하고 나머지는 기본값을 유지합니다.

    비성공 결과는 반환 dict 의 사유(error·message·reason)를 error_message 로
    남깁니다. 예외가 없는 실패(수집 부분 성공 등)가 이력에 사유 없이 남으면
    아무도 그 실패를 알아채지 못합니다.
    """

    def decorator(task: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        @wraps(task)
        async def tracked(*args: Any, **kwargs: Any) -> Any:
            from src.tasks.worker import (
                ScheduleRunTiming,
                clear_schedule_run_marker,
                record_schedule_result,
                schedule_run_timing,
                start_schedule_run_marker,
            )

            started_at = utcnow()
            started_monotonic = time.monotonic()
            marker_key: str | None = None
            try:
                marker_key = await asyncio.to_thread(
                    start_schedule_run_marker, schedule_name, started_at
                )
            except Exception:
                logger.warning(
                    "스케줄 실행 표식 기록 실패 (무시됨): %s", schedule_name, exc_info=True
                )

            async def record(
                outcome: Any,
                success: bool,
                *,
                error: BaseException | None = None,
            ) -> None:
                error_message: str | None = None
                if error is not None:
                    error_message = str(error).strip() or type(error).__name__
                if error_message is None and not success:
                    error_message = _schedule_failure_reason(outcome)
                if error_message is None and isinstance(outcome, dict) and outcome.get("note"):
                    error_message = str(outcome["note"])
                timing = ScheduleRunTiming(
                    started_at=started_at,
                    finished_at=utcnow(),
                    duration_ms=max(0, int((time.monotonic() - started_monotonic) * 1000)),
                    error_type=type(error).__name__ if error is not None else None,
                    error_message=error_message,
                )
                token = schedule_run_timing.set(timing)
                try:
                    # 스케줄 결과 기록은 동기 Redis 왕복과 DB INSERT 를 포함하므로
                    # 이벤트 루프 밖에서 실행합니다.
                    await asyncio.to_thread(record_schedule_result, schedule_name, outcome, success)
                except Exception:
                    logger.warning(
                        "스케줄 결과 기록 실패 (무시됨): %s", schedule_name, exc_info=True
                    )
                finally:
                    schedule_run_timing.reset(token)

            try:
                try:
                    outcome = await task(*args, **kwargs)
                except asyncio.CancelledError as exc:
                    await record(None, False, error=exc)
                    raise
                except Exception as exc:
                    await record(None, False, error=exc)
                    raise
                status = outcome.get("status") if isinstance(outcome, dict) else None
                success = isinstance(outcome, dict) and (
                    status in success_statuses or status in skipped_statuses
                )
                recorded_outcome = outcome
                if isinstance(outcome, dict) and status in skipped_statuses:
                    recorded_outcome = {
                        **outcome,
                        "status": "skipped",
                        "reason": outcome.get("reason") or status,
                    }
                await record(recorded_outcome, success)
                return outcome
            finally:
                if marker_key is not None:
                    try:
                        await asyncio.to_thread(clear_schedule_run_marker, marker_key)
                    except Exception:
                        logger.warning(
                            "스케줄 실행 표식 삭제 실패 (무시됨): %s", schedule_name, exc_info=True
                        )

        return cast(Any, tracked)

    return decorator


def execute_backup(*args: Any, **kwargs: Any) -> Any:
    import importlib

    mod = importlib.import_module("scripts.backup_recovery")
    return mod.execute_backup(*args, **kwargs)


def prune_snapshots(*args: Any, **kwargs: Any) -> Any:
    import importlib

    mod = importlib.import_module("scripts.backup_snapshots")
    return mod.prune_snapshots(*args, **kwargs)


def check_backup_disk_space(target_dir: Path | None = None) -> tuple[float, bool]:
    """백업 스토리지 디렉토리의 여유 공간(GB)과 임계값 미달 여부를 반환합니다."""
    path = target_dir or DEFAULT_SNAPSHOTS_DIR
    check_target = path
    while not check_target.exists() and check_target.parent != check_target:
        check_target = check_target.parent
    try:
        usage = shutil.disk_usage(check_target)
        free_gb = usage.free / (1024**3)
    except Exception as exc:
        logger.warning("디스크 여유 공간 측정 실패 (%s): %s", check_target, exc)
        return 0.0, True
    is_low = free_gb < settings.BACKUP_DISK_MIN_FREE_GB
    return free_gb, is_low


@traced_worker_task
@_record_schedule("backup")
async def backup_schedule_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """매일 03:00 통합 백업을 실행하고 개수 기준 보존 정책을 적용합니다."""
    if not settings.BACKUP_SCHEDULE_ENABLED:
        logger.info("백업 스케줄이 비활성화되어 있어 건너뜁니다.")
        return {"status": "skipped", "reason": "disabled"}
    try:
        # 사전 측정은 로그로만 남긴다. 사용자에게 나가는 경보 판정은
        # 스냅샷 정리(prune) 이후 재측정한 값으로만 내린다.
        pre_free_gb, pre_is_low = check_backup_disk_space(DEFAULT_SNAPSHOTS_DIR)
        if pre_is_low:
            logger.warning(
                "백업 전 스토리지 디스크 여유 공간 부족 (정리 전 측정): %.2f GB < %.2f GB",
                pre_free_gb,
                settings.BACKUP_DISK_MIN_FREE_GB,
            )

        manifest = await asyncio.to_thread(execute_backup, execute=True)
        retention = await asyncio.to_thread(
            prune_snapshots,
            snapshots_dir=DEFAULT_SNAPSHOTS_DIR,
            retain_count=settings.BACKUP_RETENTION_COUNT,
            delete=True,
        )
        if retention.get("errors"):
            logger.warning("정기 백업 스냅샷 정리 중 경고/에러: %s", retention["errors"])

        free_gb, is_low = check_backup_disk_space(DEFAULT_SNAPSHOTS_DIR)
        if is_low:
            logger.warning(
                "백업 스토리지 디스크 여유 공간 부족: %.2f GB < %.2f GB",
                free_gb,
                settings.BACKUP_DISK_MIN_FREE_GB,
            )
            await notify(
                "백업 스토리지 디스크 여유 공간 부족",
                [
                    f"스토리지 경로: {DEFAULT_SNAPSHOTS_DIR}",
                    f"현재 여유 공간: {free_gb:.2f} GB (기준 임계값: {settings.BACKUP_DISK_MIN_FREE_GB:.2f} GB)",
                    "디스크 상한 초과 방지를 위한 점검이 필요합니다.",
                ],
                level="warning",
            )

        return {
            "status": "success",
            "manifest": manifest,
            "retention": retention,
            "disk_free_gb": free_gb,
            "disk_free_gb_before_prune": pre_free_gb,
        }
    except Exception as exc:
        logger.exception("정기 백업 실패")
        await notify_task_failure("통합 백업 스케줄", summarize_error(exc))
        return {"status": "failed", **safe_error(exc)}


@traced_worker_task
@_record_schedule("copilot_events_purge")
async def copilot_events_purge_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """매월 1일 04:10, 13개월 지난 코파일럿 이용 이벤트를 배치로 삭제합니다.

    삭제는 `purge_old_events` 가 id 순 배치로 끊어 지우므로 전 행 삭제로 인한
    긴 잠금이 생기지 않습니다. 보존 기간(13개월)은 결정 D2-1 입니다.
    """
    # 호출 시점 import 로 worker.py 와의 순환 import 를 피합니다.
    from src.app.services.copilot.events import EVENT_RETENTION_MONTHS, purge_old_events

    def _purge() -> int:
        session = SessionLocal()
        try:
            return purge_old_events(
                session,
                now=utcnow(),
                retention_months=EVENT_RETENTION_MONTHS,
            )
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    try:
        deleted = await asyncio.to_thread(_purge)
    except Exception as exc:
        logger.exception("코파일럿 이용 이벤트 보존 삭제 실패")
        return {"status": "failed", **safe_error(exc)}

    logger.info("코파일럿 이용 이벤트 보존 삭제 완료 (삭제 %d건)", deleted)
    return {
        "status": "success",
        "deleted": deleted,
        "retention_months": EVENT_RETENTION_MONTHS,
    }


@traced_worker_task
async def collect_and_analyze_notice(
    ctx: dict[str, Any], bid_ntce_no: str, bid_ntce_ord: str = "000"
) -> dict[str, Any]:
    """공고 첨부를 내려받아 저장한 뒤 원문 리스크 분석까지 수행합니다.

    02 카드를 처음 연 요청이 큐에 넣는 작업입니다(설계서 7.1, 결정 D3-2).
    내려받기는 `store.collect_notice`, 분석은 `risk_findings.analyze_notice` 가
    담당합니다. MySQL 일시 오류(교착 1213, 잠금 대기 초과 1205)는 새 세션에서
    짧게 다시 시도해, 동시 저장 경합 한 번으로 수집이 실패하지 않게 합니다.
    끝나면 중복 방지 잠금을 지우고, 저장된 첨부가 0건이면 실패·건너뜀 수와
    무관하게 재시도 억제 표시를 둡니다. 억제 기간은 첫 실패 사유로 나눕니다.
    내려받기·추출 실패가 있거나 결과가 success 가 아니면 1시간만 쉬고,
    첨부가 없거나 전부 건너뛴 경우는 24시간 쉽니다. 작업이 예외로 끝나도 실패
    표시를 먼저 남긴 뒤 잠금을 지워, 빠르게 실패하거나 수집할 첨부가 없는 공고가
    다음 카드 요청에서 다시 큐에 들어가지 않게 합니다. 일시 오류로 재시도까지
    모두 실패하면 억제 기간을 15분으로 두어 곧 다시 시도합니다.
    """
    from src.app.services.copilot import collect_trigger as trigger

    def _attempt() -> dict[str, Any]:
        # 호출 시점 import 로 worker.py 와의 순환 import 를 피합니다.
        import httpx

        from src.app.services.attachments.store import DEFAULT_STORAGE_ROOT, collect_notice
        from src.app.services.copilot.risk_findings import (
            analyze_notice,
            contract_kind_for_category,
            contract_scope_for_institution,
        )

        session = SessionLocal()
        try:
            announcement = session.execute(
                select(BidAnnouncement).where(
                    BidAnnouncement.bid_ntce_no == bid_ntce_no,
                    BidAnnouncement.bid_ntce_ord == bid_ntce_ord,
                )
            ).scalar_one_or_none()
            if announcement is None:
                return {"status": "not_found", "stored": 0, "failed": 0, "skipped": 0}
            with httpx.Client() as client:
                collected = collect_notice(
                    session,
                    bid_ntce_no=bid_ntce_no,
                    bid_ntce_ord=bid_ntce_ord,
                    raw_data=announcement.raw_data or {},
                    client=client,
                    storage_root=DEFAULT_STORAGE_ROOT,
                )
            findings = analyze_notice(
                session,
                bid_ntce_no=bid_ntce_no,
                bid_ntce_ord=bid_ntce_ord,
                contract_kind=contract_kind_for_category(announcement.category),
                contract_scope=contract_scope_for_institution(announcement.dminstt_nm),
            )
            session.commit()
            return {
                "status": "success",
                "stored": len(collected.stored),
                "failed": len(collected.failed),
                "skipped": len(collected.skipped),
                "findings": len(findings),
            }
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def _work() -> dict[str, Any]:
        # 일시 오류는 매 시도마다 새 세션으로 처음부터 다시 합니다. 이전 시도의
        # 부분 저장은 rollback 으로 남기지 않습니다.
        attempts = len(COLLECT_TRANSIENT_DB_RETRY_DELAYS) + 1
        for attempt in range(1, attempts + 1):
            try:
                return _attempt()
            except Exception as exc:
                if attempt >= attempts or not is_transient_db_error(exc):
                    raise
                delay = COLLECT_TRANSIENT_DB_RETRY_DELAYS[attempt - 1]
                logger.warning(
                    "코파일럿 첨부 수집 일시 DB 오류, %.1f초 뒤 재시도 (%d/%d, %s/%s): %s",
                    delay,
                    attempt,
                    attempts,
                    bid_ntce_no,
                    bid_ntce_ord,
                    exc,
                )
                _wait_before_collect_retry(delay)
        raise RuntimeError("코파일럿 첨부 수집 재시도가 결과 없이 끝났습니다.")

    redis = ctx.get("redis")
    try:
        result = await asyncio.to_thread(_work)
    except Exception as exc:
        logger.exception("코파일럿 첨부 수집·원문 분석 실패 (%s/%s)", bid_ntce_no, bid_ntce_ord)
        # 실패 표시를 먼저 남겨 다음 카드 요청이 같은 공고를 다시 큐에 넣지 않게 합니다.
        # 일시 오류로 재시도까지 실패했으면 짧은 TTL 로 두어 곧 다시 시도합니다.
        await trigger.mark_collect_failed(
            redis,
            bid_ntce_no,
            bid_ntce_ord,
            ttl_seconds=(
                trigger.COLLECT_TRANSIENT_FAILED_TTL_SECONDS if is_transient_db_error(exc) else None
            ),
        )
        await trigger.release_collect_lock(redis, bid_ntce_no, bid_ntce_ord)
        return {"status": "failed", **safe_error(exc)}

    if trigger.should_suppress_retry(result):
        # 표시를 잠금 해제보다 먼저 남겨, 잠금이 풀린 직후의 카드 요청이 같은
        # 공고를 다시 큐에 넣지 않게 합니다. 억제 기간은 첫 실패 사유로 나눠,
        # 내려받기·추출 실패는 1시간만 쉬고 곧 다시 시도합니다.
        await trigger.mark_collect_failed(
            redis,
            bid_ntce_no,
            bid_ntce_ord,
            ttl_seconds=trigger.suppress_ttl_seconds(result),
        )
        await trigger.release_collect_lock(redis, bid_ntce_no, bid_ntce_ord)
    else:
        await trigger.release_collect_lock(redis, bid_ntce_no, bid_ntce_ord)
        await trigger.clear_collect_failed(redis, bid_ntce_no, bid_ntce_ord)
    return result


@traced_worker_task
async def analyze_stored_notice(
    ctx: dict[str, Any], bid_ntce_no: str, bid_ntce_ord: str = "000"
) -> dict[str, Any]:
    """저장된 첨부 텍스트만으로 02 카드 리스크 결과를 다시 분석합니다.

    규칙 버전이 올라간 뒤 옛 버전 결과만 남은 공고를 내려받기 없이 재분석하는
    작업입니다(`collect_trigger.request_collection` 이 큐에 넣음). 내려받기와
    첨부 추출은 건너뛰고 `risk_findings.analyze_notice` 만 돕니다. 중복 방지
    잠금과 실패 억제 표시는 수집 작업과 같은 키와 TTL 규칙을 씁니다. 새 결과가
    0건이면 같은 첨부로 다시 돌려도 결과가 같으므로, 수집 작업의 '저장 0건'
    규칙과 같이 24시간 재시도를 쉬게 해 카드 요청마다 같은 분석이 반복되지
    않게 합니다.
    """
    from src.app.services.copilot import collect_trigger as trigger

    def _attempt() -> dict[str, Any]:
        # 호출 시점 import 로 worker.py 와의 순환 import 를 피합니다.
        from src.app.services.copilot.risk_findings import (
            analyze_notice,
            contract_kind_for_category,
            contract_scope_for_institution,
        )

        session = SessionLocal()
        try:
            announcement = session.execute(
                select(BidAnnouncement).where(
                    BidAnnouncement.bid_ntce_no == bid_ntce_no,
                    BidAnnouncement.bid_ntce_ord == bid_ntce_ord,
                )
            ).scalar_one_or_none()
            if announcement is None:
                return {"status": "not_found", "stored": 0, "failed": 0, "skipped": 0}
            findings = analyze_notice(
                session,
                bid_ntce_no=bid_ntce_no,
                bid_ntce_ord=bid_ntce_ord,
                contract_kind=contract_kind_for_category(announcement.category),
                contract_scope=contract_scope_for_institution(announcement.dminstt_nm),
            )
            session.commit()
            return {
                "status": "success",
                "stored": 1 if findings else 0,
                "failed": 0,
                "skipped": 0,
                "findings": len(findings),
            }
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def _work() -> dict[str, Any]:
        attempts = len(COLLECT_TRANSIENT_DB_RETRY_DELAYS) + 1
        for attempt in range(1, attempts + 1):
            try:
                return _attempt()
            except Exception as exc:
                if attempt >= attempts or not is_transient_db_error(exc):
                    raise
                delay = COLLECT_TRANSIENT_DB_RETRY_DELAYS[attempt - 1]
                logger.warning(
                    "코파일럿 저장 첨부 재분석 일시 DB 오류, %.1f초 뒤 재시도 (%d/%d, %s/%s): %s",
                    delay,
                    attempt,
                    attempts,
                    bid_ntce_no,
                    bid_ntce_ord,
                    exc,
                )
                _wait_before_collect_retry(delay)
        raise RuntimeError("코파일럿 저장 첨부 재분석 재시도가 결과 없이 끝났습니다.")

    redis = ctx.get("redis")
    try:
        result = await asyncio.to_thread(_work)
    except Exception as exc:
        logger.exception("코파일럿 저장 첨부 재분석 실패 (%s/%s)", bid_ntce_no, bid_ntce_ord)
        await trigger.mark_collect_failed(
            redis,
            bid_ntce_no,
            bid_ntce_ord,
            ttl_seconds=(
                trigger.COLLECT_TRANSIENT_FAILED_TTL_SECONDS if is_transient_db_error(exc) else None
            ),
        )
        await trigger.release_collect_lock(redis, bid_ntce_no, bid_ntce_ord)
        return {"status": "failed", **safe_error(exc)}

    if trigger.should_suppress_retry(result):
        await trigger.mark_collect_failed(
            redis,
            bid_ntce_no,
            bid_ntce_ord,
            ttl_seconds=trigger.suppress_ttl_seconds(result),
        )
        await trigger.release_collect_lock(redis, bid_ntce_no, bid_ntce_ord)
    else:
        await trigger.release_collect_lock(redis, bid_ntce_no, bid_ntce_ord)
        await trigger.clear_collect_failed(redis, bid_ntce_no, bid_ntce_ord)
    return result


@traced_worker_task
@_record_schedule("copilot_risk_preanalyze")
async def copilot_risk_preanalyze_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """매일 08:40, 13:40 입찰 중인 대상 업종 공고의 독소조항을 미리 분석합니다."""
    if not settings.COPILOT_RISK_PREANALYZE_ENABLED:
        return {"status": "skipped", "reason": "disabled"}

    # 호출 시점 import 로 worker.py 와의 순환 import 를 피합니다.
    from src.app.services.copilot.preanalyze import run_preanalyze

    return await run_preanalyze(
        ctx,
        limit=settings.COPILOT_RISK_PREANALYZE_LIMIT,
        interval_seconds=settings.COPILOT_RISK_PREANALYZE_INTERVAL_SECONDS,
        collect=collect_and_analyze_notice,
        reanalyze=analyze_stored_notice,
    )


@traced_worker_task
@_record_schedule("copilot_attachment_purge")
async def attachment_purge_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """매주 일요일 04:40, 90일 지난 첨부 원본 파일만 지웁니다.

    추출 텍스트와 독소조항 결과는 남기고 원본만 정리합니다(설계서 7.1,
    결정 D3-3). 기간 경계는 `store.purge_expired_files` 가 담당합니다.
    """
    from src.app.services.attachments.store import purge_expired_files

    def _purge() -> int:
        session = SessionLocal()
        try:
            return purge_expired_files(
                session,
                now=utcnow(),
                retention_days=ATTACHMENT_RETENTION_DAYS,
            )
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    try:
        purged = await asyncio.to_thread(_purge)
    except Exception as exc:
        logger.exception("코파일럿 첨부 원본 보존 정리 실패")
        return {"status": "failed", **safe_error(exc)}

    logger.info("코파일럿 첨부 원본 보존 정리 완료 (만료 %d건)", purged)
    return {
        "status": "success",
        "purged": purged,
        "retention_days": ATTACHMENT_RETENTION_DAYS,
    }


def _create_scheduled_execution(
    db: Session | None = None,
    run_mode: str = "nightly_schedule",
    trigger_name: str = "nightly",
) -> str:
    """스케줄 실행도 챗봇 실행과 같은 이력 테이블에 남깁니다."""
    if db is None:
        session = SessionLocal()
        own_session = True
    else:
        session = db
        own_session = False
    try:
        execution_id = f"{run_mode}-{uuid.uuid4().hex[:12]}"
        session.add(
            PipelineExecution(
                execution_id=execution_id,
                pipeline_name="refac_bid_box_pipeline",
                run_mode=run_mode,
                status=STATUS_RUNNING,
                source=SCHEDULER_SOURCE,
                started_at=utcnow(),
                raw_status_payload={
                    "action_key": run_mode,
                    "trigger_name": trigger_name,
                    "scheduled": True,
                },
            )
        )
        session.commit()
        return execution_id
    finally:
        if own_session:
            session.close()


@traced_worker_task
@_record_schedule("nightly_schedule")
async def nightly_schedule_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """매일 02:00 수집-KB-예측-점검 번들. 원본 Harness 야간 트리거 대체."""
    if not settings.AUTOMATION_NIGHTLY_SCHEDULE_ENABLED:
        logger.info("야간 스케줄이 비활성화되어 있어 건너뜁니다.")
        return {"status": "skipped", "reason": "disabled"}

    claim = await asyncio.to_thread(acquire_schedule_claim, "nightly_schedule")
    if not claim.acquired:
        if claim.status == ScheduleClaimStatus.ALREADY_CLAIMED:
            logger.info("야간 스케줄 실행 건너뜀 (이미 claim됨, key=%s)", claim.key)
            return {
                "status": "skipped",
                "reason": "already_claimed",
                "claim": claim.to_dict(),
            }
        logger.error(
            "야간 스케줄 claim 획득 실패 (fail-closed, status=%s): %s",
            claim.status.value,
            claim.detail,
        )
        return {
            "status": "failed",
            "reason": claim.status.value,
            "error": claim.detail,
            "claim": claim.to_dict(),
        }

    execution_id = await asyncio.to_thread(
        _create_scheduled_execution, None, "nightly_schedule", "nightly"
    )

    logger.info("야간 스케줄 실행 시작 (execution_id=%s)", execution_id)
    try:
        outcome = await run_automation_pipeline(
            ctx,
            execution_id=execution_id,
            action_key="nightly_schedule",
            run_mode="nightly_schedule",
            original_query="정기 야간 스케줄",
        )
    except Exception as exc:
        # 02:00 수집이 실패하면 03:00 재학습은 옛 데이터로 돕니다. 조용히
        # 지나가면 두 실패가 겹쳐도 아무도 모릅니다.
        logger.exception("야간 스케줄 실패")
        await notify_task_failure(
            "야간 수집 스케줄",
            summarize_error(exc),
            detail=f"execution_id {execution_id}. 다음 재학습이 옛 데이터로 돕니다.",
        )
        raise

    if outcome.get("status") != "success":
        return outcome

    # 수집이 RAG 집계 캐시를 비운 직후, 자주 묻는 시·도 용역 통계를 다시 채웁니다.
    # 예열은 수집 태스크 안에서 직접 돌리지 않고 arq 큐에 넣습니다. 직접 돌리면
    # 수집 시험이 운영 DB 세션을 열고 5년 창 집계를 실행하게 됩니다.
    outcome["rag_stats_warm"] = await _enqueue_rag_stats_warm(ctx)

    # 수집으로 원본 데이터가 바뀌었으니 상위 N 스냅샷을 다시 만듭니다.
    # 원본 스텝 구성(run_mode_matrix)을 건드리지 않으려고 파이프라인 밖에 둡니다.
    outcome["ranking_snapshots"] = await asyncio.to_thread(_rebuild_ranking_snapshots)

    # 비교 통계의 두 무거운 집계도 같은 자리에서 다시 만듭니다.
    outcome["compare_stats_snapshots"] = await asyncio.to_thread(_rebuild_compare_stats_snapshots)

    # 추론 경로가 쓰는 기관 이력 집계도 함께 갱신합니다. 이 표가 낡으면
    # 학습과 추론의 inst_hist_rate 정의가 갈립니다 (AGENTS.md 6항).
    outcome["institution_stats"] = await asyncio.to_thread(_rebuild_institution_stats)

    # MySQL 영속 통계 신선도 점검 (읽기 전용, ANALYZE 자동 실행 금지)
    outcome["mysql_stats_freshness"] = await asyncio.to_thread(_check_mysql_stats_freshness)

    # 복원 드릴 정례화 신선도 점검 (읽기 전용, 드릴 자동 실행 금지)
    outcome["restore_drill_freshness"] = await asyncio.to_thread(_check_restore_drill_freshness)

    # Meilisearch 읽기 모델 건수 대조 점검 (읽기 전용, 재구축 자동 실행 금지)
    outcome["search_index_parity"] = await asyncio.to_thread(_check_search_index_parity)
    await _notify_search_index_parity(outcome["search_index_parity"])
    final_outcome = _mark_followup_failures(outcome)
    failed_followups = final_outcome.get("failed_followups")
    if isinstance(failed_followups, list) and failed_followups:
        failed_keys = [str(key) for key in failed_followups]
        failure_detail = "; ".join(
            f"{key}: {outcome[key].get('error') or 'failed'}"
            for key in failed_keys
            if isinstance(outcome.get(key), dict)
        )
        # 상태만 partial_success 로 바꾸면 낡은 파생 집계를 아무도 보지 못합니다.
        # 알림 실패가 야간 결과를 되돌리면 안 되므로 삼키고 로그만 남깁니다.
        try:
            await notify_followup_failures(failed_keys, detail=failure_detail)
        except Exception as notify_exc:
            logger.warning("후속 집계 실패 알림 발신 실패: %s", notify_exc)
    if final_outcome.get("status") == "success":
        await asyncio.to_thread(release_schedule_claim, claim.key, token=claim.token)
    return final_outcome


@traced_worker_task
@_record_schedule("development_data_refresh")
async def development_data_refresh_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """개발 DB를 최신화하는 매일 수집·KB·집계 작업입니다."""
    if not settings.AUTOMATION_DATA_REFRESH_SCHEDULE_ENABLED:
        logger.info("개발 데이터 최신화 스케줄이 비활성화되어 있어 건너뜁니다.")
        return {"status": "skipped", "reason": "disabled"}
    if settings.AUTOMATION_NIGHTLY_SCHEDULE_ENABLED:
        logger.info("운영 야간 번들이 활성화되어 개발 데이터 최신화를 건너뜁니다.")
        return {"status": "skipped", "reason": "nightly_schedule_enabled"}

    claim = await asyncio.to_thread(acquire_schedule_claim, "development_data_refresh")
    if not claim.acquired:
        if claim.status == ScheduleClaimStatus.ALREADY_CLAIMED:
            logger.info("개발 데이터 최신화 실행 건너뜀 (이미 claim됨, key=%s)", claim.key)
            return {
                "status": "skipped",
                "reason": "already_claimed",
                "claim": claim.to_dict(),
            }
        logger.error(
            "개발 데이터 최신화 claim 획득 실패 (fail-closed, status=%s): %s",
            claim.status.value,
            claim.detail,
        )
        return {
            "status": "failed",
            "reason": claim.status.value,
            "error": claim.detail,
            "claim": claim.to_dict(),
        }

    execution_id = await asyncio.to_thread(
        _create_scheduled_execution,
        None,
        "development_data_refresh",
        "development_data_refresh",
    )

    logger.info("개발 데이터 최신화 시작 (execution_id=%s)", execution_id)
    try:
        outcome = await run_automation_pipeline(
            ctx,
            execution_id=execution_id,
            action_key="development_data_refresh",
            run_mode="refresh_data",
            original_query="개발 정기 데이터 최신화",
        )
    except Exception as exc:
        logger.exception("개발 데이터 최신화 실패")
        await notify_task_failure(
            "개발 데이터 최신화", summarize_error(exc), detail=f"execution_id {execution_id}"
        )
        raise

    if outcome.get("status") != "success":
        # 비성공 결과를 알림 없이 돌려주면 수집이 매일 조용히 실패해도 아무도 모릅니다.
        # 2026-11-18 이후 나라장터 조회 기간 상한이 7일로 줄어 매일 "수집 부분 성공
        # (낙찰 0건)" 이 기록됐지만 알림이 없어 한 달 가까이 방치됐습니다.
        reason = _schedule_failure_reason(outcome) or "상태 미확인"
        detail = f"execution_id {execution_id}"
        completed = outcome.get("completed_steps")
        if isinstance(completed, list) and completed:
            detail += f". 완료 스텝: {', '.join(str(step) for step in completed)}"
        try:
            await notify_task_failure("개발 데이터 최신화", reason, detail=detail)
        except Exception as notify_exc:
            logger.warning("개발 데이터 최신화 실패 알림 발신 실패: %s", notify_exc)
        return outcome

    outcome["ranking_snapshots"] = await asyncio.to_thread(_rebuild_ranking_snapshots)
    outcome["compare_stats_snapshots"] = await asyncio.to_thread(_rebuild_compare_stats_snapshots)
    outcome["institution_stats"] = await asyncio.to_thread(_rebuild_institution_stats)
    outcome["mysql_stats_freshness"] = await asyncio.to_thread(_check_mysql_stats_freshness)
    outcome["restore_drill_freshness"] = await asyncio.to_thread(_check_restore_drill_freshness)
    outcome["search_index_parity"] = await asyncio.to_thread(_check_search_index_parity)
    await _notify_search_index_parity(outcome["search_index_parity"])
    final_outcome = _mark_followup_failures(outcome)
    if final_outcome.get("status") == "success":
        await asyncio.to_thread(release_schedule_claim, claim.key, token=claim.token)
    return final_outcome


FOLLOWUP_KEYS = ("ranking_snapshots", "compare_stats_snapshots", "institution_stats")


def _mark_followup_failures(outcome: dict[str, Any]) -> dict[str, Any]:
    """후속 집계 실패를 스케줄 최종 상태에 드러냅니다.

    파이프라인이 성공해도 기관 이력 집계가 실패하면 추론 경로의
    inst_hist_rate 가 낡은 채로 남아 학습·추론 정의가 갈립니다. 이를
    success 로 보고하면 그 어긋남을 아무도 보지 못합니다.
    """
    failed = [
        key
        for key in FOLLOWUP_KEYS
        if isinstance(outcome.get(key), dict) and outcome[key].get("status") == "failed"
    ]
    if not failed:
        return outcome

    outcome["failed_followups"] = failed
    if outcome.get("status") == "success":
        outcome["status"] = "partial_success"
    return outcome


def _rebuild_ranking_snapshots() -> dict[str, Any]:
    """실패해도 야간 스케줄 전체를 실패로 만들지 않습니다."""
    from src.app.services.ranking_snapshots import rebuild_ranking_snapshots

    db = SessionLocal()
    try:
        return rebuild_ranking_snapshots(db)
    except Exception as exc:
        logger.exception("상위 N 스냅샷 재집계 실패")
        return {"status": "failed", **safe_error(exc)}
    finally:
        db.close()


def _rebuild_compare_stats_snapshots() -> dict[str, Any]:
    """실패해도 야간 스케줄 전체를 실패로 만들지 않습니다."""
    from src.app.services.compare_stats_snapshots import rebuild_compare_stats_snapshots

    db = SessionLocal()
    try:
        return rebuild_compare_stats_snapshots(db)
    except Exception as exc:
        logger.exception("비교 통계 스냅샷 재집계 실패")
        return {"status": "failed", **safe_error(exc)}
    finally:
        db.close()


def _rebuild_institution_stats() -> dict[str, Any]:
    """실패해도 야간 스케줄 전체를 실패로 만들지 않습니다."""
    from src.ml.institution_history import rebuild_institution_stats

    db = SessionLocal()
    try:
        return rebuild_institution_stats(db)
    except Exception as exc:
        logger.exception("기관 이력 집계 실패")
        return {"status": "failed", **safe_error(exc)}
    finally:
        db.close()


def _check_mysql_stats_freshness() -> dict[str, Any]:
    """실패해도 야간 스케줄 전체를 실패로 만들지 않습니다.

    MySQL 영속 통계 신선도를 읽기 전용으로 점검합니다.
    ANALYZE TABLE 등 어떤 쓰기도 실행하지 않으며 감지만 수행합니다.
    임계 초과 시 경고 수준 로그를 남기고, 정상일 때는 정보 수준 로그를 남깁니다.
    """
    from src.app.services.mysql_stats_freshness import check_mysql_stats_freshness

    db = SessionLocal()
    try:
        result = check_mysql_stats_freshness(db)
        if result.get("stale"):
            logger.warning(
                "MySQL 영속 통계 신선도 임계 초과 감지: %s",
                [
                    f"테이블 {item['table']}: {item['reason']}"
                    for item in result.get("tables", [])
                    if item.get("stale")
                ],
            )
        else:
            logger.info("MySQL 영속 통계 신선도 점검 정상 (임계 이내)")
        return result
    except Exception as exc:
        logger.exception("MySQL 영속 통계 신선도 점검 실패")
        return {"status": "failed", **safe_error(exc)}
    finally:
        db.close()


def _check_restore_drill_freshness() -> dict[str, Any]:
    """실패해도 야간 스케줄 전체를 실패로 만들지 않습니다.

    복원 드릴 정례화 신선도를 읽기 전용으로 점검합니다.
    backup_recovery.py 의 drill 이나 restore 를 자동 실행하지 않으며 감지만 수행합니다.
    임계 초과 또는 판정 불가 시 경고 수준 로그를 남기고, 정상일 때는 정보 수준 로그를 남깁니다.
    """
    from src.app.services.restore_drill_freshness import check_restore_drill_freshness

    try:
        result = check_restore_drill_freshness()
        status = result.get("status")
        if status == "OVERDUE":
            logger.warning(
                "복원 드릴 정례화 신선도 임계 초과 감지: %s",
                result.get("reason"),
            )
        elif status == "UNDECIDABLE":
            logger.warning(
                "복원 드릴 정례화 신선도 판정 불가: %s",
                result.get("reason"),
            )
        else:
            logger.info("복원 드릴 정례화 신선도 점검 정상 (임계 이내)")
        return result
    except Exception as exc:
        logger.exception("복원 드릴 정례화 신선도 점검 실패")
        return {"status": "failed", **safe_error(exc)}


def _check_search_index_parity() -> dict[str, Any]:
    """실패해도 야간 스케줄 전체를 실패로 만들지 않습니다.

    Meilisearch 읽기 모델과 MySQL 원본의 공고·낙찰 건수를 읽기 전용으로 대조합니다.
    색인 동기화나 재구축은 어떤 것도 자동 실행하지 않으며 감지만 수행합니다.
    불일치 시 경고 수준 로그로 두 데이터셋의 수치와 수동 재구축 안내를 남기고,
    정상일 때는 정보 수준 로그를 남깁니다.
    """
    from src.app.services.search_index_parity import check_search_index_parity

    db = SessionLocal()
    try:
        result = check_search_index_parity(db)
        status = result.get("status")
        if status == "mismatch":
            announcements = result.get("announcements") or {}
            results = result.get("results") or {}
            logger.warning(
                "Meilisearch 읽기 모델 건수 불일치 감지: "
                "공고 db=%s meili=%s diff=%s, 낙찰 db=%s meili=%s diff=%s. "
                "자동 재구축은 실행하지 않습니다. "
                "수동 재구축은 scripts/run_data_reconciliation.py 로 실행하세요.",
                announcements.get("db"),
                announcements.get("meili"),
                announcements.get("diff"),
                results.get("db"),
                results.get("meili"),
                results.get("diff"),
            )
        elif status == "unavailable":
            logger.warning(
                "Meilisearch 읽기 모델 건수 대조 불가: 검색 백엔드에 연결하지 못했습니다."
            )
        elif status == "skipped":
            logger.info("Meilisearch 읽기 모델 건수 대조 건너뜀 (MEILI_ENABLED 비활성)")
        else:
            logger.info("Meilisearch 읽기 모델 건수 대조 정상 (공고·낙찰 모두 일치)")
        return result
    except Exception as exc:
        logger.exception("Meilisearch 읽기 모델 건수 대조 실패")
        return {"status": "failed", **safe_error(exc)}
    finally:
        db.close()


def _search_index_parity_lines(result: dict[str, Any]) -> list[str]:
    """건수 대조 결과를 알림 본문으로 만듭니다. 수치와 조치 경로를 함께 남깁니다."""
    announcements = result.get("announcements") or {}
    results = result.get("results") or {}
    return [
        "Meilisearch 읽기 모델과 MySQL 원본 건수가 다릅니다.",
        (
            f"공고: db={announcements.get('db')} meili={announcements.get('meili')} "
            f"diff={announcements.get('diff')}"
        ),
        (f"낙찰: db={results.get('db')} meili={results.get('meili')} diff={results.get('diff')}"),
        "",
        "수동 재구축: python3 scripts/sync_search_index.py",
        "삭제 정리: python3 scripts/sync_search_index_deletions.py",
    ]


async def _notify_search_index_parity(result: dict[str, Any]) -> None:
    """건수 불일치·대조 불가를 경고 로그가 아니라 운영 알림으로 승격합니다.

    색인이 어긋나도 서비스는 응답하므로 로그만 남기면 아무도 보지 못합니다. 삭제는
    자동 실행하지 않고, 사람이 dry-run 으로 확인할 경로만 안내합니다. 알림 실패가
    야간 스케줄 결과를 되돌리면 안 되므로 삼키고 로그만 남깁니다.
    """
    status = result.get("status")
    if status == "mismatch":
        title = "Meilisearch 읽기 모델 건수 불일치"
        lines = _search_index_parity_lines(result)
    elif status == "unavailable":
        title = "Meilisearch 읽기 모델 건수 대조 불가"
        lines = [
            "검색 백엔드에 연결하지 못해 건수 대조를 수행하지 못했습니다.",
            "Meilisearch 기동·네트워크 상태를 확인하십시오.",
            "",
            "수동 재구축: python3 scripts/sync_search_index.py",
            "삭제 정리: python3 scripts/sync_search_index_deletions.py",
        ]
    else:
        return

    try:
        await notify(title, lines, level="warning")
    except Exception as exc:
        logger.warning("Meilisearch 건수 대조 알림 발신 실패: %s", exc)


def _acquire_weekly_retrain_claim() -> ScheduleClaimResult:
    """주간 재학습 크론과 기동 따라잡기가 공유하는 선점을 원자적으로 획득합니다.

    TTL 은 WEEKLY_RETRAIN_CLAIM_TTL_SECONDS 로, 잡 타임아웃 이상입니다. Redis 에
    접근할 수 없으면 호출부가 경고를 남기고 선점 없이 진행하도록
    REDIS_UNAVAILABLE/COMMAND_ERROR 를 그대로 돌려줍니다.
    """
    return acquire_schedule_claim(
        "weekly_retrain",
        key=WEEKLY_RETRAIN_CLAIM_KEY,
        ttl_seconds=WEEKLY_RETRAIN_CLAIM_TTL_SECONDS,
    )


async def run_retrain_category_fanout(
    ctx: dict[str, Any],
    *,
    trigger_source: str,
    guard_name: str,
    log_label: str,
    notify_title: str,
    skip_freshness_check: bool = False,
    retry_attempt: int | None = None,
) -> dict[str, Any]:
    """카테고리별 재학습 fan-out. 주간 크론과 수동 재학습이 함께 씁니다.

    선택·검증된 카테고리마다 run_retrain_pipeline_task 를 category_code 와 함께
    호출합니다. 카테고리 코드 없이 부르면 파이프라인이 ValueError 로 즉시
    실패하므로, 호출부가 카테고리를 빠뜨릴 자리를 이 함수 하나로 모읍니다.

    주간 크론과 같은 무거운 작업 가드와 선점 키를 쓰므로 두 경로가 동시에
    학습하지 않습니다. 한 카테고리가 실패해도 나머지는 계속 실행되며, 결과는
    카테고리별 dict 로 모아 반환합니다.
    """
    # worker.py 가 이 모듈을 import 하므로 순환 import 를 피해 호출 시점에 가져옵니다.
    from src.tasks.worker import heavy_task_guard

    # 학습은 DB 전량과 모델 메모리를 함께 쓰므로 수집·색인과 같은 단일 실행 가드 안에서 돕니다.
    async with heavy_task_guard(guard_name):
        # 주간 크론·기동 따라잡기·수동 재학습이 같은 키를 잡아 중복 학습을 막습니다.
        claim = _acquire_weekly_retrain_claim()
        if claim.status == ScheduleClaimStatus.ALREADY_CLAIMED:
            logger.info("%s이 이미 실행 중이어서 건너뜁니다.", log_label)
            return {"status": "skipped", "reason": "already_running"}
        if not claim.acquired:
            logger.warning(
                "Redis 접근 불가로 %s 선점 없이 진행합니다 (key=%s, status=%s)",
                log_label,
                WEEKLY_RETRAIN_CLAIM_KEY,
                claim.status.value,
            )

        try:
            selected = settings.weekly_retrain_categories
            unknown = [code for code in selected if code not in CATEGORY_MODEL_NAMES]
            if unknown:
                error_msg = (
                    f"ML_WEEKLY_RETRAIN_CATEGORIES 에 등록되지 않은 카테고리가 있습니다: {unknown}"
                )
                await notify_task_failure(notify_title, error_msg)
                return {"status": "failed", "trigger_source": trigger_source, "error": error_msg}
            categories = sorted(selected or CATEGORY_MODEL_NAMES.keys())

            logger.info("%s 실행 시작 (카테고리 fan-out: %s)", log_label, categories)
            results: dict[str, Any] = {}
            has_failure = False

            for category in categories:
                try:
                    logger.info("%s 시작: 카테고리 %s", log_label, category)
                    pipeline_kwargs: dict[str, Any] = {
                        "trigger_source": trigger_source,
                        "category_code": category,
                    }
                    if skip_freshness_check:
                        pipeline_kwargs["skip_freshness_check"] = True
                    if retry_attempt is not None:
                        pipeline_kwargs["retry_attempt"] = retry_attempt
                    cat_result = await run_retrain_pipeline_task(ctx, **pipeline_kwargs)
                    results[category] = cat_result
                except Exception as exc:
                    logger.exception("%s 카테고리 %s 실패", log_label, category)
                    has_failure = True
                    results[category] = {
                        "status": "failed",
                        "category": category,
                        **safe_error(exc),
                    }

            all_succeeded = not has_failure
            any_succeeded = any(
                isinstance(r, dict) and r.get("status") in ("success", "skipped")
                for r in results.values()
            )
            status = (
                "success" if all_succeeded else ("partial_failure" if any_succeeded else "failed")
            )
            outcome: dict[str, Any] = {
                "status": status,
                "trigger_source": trigger_source,
                "categories": results,
            }
            if has_failure:
                errors = [
                    f"{cat}: {res['error']}"
                    for cat, res in results.items()
                    if isinstance(res, dict) and res.get("status") == "failed"
                ]
                error_msg = "; ".join(errors)
                outcome["error"] = error_msg
                await notify_task_failure(notify_title, error_msg)

            return outcome
        finally:
            # 성공, 실패, 예외, 취소 어느 경로로 끝나도 자기 토큰일 때만 해제합니다.
            if claim.acquired and claim.token:
                release_schedule_claim(key=WEEKLY_RETRAIN_CLAIM_KEY, token=claim.token)


def _recent_retrain_for_category(
    category_code: str,
    *,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """간격 안에 해당 카테고리의 재학습 기록이 있는지 조회합니다.

    드리프트 감시가 남기는 retrain_logs 행은 감사 로그이지 재학습 기록이 아니므로
    제외합니다. 실제 학습까지 끝난 판정(TRAINED_RETRAIN_STATUSES)만 세며 건너뜀·실패
    기록은 최근 재학습으로 치지 않습니다. 최근 기록 조회는 created_at 조건으로 먼저
    좁힙니다.
    """
    interval_days = max(int(settings.ML_DRIFT_AUTO_RETRAIN_MIN_INTERVAL_DAYS), 0)
    now = now_utc or utcnow()
    cutoff = now - timedelta(days=interval_days)
    session = SessionLocal()
    try:
        rows = session.execute(
            select(RetrainLog.created_at, RetrainLog.metrics_summary)
            .where(
                RetrainLog.trigger_source != "drift_monitor",
                RetrainLog.status.in_(TRAINED_RETRAIN_STATUSES),
                RetrainLog.created_at >= cutoff,
            )
            .order_by(RetrainLog.created_at.desc())
            .limit(500)
        ).all()
        for created_at, summary in rows:
            if isinstance(summary, dict) and summary.get("category") == category_code:
                return {
                    "recent": True,
                    "latest_created_at": (
                        created_at.isoformat()
                        if isinstance(created_at, datetime)
                        else str(created_at)
                    ),
                    "interval_days": interval_days,
                }
        return {"recent": False, "latest_created_at": None, "interval_days": interval_days}
    finally:
        session.close()


async def _request_drift_retrain(
    ctx: dict[str, Any],
    category: str,
) -> dict[str, Any]:
    """DRIFT_DETECTED 시 재학습 작업을 큐에 한 번만 요청합니다.

    설정이 꺼져 있거나 재학습 대상 카테고리가 아니거나 최근 재학습 기록이 간격
    안에 있으면 건너뜁니다. 같은 날 같은 카테고리 중복 요청은 Redis 표식과
    arq job id 로 막고, 실제 실행은 주간 재학습과 같은 선점 키를 씁니다.
    """
    if not settings.ML_DRIFT_AUTO_RETRAIN_ENABLED:
        return {"requested": False, "reason": "disabled"}
    targets = settings.weekly_retrain_categories or list(CATEGORY_MODEL_NAMES)
    if category not in targets:
        return {"requested": False, "reason": "not_retrain_target"}
    try:
        recent = await asyncio.to_thread(_recent_retrain_for_category, category)
    except Exception as exc:
        logger.warning("카테고리 %s 드리프트 재학습 간격 조회 실패: %s", category, exc)
        return {
            "requested": False,
            "reason": "interval_check_failed",
            **safe_error(exc),
        }
    if recent.get("recent"):
        return {"requested": False, "reason": "recent_retrain", **recent}

    redis = ctx.get("redis") if isinstance(ctx, dict) else None
    enqueue_job = getattr(redis, "enqueue_job", None)
    if redis is None or enqueue_job is None:
        return {"requested": False, "reason": "no_arq_redis"}

    marker_key = f"{DRIFT_RETRAIN_REQUEST_KEY_PREFIX}:{category}"
    marker_acquired = None
    set_fn = getattr(redis, "set", None)
    if callable(set_fn):
        try:
            marker_acquired = await set_fn(
                marker_key,
                "1",
                nx=True,
                ex=DRIFT_RETRAIN_REQUEST_DEDUPE_TTL_SECONDS,
            )
        except Exception as exc:
            logger.warning("드리프트 재학습 요청 표식 기록 실패 (무시): %s", exc)
        if marker_acquired is False:
            return {"requested": False, "reason": "already_requested", "category": category}

    job_id = f"{DRIFT_RETRAIN_JOB_ID_PREFIX}:{category}"
    try:
        job = await enqueue_job(DRIFT_RETRAIN_JOB_NAME, category, _job_id=job_id)
    except Exception as exc:
        logger.warning("카테고리 %s 드리프트 재학습 요청 큐 적재 실패: %s", category, exc)
        if marker_acquired:
            delete_fn = getattr(redis, "delete", None)
            if callable(delete_fn):
                try:
                    await delete_fn(marker_key)
                except Exception:
                    logger.warning("드리프트 재학습 요청 표식 정리 실패: %s", marker_key)
        return {
            "requested": False,
            "reason": "enqueue_failed",
            "category": category,
            **safe_error(exc),
        }
    if job is None:
        return {
            "requested": False,
            "reason": "duplicate_job_id",
            "category": category,
            "job_id": job_id,
        }
    return {
        "requested": True,
        "reason": "enqueued",
        "category": category,
        "job_id": job_id,
        "job_name": DRIFT_RETRAIN_JOB_NAME,
    }


def _drift_memory_skipped_categories(outcome: dict[str, Any]) -> list[str]:
    categories = outcome.get("categories") if isinstance(outcome, dict) else None
    if isinstance(categories, dict):
        return [
            category
            for category, result in categories.items()
            if isinstance(result, dict)
            and result.get("status") == "skipped"
            and result.get("reason") == MEMORY_REASON_LOW
        ]
    if (
        isinstance(outcome, dict)
        and outcome.get("status") == "skipped"
        and outcome.get("reason") == MEMORY_REASON_LOW
    ):
        category = outcome.get("category")
        return [category] if isinstance(category, str) and category else []
    return []


async def _schedule_drift_retrain_retries(
    ctx: dict[str, Any],
    outcome: dict[str, Any],
    retry_count: int,
) -> None:
    if retry_count >= DRIFT_RETRAIN_MAX_RETRIES:
        return
    categories = _drift_memory_skipped_categories(outcome)
    if not categories:
        return
    next_retry = retry_count + 1
    redis = ctx.get("redis") if isinstance(ctx, dict) else None
    enqueue_job = getattr(redis, "enqueue_job", None)
    if redis is None or not callable(enqueue_job):
        logger.warning(
            "드리프트 재학습 재시도(%d/%d) 적재를 건너뜁니다: arq Redis 를 쓸 수 없습니다 (카테고리 %s).",
            next_retry,
            DRIFT_RETRAIN_MAX_RETRIES,
            categories,
        )
        return
    for category in categories:
        job_id = f"{DRIFT_RETRAIN_JOB_ID_PREFIX}:{category}:retry:{next_retry}"
        try:
            job = await enqueue_job(
                DRIFT_RETRAIN_JOB_NAME,
                category,
                next_retry,
                _job_id=job_id,
                _defer_by=timedelta(seconds=DRIFT_RETRAIN_RETRY_DELAY_SECONDS),
            )
        except Exception as exc:
            logger.warning(
                "카테고리 %s 드리프트 재학습 재시도(%d/%d) 큐 적재 실패: %s",
                category,
                next_retry,
                DRIFT_RETRAIN_MAX_RETRIES,
                exc,
            )
            continue
        if job is None:
            logger.warning(
                "카테고리 %s 드리프트 재학습 재시도(%d/%d) 큐 적재가 거절되었습니다 (job_id=%s).",
                category,
                next_retry,
                DRIFT_RETRAIN_MAX_RETRIES,
                job_id,
            )


@traced_worker_task
@_record_schedule("drift_retrain")
async def drift_retrain_task(
    ctx: dict[str, Any],
    category: str | None = None,
    retry_count: int = 0,
) -> dict[str, Any]:
    """드리프트 감지로 큐에 요청된 재학습을 실행합니다.

    요청 뒤에도 최근 재학습 기록과 대상 카테고리를 다시 확인하고, 주간 재학습
    fan-out 과 같은 선점 키를 공유해 주간 크론과 겹치지 않게 합니다.
    """
    if not settings.ML_DRIFT_AUTO_RETRAIN_ENABLED:
        return {"status": "skipped", "reason": "disabled"}
    targets = settings.weekly_retrain_categories or list(CATEGORY_MODEL_NAMES)
    if category is not None and category not in targets:
        return {
            "status": "skipped",
            "reason": "not_retrain_target",
            "category": category,
        }
    if category is not None:
        try:
            recent = await asyncio.to_thread(_recent_retrain_for_category, category)
        except Exception as exc:
            logger.warning("카테고리 %s 드리프트 재학습 간격 재확인 실패: %s", category, exc)
            recent = {"recent": False}
        if recent.get("recent"):
            return {
                "status": "skipped",
                "reason": "recent_retrain",
                "category": category,
                **recent,
            }
    count = max(int(retry_count or 0), 0)
    outcome = await run_retrain_category_fanout(
        ctx,
        trigger_source="drift_monitor_request",
        guard_name="drift_retrain_task",
        log_label="드리프트 감지 재학습",
        notify_title="드리프트 감지 재학습",
        retry_attempt=count,
    )
    await _schedule_drift_retrain_retries(ctx, outcome, count)
    return outcome


def summarize_retrain_outcome(outcome: dict[str, Any]) -> str:
    """재학습 fan-out 결과를 카테고리별 한 줄과 집계 머리말로 요약합니다.

    자동화 실행 이력에 남길 사용자 문구입니다. 카테고리 결과가 없으면
    건너뜀·실패 사유만 남깁니다.
    """
    categories = outcome.get("categories")
    if not isinstance(categories, dict) or not categories:
        status = str(outcome.get("status") or "unknown")
        if status == "skipped" and outcome.get("reason") == "already_running":
            return "재학습을 건너뛰었습니다. 다른 재학습이 이미 실행 중입니다."
        reason = str(outcome.get("reason") or outcome.get("error") or "-")
        return f"재학습 결과: {status} ({reason})"

    succeeded = 0
    skipped = 0
    failed = 0
    lines: list[str] = []
    for category, result in categories.items():
        if not isinstance(result, dict):
            failed += 1
            lines.append(f"{category}: 실패 (결과 형식을 알 수 없습니다)")
            continue
        result_status = str(result.get("status") or "unknown")
        if result_status == "success":
            succeeded += 1
            lines.append(
                f"{category}: 성공 (버전 {result.get('version', '-')}, "
                f"표본 {result.get('samples', 0)}건, 판정 {result.get('recommendation', '-')})"
            )
        elif result_status == "skipped":
            skipped += 1
            lines.append(f"{category}: 건너뜀 ({result.get('reason') or '학습 데이터 없음'})")
        else:
            failed += 1
            lines.append(f"{category}: 실패 ({result.get('error') or result_status})")

    header = f"재학습 카테고리 {len(categories)}개: 성공 {succeeded}건, 건너뜀 {skipped}건, 실패 {failed}건."
    return " ".join([header, *lines])


@traced_worker_task
@_record_schedule("weekly_retrain")
async def weekly_retrain_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """매주 월요일 03:00 재학습. 원본 Airflow narabid_weekly_retrain 대체.

    CATEGORY_MODEL_NAMES 의 각 카테고리에 대해 독립적으로 재학습을 수행(fan-out)합니다.
    한 카테고리가 실패해도 다른 카테고리는 중단 없이 계속 실행되며 각 결과가 개별 기록됩니다.
    크론과 기동 따라잡기가 같은 선점 키를 공유해 같은 주 재학습이 겹치지 않습니다.
    fan-out 본문은 수동 재학습과 공유하는 run_retrain_category_fanout 이 담당합니다.
    """
    if not settings.ML_WEEKLY_RETRAIN_ENABLED:
        logger.info("주간 재학습이 비활성화되어 있어 건너뜁니다.")
        return {"status": "skipped", "reason": "disabled"}

    return await run_retrain_category_fanout(
        ctx,
        trigger_source="weekly_schedule",
        guard_name="weekly_retrain_task",
        log_label="주간 재학습",
        notify_title="주간 재학습 스케줄",
    )


def _record_drift_log(
    db: Session | None = None,
    *,
    trigger_source: str = "drift_monitor",
    champion_version: str = "-",
    baseline_version: str = "-",
    status: str = "",
    metrics_summary: dict[str, Any] | None = None,
) -> None:
    """드리프트 검사 판정 결과를 retrain_logs 테이블에 기록합니다.

    테이블 스키마 변경 없이 challenger_version 필드를 baseline_version 으로 해석하여 사용합니다.
    """
    if db is None:
        session = SessionLocal()
        own_session = True
    else:
        session = db
        own_session = False
    try:
        session.add(
            RetrainLog(
                trigger_source=trigger_source,
                champion_version=champion_version or "-",
                challenger_version=baseline_version or "-",  # baseline_version 을 의미함
                status=status,
                metrics_summary=metrics_summary or {},
            )
        )
        session.commit()
    finally:
        if own_session:
            session.close()


def _compute_drift_assessment_thread(
    category_code: str,
    start_at: datetime,
    end_at: datetime,
    baseline_dist: dict[str, Any],
    evaluation_window_days: int,
) -> dict[str, Any] | None:
    """스레드 전용 세션에서 평가 데이터셋과 특징 프레임을 만들고 PSI 판정을 계산합니다.

    프레임이 스레드 경계를 넘지 않도록 데이터셋 로드부터 판정까지 한 스레드에서 수행합니다.
    최근 평가 데이터가 없으면 None 을 반환합니다.
    """
    db = SessionLocal()
    try:
        df_raw = build_training_dataset(
            db,
            category_code=category_code,
            start_at=start_at,
            end_at=end_at,
            persist=False,
        )
    finally:
        db.close()

    if df_raw.empty:
        return None

    # 단일 특징 공급원(features.py) 거침
    df_raw = attach_institution_history(df_raw)
    df_raw = attach_repeat_history(df_raw)
    records = df_raw.to_dict(orient="records")
    features_list = build_feature_frame(records)
    df_feat = pd.DataFrame(features_list)
    category_levels = collect_category_levels(df_feat)
    df_feat = apply_categorical_dtypes(df_feat, category_levels)

    return check_dataset_drift(
        baseline_dist,
        df_feat,
        evaluation_window_days=evaluation_window_days,
    )


def _previous_window_drift(
    model_name: str,
    now: datetime,
    window_days: int,
) -> bool | None:
    """겹치지 않는 직전 평가 창이 창 드리프트였는지 retrain_logs 에서 조회합니다.

    구간은 [now - 2*window_days일 - 12시간, now - window_days일 + 12시간] 이며, 이번 창과
    겹치지 않는 직전 창의 기록만 봅니다. 기록이 없거나(규칙 도입 이전) metrics_summary 에
    window_drift 가 없으면 None 을 돌려줍니다.
    """
    from sqlalchemy import select

    interval_start = now - timedelta(days=2 * window_days, hours=12)
    interval_end = now - timedelta(days=window_days) + timedelta(hours=12)

    session = SessionLocal()
    try:
        row = session.execute(
            select(RetrainLog)
            .where(
                RetrainLog.trigger_source == "drift_monitor",
                RetrainLog.champion_version == model_name,
                RetrainLog.created_at >= interval_start,
                RetrainLog.created_at <= interval_end,
            )
            .order_by(RetrainLog.created_at.desc())
            .limit(1)
        ).scalar_one_or_none()
    except Exception:
        logger.warning(
            "직전 창 드리프트 이력 조회에 실패해 보류(None)로 처리합니다 (model=%s)",
            model_name,
            exc_info=True,
        )
        return None
    finally:
        session.close()

    if row is None or not isinstance(row.metrics_summary, dict):
        return None
    value = row.metrics_summary.get("window_drift")
    return value if isinstance(value, bool) else None


def is_drift_monitor_enabled() -> bool:
    """PSI 드리프트 모니터링 활성화 여부 확인. (기본값: False)"""
    return bool(settings.ML_DRIFT_MONITOR_ENABLED)


def _acquire_drift_monitor_claim() -> ScheduleClaimResult:
    """드리프트 크론과 기동 따라잡기가 공유하는 선점을 원자적으로 획득합니다.

    TTL 은 DRIFT_MONITOR_CLAIM_TTL_SECONDS 로, 잡 타임아웃 이상입니다. Redis 에
    접근할 수 없으면 호출부가 경고를 남기고 선점 없이 진행하도록 결과를 그대로
    돌려줍니다.
    """
    return acquire_schedule_claim(
        "drift_monitor",
        key=DRIFT_MONITOR_CLAIM_KEY,
        ttl_seconds=DRIFT_MONITOR_CLAIM_TTL_SECONDS,
    )


def _acquire_judge_drift_claim() -> ScheduleClaimResult:
    """판정 주간 드리프트 크론의 전용 선점을 원자적으로 획득합니다."""
    return acquire_schedule_claim(
        "judge_drift_monitor",
        key=JUDGE_DRIFT_CLAIM_KEY,
        ttl_seconds=JUDGE_DRIFT_CLAIM_TTL_SECONDS,
    )


def _judge_drift_window_end(now: datetime) -> datetime:
    """화요일 04:20 KST 에 대응하는 안정적인 UTC 창 끝 시각을 구합니다."""
    kst_now_value = now + timedelta(hours=9)
    monday = kst_now_value - timedelta(days=kst_now_value.weekday())
    end_kst = monday + timedelta(days=1, hours=4, minutes=20)
    if end_kst > kst_now_value:
        end_kst -= timedelta(days=7)
    return end_kst - timedelta(hours=9)


def _run_judge_drift_monitor_thread(state_path: Path, evaluation_end: datetime) -> dict[str, Any]:
    session = SessionLocal()
    try:
        return run_judge_drift_monitor(
            session,
            state_path,
            evaluation_end=evaluation_end,
        )
    finally:
        session.close()


def _judge_drift_notification_lines(result: dict[str, Any]) -> list[str]:
    lines = [
        f"평가 창: {result.get('window_start')} ~ {result.get('window_end')}",
        f"기준선 시작: {result.get('baseline_start')}",
    ]
    for feature in result.get("drift_features", []):
        if not isinstance(feature, dict):
            continue
        name = str(feature.get("name") or "알 수 없는 지표")
        psi = feature.get("psi")
        increase = feature.get("increase")
        detail = f" PSI={psi}" if psi is not None else f" 증가율={increase}"
        lines.append(f"- {name}{detail}")
    return lines


@traced_worker_task
@_record_schedule("drift_monitor")
async def drift_monitor_task(
    ctx: dict[str, Any],
    evaluation_window_days: int = DRIFT_EVALUATION_WINDOW_DAYS,
    registry_dir: str | None = None,
) -> dict[str, Any]:
    """매일 04:00 주기적 PSI 드리프트 검사 태스크.

    - settings/환경변수 ML_DRIFT_MONITOR_ENABLED 플래그로 활성화 제어 (기본값: True)
    - CATEGORY_DEFAULT_MODELS(서빙 매핑)의 각 카테고리별 서빙 모델에 대해 baseline 아티팩트 조회
    - 학습 매핑에만 있는 미서빙 카테고리는 감시하지 않고 not_served 로 결과에 남김
    - 평가 윈도우 [now - evaluation_window_days, now) 반열림 구간(개찰일 기준)으로 최근 데이터만 조회
    - persist=False 로 운영 학습 데이터셋 Parquet 덮어쓰기 방지
    - Single Source of Truth features.py 를 통해 최근 N일 평가 데이터의 특징 프레임 산출
    - check_dataset_drift 호출하여 다차원 PSI 계산 및 판정
    - 판정 결과를 retrain_logs 테이블에 기록 (스키마 변경 없이 challenger_version 에 baseline_version 기록)
    - 드리프트 감지(PSI >= 0.2) 시 notify_drift_detected 로 운영 알림 발신
    - 자동 재학습이나 자동 승격은 수행하지 않음 (사람이 수동 개입 판단)
    """
    if not is_drift_monitor_enabled():
        logger.info("PSI 드리프트 모니터링이 비활성화되어 있어 건너뜁니다.")
        return {"status": "skipped", "reason": "disabled"}

    # worker.py 가 이 모듈을 import 하므로 순환 import 를 피해 호출 시점에 가져옵니다.
    from src.tasks.worker import heavy_task_guard

    # 카테고리마다 전량 데이터셋과 특징 프레임을 만들므로 같은 단일 실행 가드 안에서 돕니다.
    async with heavy_task_guard("drift_monitor_task"):
        # arq 매일 04:00 크론과 기동 따라잡기가 같은 키를 잡아 중복 검사를 막습니다.
        claim = _acquire_drift_monitor_claim()
        if claim.status == ScheduleClaimStatus.ALREADY_CLAIMED:
            logger.info("PSI 드리프트 모니터링이 이미 실행 중이어서 건너뜁니다.")
            return {"status": "skipped", "reason": "already_running"}
        if not claim.acquired:
            logger.warning(
                "Redis 접근 불가로 PSI 드리프트 모니터링 선점 없이 진행합니다 (key=%s, status=%s)",
                DRIFT_MONITOR_CLAIM_KEY,
                claim.status.value,
            )

        try:
            return await _run_drift_monitor(
                ctx, evaluation_window_days, registry_dir or settings.MODEL_REGISTRY_DIR
            )
        finally:
            # 성공, 실패, 예외, 취소 어느 경로로 끝나도 자기 토큰일 때만 해제합니다.
            if claim.acquired and claim.token:
                release_schedule_claim(key=DRIFT_MONITOR_CLAIM_KEY, token=claim.token)


@traced_worker_task
@_record_schedule(
    "judge_drift_monitor",
    success_statuses=frozenset({"success", "skipped", "STABLE", "DRIFT_DETECTED", "DRIFT_PENDING"}),
    skipped_statuses=frozenset({"INSUFFICIENT_DATA"}),
)
async def judge_drift_monitor_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """승격 버전의 적격심사·독소조항 분포를 주간으로 비교한다."""
    if not settings.JUDGE_DRIFT_MONITOR_ENABLED:
        logger.info("판정 엔진 주간 드리프트 감시가 비활성화되어 있어 건너뜁니다.")
        return {"status": "skipped", "reason": "disabled"}

    claim = _acquire_judge_drift_claim()
    if claim.status == ScheduleClaimStatus.ALREADY_CLAIMED:
        logger.info("판정 엔진 주간 드리프트 감시가 이미 실행 중이어서 건너뜁니다.")
        return {"status": "skipped", "reason": "already_running"}
    if not claim.acquired:
        logger.warning(
            "Redis 접근 불가로 판정 드리프트 선점 없이 진행합니다 (key=%s, status=%s)",
            JUDGE_DRIFT_CLAIM_KEY,
            claim.status.value,
        )

    try:
        evaluation_end = _judge_drift_window_end(utcnow())
        state_path = Path(settings.JUDGE_DRIFT_STATE_PATH)
        result = await asyncio.to_thread(
            _run_judge_drift_monitor_thread,
            state_path,
            evaluation_end,
        )
        if result.get("status") == "DRIFT_DETECTED" and not result.get("alert_sent"):
            await notify(
                "판정 엔진 주간 드리프트 경보",
                _judge_drift_notification_lines(result),
                level="warning",
            )
            await asyncio.to_thread(mark_alert_sent, state_path, str(result["window_key"]))
            result["alert_sent"] = True
        return result
    finally:
        if claim.acquired and claim.token:
            release_schedule_claim(key=JUDGE_DRIFT_CLAIM_KEY, token=claim.token)


def _resolve_drift_monitor_targets() -> tuple[dict[str, str], dict[str, str]]:
    """드리프트 감시 대상과 미서빙 분야를 서빙 매핑에서 파생합니다.

    감시 대상은 실제로 서빙하는 분야뿐입니다. 학습 매핑(CATEGORY_MODEL_NAMES)에만
    있고 서빙 매핑(CATEGORY_DEFAULT_MODELS)에 없는 분야는 대응하는 서빙 경로가
    없으므로 그 baseline 을 읽지 않습니다. 두 매핑의 모델 이름이 어긋나면
    승격이 한쪽에만 반영된 상태이므로 경고를 남기고 서빙 이름을 씁니다.

    반환값은 (감시 대상 {분야: 서빙 모델 이름}, 미서빙 분야 {분야: 사유}) 입니다.
    """
    targets: dict[str, str] = {}
    not_served: dict[str, str] = {}

    for category, served_model_name in sorted(CATEGORY_DEFAULT_MODELS.items()):
        training_model_name = CATEGORY_MODEL_NAMES.get(category)
        if training_model_name and training_model_name != served_model_name:
            logger.warning(
                "카테고리 %s 의 서빙 모델 이름(%s)과 학습 모델 이름(%s)이 다릅니다. "
                "서빙 이름으로 감시합니다.",
                category,
                served_model_name,
                training_model_name,
            )
        targets[category] = served_model_name

    for category in sorted(CATEGORY_MODEL_NAMES):
        if category in CATEGORY_DEFAULT_MODELS:
            continue
        reason = (
            "서빙 매핑(CATEGORY_DEFAULT_MODELS)에 없는 분야라 드리프트 감시 대상이 아닙니다 "
            f"(학습 모델 {CATEGORY_MODEL_NAMES[category]})."
        )
        not_served[category] = reason
        logger.info("카테고리 %s 는 감시하지 않습니다. %s", category, reason)

    return targets, not_served


async def _run_drift_monitor(
    ctx: dict[str, Any],
    evaluation_window_days: int,
    registry_dir: str,
) -> dict[str, Any]:
    """선점을 획득한 뒤 실행되는 PSI 드리프트 검사 본문입니다."""
    logger.info("PSI 드리프트 모니터링 태스크 시작 (평가 윈도우=%d일)", evaluation_window_days)
    results: dict[str, Any] = {}
    has_failure = False

    try:
        targets, not_served = _resolve_drift_monitor_targets()
        for category, reason in not_served.items():
            results[category] = {
                "status": "not_served",
                "reason": reason,
                "category": category,
            }

        for category, model_name in targets.items():
            baseline_dir = Path(registry_dir) / model_name / "baseline"

            baseline_dist = await asyncio.to_thread(load_baseline_distributions, baseline_dir)
            # baseline 부재 모델(아티팩트 미적재 시)은 예외 없이 건너뜁니다. 거짓 드리프트를
            # 보고하지 않고 INSUFFICIENT_DATA로 기록한 뒤 다음 카테고리로 계속합니다.
            if not baseline_dist:
                logger.info(
                    "카테고리 %s (%s)의 baseline 분포 아티팩트가 없습니다 (%s). 판정 보류.",
                    category,
                    model_name,
                    baseline_dir,
                )
                insufficient_summary: dict[str, Any] = {
                    "reason": f"Baseline 분포 아티팩트가 없습니다 ({baseline_dir}).",
                    "category": category,
                    "model_name": model_name,
                }
                await asyncio.to_thread(
                    _record_drift_log,
                    trigger_source="drift_monitor",
                    champion_version=model_name,
                    baseline_version="-",
                    status="INSUFFICIENT_DATA",
                    metrics_summary=insufficient_summary,
                )
                results[category] = {
                    "status": "skipped",
                    "reason": "no_baseline",
                    "category": category,
                    "model_name": model_name,
                }
                continue

            try:
                # 최근 데이터셋 수집 (Single Source of Truth features.py 사용)
                # 평가 윈도우 [now - evaluation_window_days, now) 반열림 구간 적용 (개찰일 기준 start_at 이상, end_at 미만)
                # 모니터링 경로는 persist=False 로 운영 Parquet 덮어쓰기 방지
                now = kst_now(utcnow())
                start_at = now - timedelta(days=evaluation_window_days)
                end_at = now

                drift_verdict = await asyncio.to_thread(
                    _compute_drift_assessment_thread,
                    category,
                    start_at,
                    end_at,
                    baseline_dist,
                    evaluation_window_days,
                )

                if drift_verdict is None:
                    insufficient_summary = {
                        "reason": (
                            f"카테고리 {category}에 대한 최근 평가 데이터가 없습니다 "
                            f"(평가 윈도우={evaluation_window_days}일, 구간: [{start_at.isoformat()}, {end_at.isoformat()}))."
                        ),
                        "category": category,
                        "model_name": model_name,
                        "recent_samples": 0,
                        "evaluation_window_days": evaluation_window_days,
                    }
                    await asyncio.to_thread(
                        _record_drift_log,
                        trigger_source="drift_monitor",
                        champion_version=model_name,
                        baseline_version=baseline_dist.get("model_version", "-"),
                        status="INSUFFICIENT_DATA",
                        metrics_summary=insufficient_summary,
                    )
                    results[category] = {
                        "status": "INSUFFICIENT_DATA",
                        "category": category,
                        "model_name": model_name,
                        "samples": 0,
                    }
                    continue

                # 겹치지 않는 직전 창의 창 드리프트 여부로 지속성 조건을 적용합니다.
                # 창 드리프트가 아니면 직전 창 값이 상태를 바꾸지 않아 조회를 생략합니다.
                previous_window_drift: bool | None = None
                if drift_verdict["status"] == "DRIFT_DETECTED":
                    previous_window_drift = await asyncio.to_thread(
                        _previous_window_drift,
                        model_name,
                        now,
                        evaluation_window_days,
                    )
                drift_verdict = apply_drift_persistence(drift_verdict, previous_window_drift)

                # retrain_logs 에 기록
                await asyncio.to_thread(
                    _record_drift_log,
                    trigger_source="drift_monitor",
                    champion_version=model_name,
                    baseline_version=baseline_dist.get("model_version", "-"),
                    status=drift_verdict["status"],
                    metrics_summary=drift_verdict,
                )

                results[category] = {
                    "status": drift_verdict["status"],
                    "category": category,
                    "model_name": model_name,
                    "baseline_version": baseline_dist.get("model_version", "-"),
                    "samples": drift_verdict["recent_samples"],
                    "drift_feature_count": drift_verdict["drift_feature_count"],
                    "drift_features": drift_verdict["drift_features"],
                    "window_drift": drift_verdict.get("window_drift"),
                    "by_subgroup": drift_verdict.get("by_subgroup"),
                    "drift_subgroup_type": drift_verdict.get("drift_subgroup_type"),
                }

                # 드리프트 감지 시 알림 발신. 자동 재학습은 설정이 켜진 경우에만
                # 간격과 선점 키를 확인한 뒤 큐에 한 번 요청합니다(승격은 수동 유지).
                if drift_verdict["status"] == "DRIFT_DETECTED":
                    await notify_drift_detected(
                        model_name=model_name,
                        model_version=baseline_dist.get("model_version", "-"),
                        drift_features=drift_verdict["drift_features"],
                        total_features_checked=drift_verdict["total_features_checked"],
                        evaluation_window_days=evaluation_window_days,
                        baseline_version=baseline_dist.get("model_version", "-"),
                        recent_samples=drift_verdict["recent_samples"],
                        drift_by_subgroup=drift_verdict.get("by_subgroup"),
                        drift_subgroup_type=drift_verdict.get("drift_subgroup_type"),
                    )
                    results[category]["retrain_request"] = await _request_drift_retrain(
                        ctx, category
                    )

            except Exception as cat_exc:
                logger.exception("카테고리 %s 드리프트 검사 실패", category)
                has_failure = True
                results[category] = {
                    "status": "failed",
                    "category": category,
                    **safe_error(cat_exc),
                }
                # 실패는 결과 dict 에만 남으면 아무도 보지 못합니다. 알림 발신이
                # 실패해도 나머지 카테고리 검사는 계속 돌아야 하므로 삼킵니다.
                try:
                    await notify_task_failure(
                        "drift_monitor_task",
                        summarize_error(cat_exc),
                        detail=f"카테고리 {category} ({model_name})",
                    )
                except Exception as notify_exc:
                    logger.warning(
                        "카테고리 %s 드리프트 실패 알림 발신 실패: %s", category, notify_exc
                    )

    except Exception as exc:
        logger.exception("PSI 드리프트 모니터링 스케줄 실패")
        await notify_task_failure("PSI 드리프트 모니터링", summarize_error(exc))
        raise

    outcome: dict[str, Any] = {
        "status": (
            "failed"
            if has_failure
            and not any(
                r.get("status")
                in ("STABLE", "DRIFT_DETECTED", "DRIFT_PENDING", "INSUFFICIENT_DATA", "skipped")
                for r in results.values()
            )
            else ("partial_failure" if has_failure else "success")
        ),
        "trigger_source": "drift_monitor",
        "categories": results,
    }
    return outcome


# --------------------------------------------------------------------------- #
# 수집 스케줄 공통 Redis 원자 claim 및 기동 시 따라잡기 (Startup Catch-up)
# --------------------------------------------------------------------------- #

SCHEDULE_COLLECTION_CLAIM_KEY = "bidbox:schedule:collection_claim"
SCHEDULE_CATCHUP_COOLDOWN_KEY = "bidbox:schedule:catchup_cooldown"
CATCHUP_LAST_ATTEMPT_KEY = SCHEDULE_CATCHUP_COOLDOWN_KEY
CATCHUP_LEDGER_KEY = "bidbox:schedule:catchup_ledger"
CATCHUP_LEDGER_TTL_SECONDS = 7 * 24 * 60 * 60
# 첫 실패는 즉시 알리고, 이어지는 실패는 이 횟수마다 다시 알립니다.
CATCHUP_FAILURE_ALERT_REPEAT_EVERY = 3

# 스케줄 작업별 cron 타임아웃(초). worker.py 의 cron 등록과 따라잡기 태스크 등록,
# 그리고 선점 TTL·양보 시간이 모두 이 상수를 파생원으로 씁니다. 한 곳만 고치면
# 나머지가 함께 움직여, 양보·TTL 이 cron 타임아웃과 어긋나지 않습니다.
WEEKLY_RETRAIN_JOB_TIMEOUT_SECONDS = 10800
DRIFT_MONITOR_JOB_TIMEOUT_SECONDS = 3600
JUDGE_DRIFT_JOB_TIMEOUT_SECONDS = 3600
RESULT_COVERAGE_JOB_TIMEOUT_SECONDS = 3600

# 선점 TTL 하한(초). 어떤 스케줄이든 잡 타임아웃 이상으로 선점을 유지해, 잡이 도는
# 동안 선점이 만료되어 같은 작업이 겹쳐 도는 일을 막습니다.
SCHEDULE_CLAIM_MIN_TTL_SECONDS = 10800

# arq 월요일 03:00 크론과 기동 따라잡기가 함께 쓰는 단일 선점 키입니다.
WEEKLY_RETRAIN_CLAIM_KEY = "bidbox:schedule:weekly_retrain_claim"
WEEKLY_RETRAIN_CLAIM_TTL_SECONDS = max(
    WEEKLY_RETRAIN_JOB_TIMEOUT_SECONDS, SCHEDULE_CLAIM_MIN_TTL_SECONDS
)
WEEKLY_RETRAIN_CATCHUP_JOB_NAME = "run_weekly_retrain_catchup_task"
WEEKLY_RETRAIN_CATCHUP_JOB_ID = "weekly-retrain-catchup-startup"

# 드리프트 감지 재학습 요청은 같은 카테고리·같은 날 중복 적재를 막고,
# 실행 시 run_retrain_category_fanout 이 주간 재학습과 같은 선점 키를 공유합니다.
DRIFT_RETRAIN_JOB_NAME = "drift_retrain_task"
DRIFT_RETRAIN_JOB_ID_PREFIX = "drift-retrain-request"
DRIFT_RETRAIN_REQUEST_KEY_PREFIX = "bidbox:schedule:drift_retrain_request"
DRIFT_RETRAIN_REQUEST_DEDUPE_TTL_SECONDS = 20 * 60 * 60

# 다음 주간 슬롯이 잡 타임아웃 이내로 임박하면 따라잡기는 크론에 양보합니다.
WEEKLY_RETRAIN_YIELD_BEFORE_SLOT_SECONDS = WEEKLY_RETRAIN_JOB_TIMEOUT_SECONDS

# 주간 재학습 크론과 같은 시각(월요일 03:00). arq cron 과 동일한 프로세스 로컬 시각 기준입니다.
WEEKLY_RETRAIN_WEEKDAY = 0
WEEKLY_RETRAIN_HOUR = 3
WEEKLY_RETRAIN_MINUTE = 0

# arq 매일 04:00 크론과 기동 따라잡기가 함께 쓰는 PSI 드리프트 감시 선점 키입니다.
DRIFT_MONITOR_CLAIM_KEY = "bidbox:schedule:drift_monitor_claim"
DRIFT_MONITOR_CLAIM_TTL_SECONDS = max(
    DRIFT_MONITOR_JOB_TIMEOUT_SECONDS, SCHEDULE_CLAIM_MIN_TTL_SECONDS
)
DRIFT_MONITOR_CATCHUP_JOB_NAME = "run_drift_monitor_catchup_task"
DRIFT_MONITOR_CATCHUP_JOB_ID = "drift-monitor-catchup-startup"

# 다음 드리프트 슬롯이 잡 타임아웃 이내로 임박하면 따라잡기는 크론에 양보합니다.
DRIFT_MONITOR_YIELD_BEFORE_SLOT_SECONDS = DRIFT_MONITOR_JOB_TIMEOUT_SECONDS

# 드리프트 감시 크론과 같은 시각(매일 04:00). arq cron 과 동일한 프로세스 로컬 시각 기준입니다.
DRIFT_MONITOR_HOUR = 4
DRIFT_MONITOR_MINUTE = 0

# 판정 엔진 주간 드리프트 감시는 화요일 04:20 KST 에 실행합니다.
JUDGE_DRIFT_CLAIM_KEY = "bidbox:schedule:judge_drift_claim"
JUDGE_DRIFT_CLAIM_TTL_SECONDS = max(JUDGE_DRIFT_JOB_TIMEOUT_SECONDS, SCHEDULE_CLAIM_MIN_TTL_SECONDS)
JUDGE_DRIFT_WEEKDAY = 1
JUDGE_DRIFT_HOUR = 4
JUDGE_DRIFT_MINUTE = 20

# arq 월요일 05:00 크론과 기동 따라잡기가 함께 쓰는 낙찰결과 커버리지 감시 선점 키입니다.
RESULT_COVERAGE_CLAIM_KEY = "bidbox:schedule:result_coverage_claim"
RESULT_COVERAGE_CLAIM_TTL_SECONDS = max(
    RESULT_COVERAGE_JOB_TIMEOUT_SECONDS, SCHEDULE_CLAIM_MIN_TTL_SECONDS
)
RESULT_COVERAGE_CATCHUP_JOB_NAME = "run_result_coverage_catchup_task"
RESULT_COVERAGE_CATCHUP_JOB_ID = "result-coverage-catchup-startup"
RESULT_COVERAGE_SCHEDULE_NAME = "result_coverage_monitor"

# 다음 커버리지 슬롯이 잡 타임아웃 이내로 임박하면 따라잡기는 크론에 양보합니다.
RESULT_COVERAGE_YIELD_BEFORE_SLOT_SECONDS = RESULT_COVERAGE_JOB_TIMEOUT_SECONDS

# 커버리지 감시 크론과 같은 시각(월요일 05:00)입니다.
RESULT_COVERAGE_WEEKDAY = 0
RESULT_COVERAGE_HOUR = 5
RESULT_COVERAGE_MINUTE = 0

RELEASE_SCHEDULE_CLAIM_SCRIPT = """
local val = redis.call('GET', KEYS[1])
if not val then
    return 0
end
local ok, data = pcall(cjson.decode, val)
if ok and type(data) == 'table' and data['token'] == ARGV[1] then
    return redis.call('DEL', KEYS[1])
else
    return 0
end
"""


class ScheduleClaimStatus(StrEnum):
    ACQUIRED = "acquired"
    ALREADY_CLAIMED = "already_claimed"
    REDIS_UNAVAILABLE = "redis_unavailable"
    COMMAND_ERROR = "command_error"


@dataclass(frozen=True)
class ScheduleClaimResult:
    status: ScheduleClaimStatus
    key: str
    owner: str
    ttl: int
    token: str | None = None
    detail: str | None = None
    error: str | None = None

    @property
    def acquired(self) -> bool:
        return self.status == ScheduleClaimStatus.ACQUIRED

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "acquired": self.acquired,
            "key": self.key,
            "owner": self.owner,
            "ttl": self.ttl,
            "token": self.token,
            "detail": self.detail,
            "error": self.error,
        }


_schedule_redis_conn: RedisConnection | None = None


def get_schedule_redis_conn() -> RedisConnection:
    global _schedule_redis_conn
    if _schedule_redis_conn is None:
        _schedule_redis_conn = RedisConnection(label="schedule_guard")
    return _schedule_redis_conn


def set_schedule_redis_conn(conn: RedisConnection | None) -> None:
    global _schedule_redis_conn
    _schedule_redis_conn = conn


def get_schedule_claim_ttl() -> int:
    cooldown_hours = getattr(settings, "AUTOMATION_SCHEDULE_CATCHUP_COOLDOWN_HOURS", 6)
    return max(int(cooldown_hours * 3600), 60)


def acquire_schedule_claim(
    owner: str,
    *,
    key: str = SCHEDULE_COLLECTION_CLAIM_KEY,
    ttl_seconds: int | None = None,
    conn: RedisConnection | None = None,
) -> ScheduleClaimResult:
    """수집 스케줄 단일 실행을 위한 Redis SET NX EX 원자적 claim을 수행합니다.

    CacheLayer 의 로컬 fallback을 일절 사용하지 않고 RedisConnection 을 직접 사용합니다.
    Redis 가 연결되지 않거나 명령 실패 시 fail-closed 로 처리하여 작업을 시작하지 않습니다.
    """
    ttl = ttl_seconds if ttl_seconds is not None else get_schedule_claim_ttl()
    redis_conn = conn or get_schedule_redis_conn()
    client = redis_conn.client()
    if client is None:
        logger.warning(
            "[%s] Redis 연결 불가로 스케줄 실행 claim을 획득하지 못했습니다 (fail-closed, key=%s)",
            owner,
            key,
        )
        return ScheduleClaimResult(
            status=ScheduleClaimStatus.REDIS_UNAVAILABLE,
            key=key,
            owner=owner,
            ttl=ttl,
            token=None,
            detail="Redis 연결이 불가능하여 스케줄 실행 claim을 획득할 수 없습니다.",
            error="Redis client unavailable",
        )

    now_iso = utcnow().isoformat()
    token = uuid.uuid4().hex
    payload = json.dumps(
        {"owner": owner, "token": token, "claimed_at": now_iso, "ttl": ttl},
        ensure_ascii=False,
    )
    try:
        acquired = bool(client.set(key, payload, ex=ttl, nx=True))
    except Exception as exc:
        redis_conn.invalidate(exc)
        logger.warning(
            "[%s] Redis claim 명령 실패 (fail-closed, key=%s): %s",
            owner,
            key,
            exc,
        )
        return ScheduleClaimResult(
            status=ScheduleClaimStatus.COMMAND_ERROR,
            key=key,
            owner=owner,
            ttl=ttl,
            token=None,
            detail=f"Redis claim 명령 실행 중 오류가 발생했습니다: {summarize_error(exc)}",
            error=summarize_error(exc),
        )

    if not acquired:
        logger.info(
            "[%s] 스케줄 실행 claim이 이미 존재하여 건너뜁니다 (key=%s)",
            owner,
            key,
        )
        return ScheduleClaimResult(
            status=ScheduleClaimStatus.ALREADY_CLAIMED,
            key=key,
            owner=owner,
            ttl=ttl,
            token=None,
            detail="이미 다른 스케줄 또는 워커가 실행 claim을 획득했습니다.",
        )

    logger.info(
        "[%s] 스케줄 실행 claim 획득 성공 (key=%s, ttl=%d초)",
        owner,
        key,
        ttl,
    )
    return ScheduleClaimResult(
        status=ScheduleClaimStatus.ACQUIRED,
        key=key,
        owner=owner,
        ttl=ttl,
        token=token,
        detail="스케줄 실행 claim 획득 성공",
    )


def release_schedule_claim(
    key: str = SCHEDULE_COLLECTION_CLAIM_KEY,
    token: str | None = None,
    *,
    conn: RedisConnection | None = None,
) -> bool:
    """소유 토큰이 일치하는 경우에만 Redis Lua 스크립트로 원자적 claim 해제를 수행합니다.

    GET 후 DEL 조합이 아닌 단일 원자 연산으로, 이전 실행이 TTL 경과 후 생성된 후속 실행의
    새 claim을 잘못 삭제하는 경합(stale owner deletion)을 원천 방지합니다.
    토큰이 누락되었거나 일치하지 않으면 해제를 거부하고 후속 claim을 보존합니다.
    """
    if not token:
        logger.warning(
            "스케줄 claim 해제 건너뜀 (소유 토큰이 누락됨, key=%s)",
            key,
        )
        return False

    redis_conn = conn or get_schedule_redis_conn()
    client = redis_conn.client()
    if client is None:
        return False
    try:
        deleted = client.eval(RELEASE_SCHEDULE_CLAIM_SCRIPT, 1, key, token)
        return bool(deleted)
    except Exception as exc:
        redis_conn.invalidate(exc)
        logger.warning("스케줄 claim 해제 중 오류 발생 (key=%s): %s", key, exc)
        return False


def _as_utc(dt: datetime) -> datetime:
    """datetime 객체를 UTC aware datetime 으로 정규화합니다."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def get_latest_collection_time(db: Session | None = None) -> datetime | None:
    """야간 수집 체크포인트로 쓸 최신 collected_at 시각을 조회합니다.

    낮 시간 증분 수집이 오늘 공고를 넣으면 collected_at 이 계속 최신이 되어
    02:00 슬롯을 놓쳐도 따라잡기 판정이 돌지 않습니다. 날짜 범위 체크포인트와
    같은 기준인 오늘(KST) 0시 이전 게시 공고만 봅니다. 데이터가 없으면 None 을
    반환합니다.
    """
    from sqlalchemy import func, select

    from src.app.models.bids import BidAnnouncement

    if db is None:
        session = SessionLocal()
        own_session = True
    else:
        session = db
        own_session = False
    try:
        today_start = datetime.combine(kst_today(utcnow()), datetime.min.time())
        stmt = select(func.max(BidAnnouncement.collected_at)).where(
            BidAnnouncement.bid_ntce_dt < today_start
        )
        return session.execute(stmt).scalar()
    finally:
        if own_session:
            session.close()


# 한국은 일광절약시간이 없어 고정 +9시간을 씁니다(src.app.core.timeutil 과 같은 규약).
KST = timezone(timedelta(hours=9))


def get_latest_successful_schedule_time(
    schedule_name: str,
    db: Session | None = None,
) -> datetime | None:
    """스케줄 이름의 최신 성공 실행 시작 시각(UTC naive)을 조회합니다.

    `schedule_run_log.started_at` 은 UTC naive 이므로 그대로 비교합니다. 성공한
    행이 하나도 없으면 None 을 반환합니다. 조회 실패는 호출자가 판정에서
    제외하도록 예외를 그대로 전파합니다.

    `status` 가 `skipped` 인 행은 성공으로 세지 않습니다. 선행 실행이 claim 을
    남긴 뒤 재시도가 `already_claimed` 로 skipped 되면 `success=True` 행이 남는데,
    그 행을 그날 야간 작업의 성공으로 보면 따라잡기가 발화하지 않습니다.
    `status` 를 채우지 않은 기존 행은 계속 성공으로 봅니다.
    """
    from sqlalchemy import func, or_, select

    from src.app.models.schedule_run_log import ScheduleRunLog

    if db is None:
        session = SessionLocal()
        own_session = True
    else:
        session = db
        own_session = False
    try:
        stmt = select(func.max(ScheduleRunLog.started_at)).where(
            ScheduleRunLog.schedule_name == schedule_name,
            ScheduleRunLog.success.is_(True),
            or_(
                ScheduleRunLog.status.is_(None),
                ScheduleRunLog.status != "skipped",
            ),
        )
        return session.execute(stmt).scalar()
    finally:
        if own_session:
            session.close()


INTRADAY_COLLECT_SCHEDULE_NAME = "intraday_collect"
# 실제 회차는 30초 안팎이지만 워커 기본 job_timeout(1800초)보다 짧은 크론 타임아웃을
# 두면 공용 정책 검사(test_cron_timeout_exceeds_default_job_timeout)와 어긋납니다.
# 수집 claim TTL(1800초) 안에서 넉넉히 끝나도록 기본값과 같은 3600초를 씁니다.
INTRADAY_COLLECT_JOB_TIMEOUT_SECONDS = 3600
INTRADAY_COLLECT_CLAIM_TTL_SECONDS = 1800
INTRADAY_SEARCH_INDEX_SCHEDULE_NAME = "intraday_search_index"
INTRADAY_SEARCH_INDEX_WINDOW = timedelta(hours=24)
INTRADAY_SEARCH_INDEX_OVERLAP = timedelta(minutes=5)
_INTRADAY_SEARCH_INDEX_KST_OFFSET = timedelta(hours=9)


def _intraday_search_index_baseline(now: datetime, last_success: datetime | None) -> datetime:
    """색인 여부와 구간 시작의 기준 시각을 정합니다.

    마지막 성공 기록이 없거나, 24시간보다 오래됐거나, 미래로 보이면 24시간 전을
    기준으로 삼습니다. 조회 실패도 호출자가 None 을 넘겨 같은 기준을 씁니다.
    """
    if (
        last_success is None
        or last_success > now
        or last_success <= now - INTRADAY_SEARCH_INDEX_WINDOW
    ):
        return now - INTRADAY_SEARCH_INDEX_WINDOW
    return last_success


def _intraday_search_index_due(
    *,
    now: datetime,
    scheduled_times: list[Any],
    last_success: datetime | None,
) -> bool:
    """마지막 성공 색인 뒤 지나간 예정 시각이 있으면 색인할 때인지 판정합니다.

    주말 회차는 설정과 무관하게 항상 색인합니다. 평일에는 마지막 성공 색인이
    있었던 구간에 예정 시각이 하나라도 지나갔는지로 정하므로, 무거운 작업으로
    회차를 건너뛰거나 색인이 실패해도 다음 수집 회차가 대신 색인합니다.
    """
    now_kst = kst_now(now)
    if now_kst.weekday() >= 5:
        return True
    baseline = _intraday_search_index_baseline(now, last_success)
    day = kst_now(baseline).date()
    end_day = now_kst.date()
    while day <= end_day:
        for scheduled in scheduled_times:
            candidate_utc = (
                datetime(day.year, day.month, day.day, scheduled.hour, scheduled.minute)
                - _INTRADAY_SEARCH_INDEX_KST_OFFSET
            )
            if baseline < candidate_utc <= now:
                return True
        day += timedelta(days=1)
    return False


def _intraday_search_index_since(
    *,
    now: datetime,
    last_success: datetime | None,
) -> datetime:
    """색인 구간의 시작 시각을 정합니다.

    마지막 성공 색인의 시작 시각에서 약간 겹치게 앞당겨 경계에 걸린 공고를
    놓치지 않게 합니다. 성공 기록이 없거나 24시간보다 오래됐거나 읽지 못하면
    24시간 전으로 잡습니다.
    """
    if (
        last_success is None
        or last_success > now
        or last_success <= now - INTRADAY_SEARCH_INDEX_WINDOW
    ):
        return now - INTRADAY_SEARCH_INDEX_WINDOW
    return last_success - INTRADAY_SEARCH_INDEX_OVERLAP


def _intraday_collect_thread(
    today: str,
    collected_since: datetime,
) -> dict[str, Any]:
    """오늘 공고 수집과 이번 회차 색인 반영을 스레드 전용 세션에서 수행합니다.

    collect_bids 는 async 지만 동기 Session 으로 배치 적재를 하고, 색인 동기화도
    동기 경로입니다. 관리 API 처럼 스레드 전용 이벤트 루프에서 돌려 워커 루프를
    막지 않습니다. Session 은 생성한 스레드 안에서만 쓰고 닫습니다. 계수기는
    이 스레드의 컨텍스트에서 열어 collect_bids 의 모든 HTTP 요청만 셉니다.
    """
    session = SessionLocal()
    try:
        with api_call_counter() as counter:
            collect_started = time.perf_counter()
            metrics = asyncio.run(
                collect_bids(
                    session,
                    start_date=today,
                    end_date=today,
                    fetch_type="announce",
                    refresh_aggregates=False,
                )
            )
            collect_seconds = time.perf_counter() - collect_started
        indexed = {"announcements": 0, "results": 0}
        sync_seconds = 0.0
        scheduled_times = settings.intraday_search_index_sync_times
        should_index = True
        index_since = collected_since
        last_success: datetime | None = None
        if scheduled_times:
            try:
                last_success = get_latest_successful_schedule_time(
                    INTRADAY_SEARCH_INDEX_SCHEDULE_NAME, session
                )
            except Exception as exc:
                logger.warning(
                    "검색 색인 마지막 성공 시각 조회 실패, 24시간 전부터 색인합니다: %s",
                    summarize_error(exc),
                )
                last_success = None
            should_index = _intraday_search_index_due(
                now=collected_since,
                scheduled_times=scheduled_times,
                last_success=last_success,
            )
            if should_index:
                index_since = _intraday_search_index_since(
                    now=collected_since,
                    last_success=last_success,
                )
        if settings.MEILI_ENABLED and should_index:
            from src.app.services.search_index import sync_search_index

            sync_started_at = utcnow() if scheduled_times else collected_since
            sync_started = time.perf_counter()
            indexed = sync_search_index(session, collected_since=index_since)
            sync_seconds = time.perf_counter() - sync_started
            if scheduled_times:
                sync_finished_at = utcnow()
                from src.tasks.worker import record_schedule_success_with_times

                record_schedule_success_with_times(
                    INTRADAY_SEARCH_INDEX_SCHEDULE_NAME,
                    started_at=sync_started_at,
                    finished_at=sync_finished_at,
                )
        pending_core4: int | None = None
        if _judge_after_intraday_enabled():
            try:
                pending_core4 = _count_pending_core4_candidates(session)
            except Exception as exc:
                logger.warning(
                    "낮 수집 뒤 4개 업종 판정 후보(낙030022·낙030004 포함) 계수 실패: %s",
                    summarize_error(exc),
                )
        return {
            "collect": metrics,
            "indexed": indexed,
            "api_requests": counter.requests,
            "api_rate_limited": counter.rate_limited,
            "collect_seconds": round(collect_seconds, 2),
            "sync_seconds": round(sync_seconds, 2),
            "pending_core4_candidates": pending_core4,
        }
    finally:
        session.close()


def _judge_after_intraday_enabled() -> bool:
    """낮 증분 수집 뒤 판정 이어 실행 플래그(환경변수, 기본 켜짐)."""
    raw = os.environ.get("JUDGE_AFTER_INTRADAY_COLLECT_ENABLED")
    if raw is None:
        return True
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _count_pending_core4_candidates(session: Any) -> int:
    """수집 세션으로 현 규칙 버전 미판정 4개 업종 후보(추가 유형 포함) 수를 셉니다."""
    from src.tasks.judge_daily_task import count_pending_core4_candidates

    counts = count_pending_core4_candidates(session)
    return int(counts.get("pending") or 0)


def _judge_after_intraday_job_id(now: datetime | None = None) -> str:
    """같은 KST 시간대 연결 실행이 하나만 대기열에 남도록 결정적 잡 ID 를 만듭니다."""
    moment = now or utcnow()
    return f"judge_after_intraday:{kst_now(moment).strftime('%Y%m%d%H')}"


async def _enqueue_judge_after_intraday_collect(
    ctx: dict[str, Any],
    *,
    collect_status: str,
    pending_candidates: int | None,
) -> dict[str, Any]:
    """낮 수집 뒤 새 4개 업종 후보가 있으면 판정 작업을 큐에 넣습니다.

    판정은 별도 Arq 작업으로 넣어 실패·지연이 수집 결과에 영향을 주지 않게 하고,
    중복 실행은 `judge_daily_task` 의 기존 claim 잠금이 막습니다.
    """
    if not _judge_after_intraday_enabled():
        return {"status": "skipped", "reason": "disabled"}
    if collect_status == "failed":
        return {"status": "skipped", "reason": "collect_failed"}
    if pending_candidates is None:
        logger.warning("낮 수집 뒤 4개 업종 판정 후보 수를 얻지 못해 판정 이어 실행을 건너뜁니다")
        return {"status": "failed", "reason": "count_failed"}
    pending = int(pending_candidates)
    if pending <= 0:
        return {"status": "skipped", "reason": "no_pending_candidates", "pending": 0}
    redis = ctx.get("redis") if isinstance(ctx, dict) else None
    enqueue_job = getattr(redis, "enqueue_job", None)
    if redis is None or enqueue_job is None:
        return {"status": "skipped", "reason": "no_arq_redis", "pending": pending}
    from src.tasks.judge_daily_task import JUDGE_DAILY_JOB_NAME

    job_id = _judge_after_intraday_job_id()
    try:
        job = await enqueue_job(JUDGE_DAILY_JOB_NAME, _job_id=job_id)
    except Exception as exc:
        logger.warning("일일 판정 작업 큐 적재 실패: %s", summarize_error(exc))
        return {
            "status": "failed",
            "reason": "enqueue_failed",
            "pending": pending,
            **safe_error(exc),
        }
    if job is None:
        logger.info(
            "같은 시간대 일일 판정 작업이 이미 대기열에 있어 새로 넣지 않습니다: %s", job_id
        )
        return {
            "status": "skipped",
            "reason": "duplicate_job_id",
            "pending": pending,
            "job_id": job_id,
        }
    return {
        "status": "enqueued",
        "pending": pending,
        "job_id": getattr(job, "job_id", job_id) or job_id,
    }


@traced_worker_task
@_record_schedule(INTRADAY_COLLECT_SCHEDULE_NAME)
async def intraday_collect_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """오늘(KST) 입찰공고만 증분 수집해 검색 색인에 반영합니다.

    낙찰·개찰 결과, KB 재구축, 대시보드 집계 재계산은 하지 않습니다. 무거운
    작업이 도는 중이면 대기하지 않고 건너뛰며, 야간 수집·따라잡기와 같은 수집
    claim 키를 공유해 서로 겹치지 않습니다.
    """
    if not settings.INTRADAY_COLLECT_ENABLED:
        logger.info("낮 시간 증분 수집이 비활성화되어 있어 건너뜁니다.")
        return {"status": "skipped", "reason": "disabled"}

    from src.tasks.worker import get_heavy_task_lock, heavy_task_guard

    if get_heavy_task_lock().locked():
        logger.info("무거운 작업이 실행 중이라 낮 시간 증분 수집을 건너뜁니다.")
        return {"status": "skipped", "reason": "heavy_task_running"}

    claim = await asyncio.to_thread(
        acquire_schedule_claim,
        INTRADAY_COLLECT_SCHEDULE_NAME,
        key=SCHEDULE_COLLECTION_CLAIM_KEY,
        ttl_seconds=INTRADAY_COLLECT_CLAIM_TTL_SECONDS,
    )
    if not claim.acquired:
        logger.info(
            "낮 시간 증분 수집 실행 건너뜀 (claim status=%s, key=%s)",
            claim.status.value,
            claim.key,
        )
        return {
            "status": "skipped",
            "reason": claim.status.value,
            "claim": claim.to_dict(),
        }

    started_at = utcnow()
    started_monotonic = time.monotonic()
    today = kst_today(started_at).strftime("%Y%m%d")
    try:
        async with heavy_task_guard(INTRADAY_COLLECT_SCHEDULE_NAME):
            result = await asyncio.to_thread(
                _intraday_collect_thread,
                today,
                started_at,
            )
    except Exception as exc:
        logger.exception("낮 시간 증분 수집 실패")
        return {"status": "failed", "start_date": today, **safe_error(exc)}
    finally:
        await asyncio.to_thread(release_schedule_claim, claim.key, token=claim.token)

    # 적재가 있었을 때만 collect_bids 가 RAG 집계 캐시를 비웁니다. 비운 직후에
    # 자주 묻는 시·도 통계를 다시 채워, 낮 시간대 첫 질문이 콜드 미스로 1분을
    # 기다리지 않게 합니다. 예열은 수집 태스크 안에서 직접 돌리지 않고 arq 큐에
    # 넣어, 수집 시험이 운영 DB 세션과 Redis 선점 키를 건드리지 않게 합니다.
    warm_outcome: dict[str, Any] | None = None
    if int(result["collect"].get("total_records") or 0) > 0:
        warm_outcome = await _enqueue_rag_stats_warm(ctx)

    metrics = result["collect"]
    indexed = result.get("indexed") or {}
    collect_status = str(metrics.get("status") or "failed")
    if collect_status not in ("success", "partial_success", "failed"):
        collect_status = "failed"
    outcome: dict[str, Any] = {
        "status": collect_status,
        "start_date": today,
        "announcement_count": int(metrics.get("announcement_count") or 0),
        "license_limit_count": int(metrics.get("license_limit_count") or 0),
        "participation_region_count": int(metrics.get("participation_region_count") or 0),
        "indexed": indexed,
        "api_requests": int(result.get("api_requests") or 0),
        "api_rate_limited": int(result.get("api_rate_limited") or 0),
        "collect_seconds": float(result.get("collect_seconds") or 0.0),
        "sync_seconds": float(result.get("sync_seconds") or 0.0),
        "elapsed_seconds": round(time.monotonic() - started_monotonic, 2),
    }
    if metrics.get("status") == "error":
        outcome["error"] = metrics.get("message")
    if warm_outcome is not None:
        outcome["rag_stats_warm"] = warm_outcome
    judge_outcome: dict[str, Any] | None = None
    try:
        judge_outcome = await _enqueue_judge_after_intraday_collect(
            ctx,
            collect_status=collect_status,
            pending_candidates=result.get("pending_core4_candidates"),
        )
    except Exception as exc:
        logger.warning("일일 판정 이어 실행 처리 실패: %s", summarize_error(exc))
        judge_outcome = {"status": "failed", "reason": "hook_failed", **safe_error(exc)}
    outcome["judge_daily"] = judge_outcome
    logger.info(
        "낮 시간 증분 수집 완료: 공고 %s건, 색인 %s건, API 요청 %s회(429 %s회), 수집 %.1f초, 색인 %.1f초",
        outcome["announcement_count"],
        indexed.get("announcements", 0),
        outcome["api_requests"],
        outcome["api_rate_limited"],
        outcome["collect_seconds"],
        outcome["sync_seconds"],
    )
    return outcome


def build_catchup_ledger(
    *,
    status: str,
    reason: str,
    details: dict[str, Any] | None = None,
    executed: list[dict[str, Any]] | None = None,
    failed: list[dict[str, Any]] | None = None,
    skipped: list[dict[str, Any]] | None = None,
    consecutive_failures: int | None = None,
) -> dict[str, Any]:
    """따라잡기 원장 본문을 표준 필드로 만듭니다.

    대상(targets), 실행(executed), 실패(failed), 건너뜀(skipped)을 구분합니다.
    """
    details = details or {}
    target_name = details.get("target_task") or "schedule_catchup"
    targets = [{"name": target_name, "reason": reason}]
    if skipped is None and status == "skipped":
        skipped = [{"name": target_name, "reason": reason}]
    ledger: dict[str, Any] = {
        "status": status,
        "reason": reason,
        "targets": targets,
        "executed": list(executed or []),
        "failed": list(failed or []),
        "skipped": list(skipped or []),
        "details": details,
    }
    if consecutive_failures is not None:
        ledger["consecutive_failures"] = consecutive_failures
    return ledger


def _previous_catchup_failure_count(previous_ledger: dict[str, Any] | None) -> int:
    if not isinstance(previous_ledger, dict):
        return 0
    if previous_ledger.get("status") not in {"failed", "cancelled"}:
        return 0
    try:
        return max(int(previous_ledger.get("consecutive_failures") or 0), 1)
    except (TypeError, ValueError):
        return 1


def should_alert_catchup_failure(consecutive_failures: int) -> bool:
    return consecutive_failures == 1 or (
        consecutive_failures % CATCHUP_FAILURE_ALERT_REPEAT_EVERY == 0
    )


async def _build_catchup_failure_ledger(
    *,
    previous_ledger: dict[str, Any] | None,
    target_task: str,
    status: str,
    reason: str,
    error: str,
    details: dict[str, Any],
) -> dict[str, Any]:
    consecutive_failures = _previous_catchup_failure_count(previous_ledger) + 1
    ledger = build_catchup_ledger(
        status=status,
        reason=reason,
        details=details,
        failed=[{"name": target_task, "error": error}],
        consecutive_failures=consecutive_failures,
    )
    if should_alert_catchup_failure(consecutive_failures):
        try:
            await notify_schedule_catchup_failure(
                target_task=target_task,
                status=status,
                reason=reason,
                error=error,
                consecutive_failures=consecutive_failures,
                repeat_every=CATCHUP_FAILURE_ALERT_REPEAT_EVERY,
                details=details,
            )
        except Exception as exc:
            logger.warning("스케줄 따라잡기 실패 알림 발신 실패: %s", exc)
    return ledger


def _parse_catchup_payload(raw: Any) -> dict[str, Any] | None:
    if not raw:
        return None
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def record_catchup_attempt(
    attempt_time: datetime | None = None,
    *,
    key: str = SCHEDULE_CATCHUP_COOLDOWN_KEY,
    ttl_seconds: int | None = None,
    conn: RedisConnection | None = None,
    ledger: dict[str, Any] | None = None,
    nx: bool = False,
    apply_cooldown: bool = True,
) -> bool:
    """따라잡기 원장과 재시작 루프 방어용 쿨다운을 같은 경로로 기록합니다.

    apply_cooldown 이 참이면 쿨다운 키를 갱신합니다. nx=True 이면 SET NX 로
    단일 실행을 선점하며, 키가 이미 있으면 False 를 돌려 원장을 덮지 않습니다.
    원장 키는 쿨다운보다 길게 남겨 사후 누락 확인에 씁니다.
    """
    ttl = ttl_seconds if ttl_seconds is not None else get_schedule_claim_ttl()
    redis_conn = conn or get_schedule_redis_conn()
    client = redis_conn.client()
    if client is None:
        logger.warning(
            "Redis 연결 불가로 catch-up 쿨다운 키를 기록하지 못했습니다 (key=%s)",
            key,
        )
        return False

    ts = attempt_time or utcnow()
    payload_obj: dict[str, Any] = {
        "attempted_at": ts.isoformat(),
        "ttl": ttl,
    }
    if ledger:
        payload_obj.update(ledger)
    payload = json.dumps(payload_obj, ensure_ascii=False)
    try:
        if apply_cooldown:
            result = client.set(key, payload, ex=ttl, nx=nx)
            if nx and not result:
                return False
        client.set(CATCHUP_LEDGER_KEY, payload, ex=max(ttl, CATCHUP_LEDGER_TTL_SECONDS))
        logger.info(
            "catch-up 쿨다운 키 기록 완료 (key=%s, ttl=%d초)",
            key,
            ttl,
        )
        return True
    except Exception as exc:
        redis_conn.invalidate(exc)
        logger.warning("catch-up 쿨다운 키 기록 중 오류 발생 (key=%s): %s", key, exc)
        return False


def load_catchup_ledger(
    conn: RedisConnection | None = None,
) -> dict[str, Any] | None:
    """따라잡기 원장을 읽습니다. 원장 키가 없으면 쿨다운 키 페이로드로 되돌립니다."""
    redis_conn = conn or get_schedule_redis_conn()
    client = redis_conn.client()
    if client is None:
        return None
    try:
        payload = _parse_catchup_payload(client.get(CATCHUP_LEDGER_KEY))
        if payload is not None:
            return payload
        return _parse_catchup_payload(client.get(SCHEDULE_CATCHUP_COOLDOWN_KEY))
    except Exception as exc:
        redis_conn.invalidate(exc)
        logger.warning("따라잡기 원장 조회 중 오류 발생: %s", exc)
        return None


def is_catchup_in_cooldown(
    conn: RedisConnection | None = None,
    key: str = SCHEDULE_CATCHUP_COOLDOWN_KEY,
) -> tuple[bool, str | None]:
    """쿨다운 키를 확인하여 쿨다운 상태 여부와 마지막 시도 시각(ISO 문자열)을 반환합니다.

    CacheLayer 의 로컬 fallback을 사용하지 않고 RedisConnection 으로 직접 확인합니다.
    """
    redis_conn = conn or get_schedule_redis_conn()
    client = redis_conn.client()
    if client is None:
        return False, None
    try:
        raw = client.get(key)
        if not raw:
            return False, None
        data = json.loads(raw)
        if isinstance(data, dict):
            attempted = data.get("attempted_at") or data.get("claimed_at")
            return True, attempted
        return True, str(data)
    except Exception as exc:
        redis_conn.invalidate(exc)
        logger.warning("스케줄 쿨다운 상태 확인 중 오류 발생: %s", exc)
        return False, None


def resolve_schedule_timezone(tz: tzinfo | None = None) -> tzinfo:
    """크론 슬롯을 해석할 타임존을 반환합니다.

    기본값은 arq cron 이 발화하는 기준과 같은 프로세스 로컬 타임존입니다.
    """
    if tz is not None:
        return tz
    return datetime.now().astimezone().tzinfo or UTC


def previous_cron_slot(
    now: datetime,
    hour: int,
    minute: int = 0,
    *,
    weekday: int | None = None,
    tz: tzinfo | None = None,
) -> datetime:
    """기준 시각 이전의 가장 최근 크론 슬롯을 UTC aware datetime 으로 계산합니다.

    슬롯 시각은 tz 기준 벽시계 시각으로 해석합니다. weekday 는 월요일=0 이며
    None 이면 매일 슬롯입니다. tz 기본값은 프로세스 로컬 타임존(arq cron 기준)입니다.
    """
    slot_tz = resolve_schedule_timezone(tz)
    reference = _as_utc(now).astimezone(slot_tz)
    candidate = reference.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if weekday is None:
        if candidate > reference:
            candidate -= timedelta(days=1)
    else:
        candidate -= timedelta(days=(candidate.weekday() - weekday) % 7)
        if candidate > reference:
            candidate -= timedelta(days=7)
    return candidate.astimezone(UTC)


def next_cron_slot(
    now: datetime,
    hour: int,
    minute: int = 0,
    *,
    weekday: int | None = None,
    tz: tzinfo | None = None,
) -> datetime:
    """기준 시각 이후의 가장 가까운 크론 슬롯을 UTC aware datetime 으로 계산합니다.

    슬롯 시각은 tz 기준 벽시계 시각으로 해석합니다. weekday 는 월요일=0 이며
    None 이면 매일 슬롯입니다. tz 기본값은 프로세스 로컬 타임존(arq cron 기준)입니다.
    """
    slot_tz = resolve_schedule_timezone(tz)
    reference = _as_utc(now).astimezone(slot_tz)
    candidate = reference.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if weekday is None:
        if candidate <= reference:
            candidate += timedelta(days=1)
    else:
        candidate += timedelta(days=(weekday - candidate.weekday()) % 7)
        if candidate <= reference:
            candidate += timedelta(days=7)
    return candidate.astimezone(UTC)


def get_latest_weekly_retrain_time(db: Session | None = None) -> datetime | None:
    """retrain_logs 에서 trigger_source='weekly_schedule' 인 최신 created_at 을 조회합니다."""
    from sqlalchemy import func, select

    if db is None:
        session = SessionLocal()
        own_session = True
    else:
        session = db
        own_session = False
    try:
        return session.execute(
            select(func.max(RetrainLog.created_at)).where(
                RetrainLog.trigger_source == "weekly_schedule"
            )
        ).scalar()
    finally:
        if own_session:
            session.close()


def get_weekly_retrain_records_since(
    db: Session | None = None,
    since: datetime | None = None,
) -> list[tuple[datetime, dict[str, Any] | None]]:
    """retrain_logs 에서 trigger_source='weekly_schedule' 이고 since 이후인 행의
    (created_at, metrics_summary) 목록을 돌려줍니다.

    metrics_summary 는 JSON 이라 DB 방언에 기대지 않고 파이썬에서 카테고리를
    거릅니다. 슬롯 이후 행만 조회하므로 건수가 작습니다.
    """
    from sqlalchemy import select

    if db is None:
        session = SessionLocal()
        own_session = True
    else:
        session = db
        own_session = False
    try:
        stmt = select(RetrainLog.created_at, RetrainLog.metrics_summary).where(
            RetrainLog.trigger_source == "weekly_schedule"
        )
        if since is not None:
            stmt = stmt.where(RetrainLog.created_at >= since)
        return [(row[0], row[1]) for row in session.execute(stmt).all()]
    finally:
        if own_session:
            session.close()


def check_schedule_catchup_needed(
    db: Session | None = None,
    tz: tzinfo | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """기동 시 스케줄 따라잡기 필요 여부를 판정합니다.

    Returns:
        (needed, reason, details)
    """
    if not settings.AUTOMATION_SCHEDULE_CATCHUP_ENABLED:
        return (
            False,
            "disabled",
            {
                "enabled": False,
                "reason": "AUTOMATION_SCHEDULE_CATCHUP_ENABLED is False",
            },
        )

    # 활성 스케줄 태스크 선택 (운영 nightly_schedule 우선, 없으면 development_data_refresh)
    if settings.AUTOMATION_NIGHTLY_SCHEDULE_ENABLED:
        target_task = "nightly_schedule"
    elif settings.AUTOMATION_DATA_REFRESH_SCHEDULE_ENABLED:
        target_task = "development_data_refresh"
    else:
        return (
            False,
            "no_active_schedule",
            {
                "enabled": True,
                "reason": "모든 자동화 수집 스케줄 태스크가 비활성화되어 있습니다.",
            },
        )

    # 쿨다운 확인 (재시작 루프 방어)
    in_cooldown, last_attempt = is_catchup_in_cooldown()
    if in_cooldown:
        return (
            False,
            "in_cooldown",
            {
                "enabled": True,
                "target_task": target_task,
                "last_attempt": last_attempt,
                "cooldown_hours": settings.AUTOMATION_SCHEDULE_CATCHUP_COOLDOWN_HOURS,
                "reason": f"최근 시도 쿨다운({settings.AUTOMATION_SCHEDULE_CATCHUP_COOLDOWN_HOURS}시간) 이내입니다.",
            },
        )

    latest_collected_at = get_latest_collection_time(db)
    threshold_hours = settings.AUTOMATION_SCHEDULE_CATCHUP_THRESHOLD_HOURS
    now = utcnow()

    if latest_collected_at is None:
        return (
            True,
            "no_previous_collection",
            {
                "enabled": True,
                "target_task": target_task,
                "latest_collected_at": None,
                "threshold_hours": threshold_hours,
                "reason": "이전 공고 수집 이력이 존재하지 않아 따라잡기를 실행합니다.",
            },
        )

    elapsed = _as_utc(now) - _as_utc(latest_collected_at)
    elapsed_hours = elapsed.total_seconds() / 3600.0

    details: dict[str, Any] = {
        "enabled": True,
        "target_task": target_task,
        "latest_collected_at": latest_collected_at.isoformat(),
        "elapsed_hours": round(elapsed_hours, 2),
        "threshold_hours": threshold_hours,
    }

    # 마지막 크론 슬롯(매일 02:00, 프로세스 로컬 시각) 이후 수집이 없으면 놓친 슬롯으로 발화.
    # 경과 시간이 임계치에 못 미쳐도 슬롯 누락이면 따라잡기를 돌린다.
    last_slot = previous_cron_slot(now, 2, 0, tz=tz)
    last_slot_naive = last_slot.astimezone(resolve_schedule_timezone(tz)).replace(tzinfo=None)
    collected_aware = _as_utc(latest_collected_at)

    if collected_aware < last_slot:
        details["last_cron_slot"] = last_slot.isoformat()
        details["reason"] = (
            f"마지막 크론 슬롯({last_slot_naive.isoformat()}) 이후 수집이 없어 놓친 슬롯을 보충합니다."
        )
        return True, "missed_schedule", details

    if elapsed_hours >= threshold_hours:
        details["reason"] = (
            f"마지막 수집 후 {elapsed_hours:.1f}시간 경과하여 임계치({threshold_hours}시간)를 초과했습니다."
        )
        return True, "threshold_exceeded", details

    # 낮 시간 수집이나 수동 수집이 collected_at 을 최신으로 올려도 야간 스케줄 자체가
    # 성공하지 못했다면 그날 야간 작업은 빠진 것입니다. 오늘(KST) 02:00 슬롯 이후에
    # 마지막 성공이 슬롯 이전이거나 성공 이력이 없으면 놓친 야간 작업으로 봅니다.
    # 이력 조회가 실패하면 판정을 바꾸지 않고 기존 결과로 끝냅니다.
    now_utc = _as_utc(now)
    nightly_slot_kst = now_utc.astimezone(KST).replace(hour=2, minute=0, second=0, microsecond=0)
    nightly_slot = nightly_slot_kst.astimezone(UTC)
    if now_utc >= nightly_slot:
        history_available = True
        last_success_at: datetime | None = None
        try:
            last_success_at = get_latest_successful_schedule_time(target_task, db)
        except Exception as exc:
            history_available = False
            logger.warning("야간 슬롯 성공 이력 조회 실패로 판정에서 제외합니다: %s", exc)

        if history_available:
            details["last_success_at"] = (
                last_success_at.isoformat() if last_success_at is not None else None
            )
            details["nightly_slot_at"] = nightly_slot.isoformat()
            if last_success_at is None or _as_utc(last_success_at) < nightly_slot:
                details["reason"] = (
                    f"야간 슬롯({nightly_slot_kst.isoformat()}) 성공 기록이 없어 "
                    "놓친 야간 작업을 보충합니다."
                )
                return True, "nightly_slot_missed", details

    details["reason"] = (
        f"마지막 수집 후 {elapsed_hours:.1f}시간 경과하여 임계치({threshold_hours}시간) 이내입니다."
    )
    return False, "threshold_not_exceeded", details


def check_weekly_retrain_catchup_needed(
    db: Session | None = None,
    now: datetime | None = None,
    tz: tzinfo | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """기동 시 주간 재학습(월요일 03:00) 놓친 슬롯 보충 필요 여부를 판정합니다.

    설정된 카테고리마다 슬롯 이후 기록이 있는지 보므로, 일부 카테고리만 실패한
    주도 needed=True 로 잡아 다시 실행합니다. details.missing_categories 에 빠진
    카테고리를 담습니다.

    Returns:
        (needed, reason, details)
    """
    if not settings.AUTOMATION_SCHEDULE_CATCHUP_ENABLED:
        return (
            False,
            "disabled",
            {"enabled": False, "reason": "AUTOMATION_SCHEDULE_CATCHUP_ENABLED is False"},
        )
    if not settings.ML_WEEKLY_RETRAIN_ENABLED:
        return (
            False,
            "disabled",
            {"enabled": False, "reason": "ML_WEEKLY_RETRAIN_ENABLED is False"},
        )

    reference = now or utcnow()
    last_slot = previous_cron_slot(
        reference,
        WEEKLY_RETRAIN_HOUR,
        WEEKLY_RETRAIN_MINUTE,
        weekday=WEEKLY_RETRAIN_WEEKDAY,
        tz=tz,
    )
    next_slot = next_cron_slot(
        reference,
        WEEKLY_RETRAIN_HOUR,
        WEEKLY_RETRAIN_MINUTE,
        weekday=WEEKLY_RETRAIN_WEEKDAY,
        tz=tz,
    )
    latest_retrain = get_latest_weekly_retrain_time(db)
    details: dict[str, Any] = {
        "enabled": True,
        "last_weekly_slot": last_slot.isoformat(),
        "next_slot": next_slot.isoformat(),
        "latest_weekly_retrain_at": latest_retrain.isoformat() if latest_retrain else None,
    }

    # 다음 주간 슬롯이 잡 타임아웃(3시간) 이내로 임박하면 따라잡기 대신 크론에 양보합니다.
    remaining_seconds = (_as_utc(next_slot) - _as_utc(reference)).total_seconds()
    if remaining_seconds <= WEEKLY_RETRAIN_YIELD_BEFORE_SLOT_SECONDS:
        details["reason"] = (
            f"다음 주간 슬롯({next_slot.isoformat()})까지 {remaining_seconds:.0f}초 남아 "
            "크론 실행에 양보합니다."
        )
        return False, "next_weekly_slot_imminent", details

    if latest_retrain is None:
        details["reason"] = "이전 주간 재학습 이력이 존재하지 않아 따라잡기를 실행합니다."
        return True, "no_previous_weekly_retrain", details

    # 설정된 카테고리마다 슬롯 이후 기록이 있는지 봅니다. 한 카테고리만 늦어도 주
    # 전체가 처리됨으로 판정되지 않게 하기 위함입니다.
    categories = sorted(settings.weekly_retrain_categories or CATEGORY_MODEL_NAMES.keys())
    details["categories"] = categories
    records = get_weekly_retrain_records_since(db, since=_as_utc(last_slot).replace(tzinfo=None))
    recognized: set[str] = set()
    for _created_at, summary in records:
        category = summary.get("category") if isinstance(summary, dict) else None
        if category in categories:
            recognized.add(category)
        elif category is None and len(categories) == 1:
            # category 가 없는 과거 행은 카테고리가 하나만 설정된 경우에만 인정합니다.
            recognized.add(categories[0])

    missing_categories = [code for code in categories if code not in recognized]
    if missing_categories:
        details["missing_categories"] = missing_categories
        details["reason"] = (
            f"마지막 주간 슬롯({last_slot.isoformat()}) 이후 주간 재학습 이력이 없는 "
            f"카테고리가 있습니다: {missing_categories}"
        )
        return True, "missed_weekly_retrain", details

    details["reason"] = (
        "마지막 주간 슬롯 이후 설정된 모든 카테고리의 주간 재학습 이력이 있어 건너뜁니다."
    )
    return False, "weekly_retrain_up_to_date", details


def get_latest_drift_monitor_time(db: Session | None = None) -> datetime | None:
    """retrain_logs 에서 trigger_source='drift_monitor' 인 최신 created_at 을 조회합니다."""
    from sqlalchemy import func, select

    if db is None:
        session = SessionLocal()
        own_session = True
    else:
        session = db
        own_session = False
    try:
        return session.execute(
            select(func.max(RetrainLog.created_at)).where(
                RetrainLog.trigger_source == "drift_monitor"
            )
        ).scalar()
    finally:
        if own_session:
            session.close()


def _read_schedule_status_entry(
    schedule_name: str,
    status_reader: Callable[[], Any] | None = None,
) -> dict[str, Any] | None:
    """Redis 스케줄 상태에서 스케줄 항목 하나를 읽습니다.

    조회 실패나 값 부재는 기록 없음(None)으로 취급합니다. 가벼운 읽기 전용
    판정이라 한 번 더 도는 편이 놓치는 것보다 안전합니다.
    """
    if status_reader is None:
        from src.tasks.worker import read_schedule_status

        reader: Callable[[], Any] = read_schedule_status
    else:
        reader = status_reader
    try:
        status = reader()
    except Exception:
        return None
    if not isinstance(status, dict):
        return None
    entry = status.get(schedule_name)
    if not isinstance(entry, dict):
        return None
    return entry


def _parse_schedule_last_run_at(entry: Any) -> datetime | None:
    """스케줄 항목에서 마지막 실행 시각을 파싱합니다. 실패나 부재는 None 입니다."""
    if not isinstance(entry, dict):
        return None
    raw = entry.get("last_run_at")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw))
    except ValueError:
        return None


def _read_schedule_last_run_at(
    schedule_name: str,
    status_reader: Callable[[], Any] | None = None,
) -> datetime | None:
    """Redis 스케줄 상태에서 스케줄의 마지막 실행 시각을 파싱합니다.

    조회 실패나 값 부재는 기록 없음(None)으로 취급합니다.
    """
    return _parse_schedule_last_run_at(_read_schedule_status_entry(schedule_name, status_reader))


def check_drift_monitor_catchup_needed(
    db: Session | None = None,
    now: datetime | None = None,
    tz: tzinfo | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """기동 시 PSI 드리프트 감시(매일 04:00) 놓친 슬롯 보충 필요 여부를 판정합니다.

    Returns:
        (needed, reason, details)
    """
    if not settings.AUTOMATION_SCHEDULE_CATCHUP_ENABLED:
        return (
            False,
            "disabled",
            {"enabled": False, "reason": "AUTOMATION_SCHEDULE_CATCHUP_ENABLED is False"},
        )
    if not is_drift_monitor_enabled():
        return (
            False,
            "disabled",
            {"enabled": False, "reason": "ML_DRIFT_MONITOR_ENABLED is False"},
        )

    reference = now or utcnow()
    last_slot = previous_cron_slot(reference, DRIFT_MONITOR_HOUR, DRIFT_MONITOR_MINUTE, tz=tz)
    next_slot = next_cron_slot(reference, DRIFT_MONITOR_HOUR, DRIFT_MONITOR_MINUTE, tz=tz)
    latest_drift = get_latest_drift_monitor_time(db)
    details: dict[str, Any] = {
        "enabled": True,
        "last_drift_slot": last_slot.isoformat(),
        "next_slot": next_slot.isoformat(),
        "latest_drift_monitor_at": latest_drift.isoformat() if latest_drift else None,
    }

    # 다음 드리프트 슬롯이 잡 타임아웃 이내로 임박하면 따라잡기 대신 크론에 양보합니다.
    remaining_seconds = (_as_utc(next_slot) - _as_utc(reference)).total_seconds()
    if remaining_seconds <= DRIFT_MONITOR_YIELD_BEFORE_SLOT_SECONDS:
        details["reason"] = (
            f"다음 드리프트 슬롯({next_slot.isoformat()})까지 {remaining_seconds:.0f}초 남아 "
            "크론 실행에 양보합니다."
        )
        return False, "next_drift_slot_imminent", details

    if latest_drift is None:
        details["reason"] = "이전 드리프트 감시 이력이 존재하지 않아 따라잡기를 실행합니다."
        return True, "no_previous_drift_monitor", details

    if _as_utc(latest_drift) < last_slot:
        details["reason"] = (
            f"마지막 드리프트 슬롯({last_slot.isoformat()}) 이후 이력이 없어 "
            "놓친 슬롯을 보충합니다."
        )
        return True, "missed_drift_monitor", details

    details["reason"] = "마지막 드리프트 슬롯 이후 이력이 있어 건너뜁니다."
    return False, "drift_monitor_up_to_date", details


def check_result_coverage_catchup_needed(
    now: datetime | None = None,
    tz: tzinfo | None = None,
    status_reader: Callable[[], Any] | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """기동 시 낙찰결과 커버리지 감시(월요일 05:00) 놓친 슬롯 보충 필요 여부를 판정합니다.

    Returns:
        (needed, reason, details)
    """
    if not settings.AUTOMATION_SCHEDULE_CATCHUP_ENABLED:
        return (
            False,
            "disabled",
            {"enabled": False, "reason": "AUTOMATION_SCHEDULE_CATCHUP_ENABLED is False"},
        )

    reference = now or utcnow()
    last_slot = previous_cron_slot(
        reference,
        RESULT_COVERAGE_HOUR,
        RESULT_COVERAGE_MINUTE,
        weekday=RESULT_COVERAGE_WEEKDAY,
        tz=tz,
    )
    next_slot = next_cron_slot(
        reference,
        RESULT_COVERAGE_HOUR,
        RESULT_COVERAGE_MINUTE,
        weekday=RESULT_COVERAGE_WEEKDAY,
        tz=tz,
    )
    entry = _read_schedule_status_entry(RESULT_COVERAGE_SCHEDULE_NAME, status_reader)
    last_run_at = _parse_schedule_last_run_at(entry)
    last_run_success = entry.get("success") if isinstance(entry, dict) else None
    details: dict[str, Any] = {
        "enabled": True,
        "last_coverage_slot": last_slot.isoformat(),
        "next_slot": next_slot.isoformat(),
        "latest_result_coverage_at": last_run_at.isoformat() if last_run_at else None,
        "latest_result_coverage_success": last_run_success,
    }

    # 다음 커버리지 슬롯이 임박하면 따라잡기 대신 크론에 양보합니다.
    remaining_seconds = (_as_utc(next_slot) - _as_utc(reference)).total_seconds()
    if remaining_seconds <= RESULT_COVERAGE_YIELD_BEFORE_SLOT_SECONDS:
        details["reason"] = (
            f"다음 커버리지 슬롯({next_slot.isoformat()})까지 {remaining_seconds:.0f}초 남아 "
            "크론 실행에 양보합니다."
        )
        return False, "next_coverage_slot_imminent", details

    # success 키가 없으면 유효한 실행 기록으로 보지 않아 기록 없음과 같게 다룹니다.
    if last_run_at is None or last_run_success is None:
        details["reason"] = "이전 낙찰결과 커버리지 감시 기록이 없어 따라잡기를 실행합니다."
        return True, "no_previous_result_coverage", details

    if _as_utc(last_run_at) < last_slot:
        details["reason"] = (
            f"마지막 커버리지 슬롯({last_slot.isoformat()}) 이후 기록이 없어 "
            "놓친 슬롯을 보충합니다."
        )
        return True, "missed_result_coverage", details

    # 슬롯 이후 실행이 있어도 실패로 기록됐다면 놓친 것과 같게 다시 실행합니다.
    if last_run_success is False:
        details["reason"] = (
            f"마지막 커버리지 감시({last_run_at.isoformat()})가 실패로 기록되어 다시 실행합니다."
        )
        return True, "last_result_coverage_failed", details

    details["reason"] = "마지막 커버리지 슬롯 이후 성공 기록이 있어 건너뜁니다."
    return False, "result_coverage_up_to_date", details


async def _enqueue_weekly_retrain_catchup(ctx: dict[str, Any]) -> None:
    """데이터 따라잡기 종료 후 주간 재학습 따라잡기를 큐에 적재합니다.

    적재 실패는 데이터 따라잡기 결과와 원장을 바꾸지 않고 경고 로그만 남깁니다.
    """
    redis = ctx.get("redis")
    enqueue_job = getattr(redis, "enqueue_job", None)
    if redis is None or enqueue_job is None:
        logger.info("Arq redis 연결이 없어 주간 재학습 따라잡기를 큐에 넣지 않습니다.")
        return
    try:
        job = await enqueue_job(
            WEEKLY_RETRAIN_CATCHUP_JOB_NAME,
            _job_id=WEEKLY_RETRAIN_CATCHUP_JOB_ID,
        )
    except Exception as exc:
        logger.warning("주간 재학습 따라잡기 적재 실패: %s", exc)
        return
    if job is None:
        logger.info(
            "주간 재학습 따라잡기 작업이 같은 job_id 로 이미 큐에 있거나 결과가 남아 "
            "중복 적재를 건너뜁니다."
        )


@traced_worker_task
async def run_weekly_retrain_catchup_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """기동 시 놓친 주간 재학습을 보충하는 진입점 태스크입니다.

    별도 선점을 잡지 않고 weekly_retrain_task 의 공통 선점에 맡기므로, 이미 학습이
    돌고 있으면 그대로 already_running 을 전달합니다.
    """
    needed, reason, details = await asyncio.to_thread(check_weekly_retrain_catchup_needed)
    logger.info(
        "주간 재학습 따라잡기 판정: needed=%s, reason=%s, details=%s",
        needed,
        reason,
        details,
    )

    if not needed:
        return {"status": "skipped", "reason": reason, "details": details}

    logger.info("주간 재학습 따라잡기 실행 시작 (details=%s)", details)
    try:
        outcome = await weekly_retrain_task(ctx)
    except Exception as exc:
        logger.exception("주간 재학습 따라잡기 실행 실패: %s", exc)
        return {
            "status": "failed",
            "reason": "execution_failed",
            **safe_error(exc),
            "catchup_details": details,
        }

    result = dict(outcome)
    result["catchup_details"] = details
    return result


async def _enqueue_drift_monitor_catchup(ctx: dict[str, Any]) -> None:
    """데이터 따라잡기 종료 후 PSI 드리프트 감시 따라잡기를 큐에 적재합니다.

    적재 실패는 데이터 따라잡기 결과와 원장을 바꾸지 않고 경고 로그만 남깁니다.
    """
    redis = ctx.get("redis")
    enqueue_job = getattr(redis, "enqueue_job", None)
    if redis is None or enqueue_job is None:
        logger.info("Arq redis 연결이 없어 PSI 드리프트 감시 따라잡기를 큐에 넣지 않습니다.")
        return
    try:
        job = await enqueue_job(
            DRIFT_MONITOR_CATCHUP_JOB_NAME,
            _job_id=DRIFT_MONITOR_CATCHUP_JOB_ID,
        )
    except Exception as exc:
        logger.warning("PSI 드리프트 감시 따라잡기 적재 실패: %s", exc)
        return
    if job is None:
        logger.info(
            "PSI 드리프트 감시 따라잡기 작업이 같은 job_id 로 이미 큐에 있거나 결과가 남아 "
            "중복 적재를 건너뜁니다."
        )


async def _enqueue_result_coverage_catchup(ctx: dict[str, Any]) -> None:
    """데이터 따라잡기 종료 후 낙찰결과 커버리지 감시 따라잡기를 큐에 적재합니다.

    적재 실패는 데이터 따라잡기 결과와 원장을 바꾸지 않고 경고 로그만 남깁니다.
    """
    redis = ctx.get("redis")
    enqueue_job = getattr(redis, "enqueue_job", None)
    if redis is None or enqueue_job is None:
        logger.info("Arq redis 연결이 없어 낙찰결과 커버리지 감시 따라잡기를 큐에 넣지 않습니다.")
        return
    try:
        job = await enqueue_job(
            RESULT_COVERAGE_CATCHUP_JOB_NAME,
            _job_id=RESULT_COVERAGE_CATCHUP_JOB_ID,
        )
    except Exception as exc:
        logger.warning("낙찰결과 커버리지 감시 따라잡기 적재 실패: %s", exc)
        return
    if job is None:
        logger.info(
            "낙찰결과 커버리지 감시 따라잡기 작업이 같은 job_id 로 이미 큐에 있거나 결과가 남아 "
            "중복 적재를 건너뜁니다."
        )


async def _enqueue_monitor_catchups(ctx: dict[str, Any]) -> None:
    """데이터 따라잡기 종료 후 세 따라잡기를 각각 격리해 큐에 적재합니다.

    주간 재학습 적재는 기존 계약대로 항상 시도하고, 모니터 따라잡기는 따라잡기
    시스템이 켜져 있을 때만 적재합니다. 한 적재의 예외가 나머지 적재를 막지 않습니다.
    """
    try:
        await _enqueue_weekly_retrain_catchup(ctx)
    except Exception as exc:
        logger.warning("주간 재학습 따라잡기 적재 중 예외 발생: %s", exc)

    if not settings.AUTOMATION_SCHEDULE_CATCHUP_ENABLED:
        return

    for enqueue in (_enqueue_drift_monitor_catchup, _enqueue_result_coverage_catchup):
        try:
            await enqueue(ctx)
        except Exception as exc:
            logger.warning("모니터 따라잡기 적재 중 예외 발생 (%s): %s", enqueue.__name__, exc)


@traced_worker_task
async def run_drift_monitor_catchup_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """기동 시 놓친 PSI 드리프트 감시를 보충하는 진입점 태스크입니다.

    별도 선점을 잡지 않고 drift_monitor_task 의 공통 선점에 맡기므로, 이미 검사가
    돌고 있으면 그대로 already_running 을 전달합니다.
    """
    needed, reason, details = await asyncio.to_thread(check_drift_monitor_catchup_needed)
    logger.info(
        "PSI 드리프트 감시 따라잡기 판정: needed=%s, reason=%s, details=%s",
        needed,
        reason,
        details,
    )

    if not needed:
        return {"status": "skipped", "reason": reason, "details": details}

    logger.info("PSI 드리프트 감시 따라잡기 실행 시작 (details=%s)", details)
    try:
        outcome = await drift_monitor_task(ctx)
    except Exception as exc:
        logger.exception("PSI 드리프트 감시 따라잡기 실행 실패: %s", exc)
        return {
            "status": "failed",
            "reason": "execution_failed",
            **safe_error(exc),
            "catchup_details": details,
        }

    result = dict(outcome)
    result["catchup_details"] = details
    return result


@traced_worker_task
async def run_result_coverage_catchup_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """기동 시 놓친 낙찰결과 커버리지 감시를 보충하는 진입점 태스크입니다.

    별도 선점을 잡지 않고 result_coverage_monitor_task 의 공통 선점에 맡기므로,
    이미 감시가 돌고 있으면 그대로 already_running 을 전달합니다.
    """
    from src.tasks.coverage_tasks import result_coverage_monitor_task

    needed, reason, details = await asyncio.to_thread(check_result_coverage_catchup_needed)
    logger.info(
        "낙찰결과 커버리지 감시 따라잡기 판정: needed=%s, reason=%s, details=%s",
        needed,
        reason,
        details,
    )

    if not needed:
        return {"status": "skipped", "reason": reason, "details": details}

    logger.info("낙찰결과 커버리지 감시 따라잡기 실행 시작 (details=%s)", details)
    try:
        outcome = await result_coverage_monitor_task(ctx)
    except Exception as exc:
        logger.exception("낙찰결과 커버리지 감시 따라잡기 실행 실패: %s", exc)
        return {
            "status": "failed",
            "reason": "execution_failed",
            **safe_error(exc),
            "catchup_details": details,
        }

    result = dict(outcome)
    result["catchup_details"] = details
    return result


@traced_worker_task
@_record_schedule("schedule_catchup")
async def run_schedule_catchup_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """기동 시 누락된 스케줄 수집을 따라잡는 진입점 태스크입니다."""
    try:
        return await _run_schedule_catchup(ctx)
    finally:
        await _enqueue_monitor_catchups(ctx)


async def _run_schedule_catchup(ctx: dict[str, Any]) -> dict[str, Any]:
    needed, reason, details = await asyncio.to_thread(check_schedule_catchup_needed)
    logger.info(
        "스케줄 따라잡기 판정: needed=%s, reason=%s, details=%s",
        needed,
        reason,
        details,
    )

    if needed:
        elapsed_hours = details.get("elapsed_hours")
        if isinstance(elapsed_hours, (int, float)) and elapsed_hours >= COLLECTION_GAP_ALERT_HOURS:
            try:
                await notify_collection_gap(elapsed_hours, details.get("latest_collected_at"))
            except Exception as exc:
                logger.warning("수집 실행 공백 알림 발신 실패: %s", exc)

    if not needed:
        # 쿨다운 중 재평가는 선점 워커의 원장을 덮지 않습니다.
        if reason != "in_cooldown":
            await asyncio.to_thread(
                record_catchup_attempt,
                ledger=build_catchup_ledger(status="skipped", reason=reason, details=details),
                apply_cooldown=False,
            )
        return {
            "status": "skipped",
            "reason": reason,
            "details": details,
        }

    # 선점 기록이 원장을 덮기 전에 직전 원장을 읽어 연속 실패 횟수를 이어 갑니다.
    previous_ledger = await asyncio.to_thread(load_catchup_ledger)
    target_task = details["target_task"]
    running_ledger = build_catchup_ledger(
        status="running",
        reason=reason,
        details=details,
    )
    claimed = await asyncio.to_thread(record_catchup_attempt, ledger=running_ledger, nx=True)
    if not claimed:
        logger.info("스케줄 따라잡기가 이미 선점되어 건너뜁니다 (target_task=%s)", target_task)
        return {
            "status": "skipped",
            "reason": "already_running",
            "details": details,
        }

    logger.info(
        "스케줄 따라잡기 실행 시작 (target_task=%s, details=%s)",
        target_task,
        details,
    )

    ledger = running_ledger
    # 주의: target_task(nightly_schedule 또는 development_data_refresh) 내부에서
    # 동일한 공통 Redis 원자 claim을 획득하므로, 바깥에서 별도로 claim을 획득하여
    # 자기 충돌(self-collision)을 만들지 않습니다.
    try:
        if target_task == "nightly_schedule":
            outcome = await nightly_schedule_task(ctx)
        else:
            outcome = await development_data_refresh_task(ctx)
        outcome["catchup_details"] = details
        outcome_status = str(outcome.get("status") or "success")
        if outcome_status == "failed":
            failure_reason = str(outcome.get("reason") or "execution_failed")
            ledger = await _build_catchup_failure_ledger(
                previous_ledger=previous_ledger,
                target_task=target_task,
                status="failed",
                reason=failure_reason,
                error=str(outcome.get("error") or outcome.get("message") or failure_reason),
                details=details,
            )
        elif outcome_status == "skipped":
            ledger = build_catchup_ledger(
                status="skipped",
                reason=str(outcome.get("reason") or "skipped"),
                details=details,
                skipped=[{"name": target_task, "reason": str(outcome.get("reason") or "skipped")}],
            )
        elif outcome_status == "cancelled":
            cancel_reason = str(outcome.get("reason") or "cancelled")
            ledger = await _build_catchup_failure_ledger(
                previous_ledger=previous_ledger,
                target_task=target_task,
                status="cancelled",
                reason=cancel_reason,
                error=str(outcome.get("error") or cancel_reason),
                details=details,
            )
        else:
            ledger = build_catchup_ledger(
                status="success",
                reason=reason,
                details=details,
                executed=[{"name": target_task, "status": outcome_status}],
                consecutive_failures=0,
            )
        return outcome
    except asyncio.CancelledError as exc:
        cancel_reason = str(exc.args[0]) if exc.args and str(exc.args[0]).strip() else "cancelled"
        logger.warning(
            "스케줄 따라잡기 실행이 취소되었습니다 (target_task=%s, reason=%s)",
            target_task,
            cancel_reason,
        )
        ledger = await _build_catchup_failure_ledger(
            previous_ledger=previous_ledger,
            target_task=target_task,
            status="cancelled",
            reason=cancel_reason,
            error=cancel_reason,
            details=details,
        )
        raise
    except Exception as exc:
        logger.exception("스케줄 따라잡기 실행 실패: %s", exc)
        ledger = await _build_catchup_failure_ledger(
            previous_ledger=previous_ledger,
            target_task=target_task,
            status="failed",
            reason="execution_failed",
            error=summarize_error(exc),
            details=details,
        )
        return {
            "status": "failed",
            "reason": "execution_failed",
            **safe_error(exc),
            "catchup_details": details,
        }
    finally:
        await asyncio.to_thread(record_catchup_attempt, ledger=ledger)


# --------------------------------------------------------------------------- #
# 용역 예비가격 일일 증분 수집
#
# 핸드오프 17번의 연결만 담당합니다. stream_servc_prearng_by_notices 는 구현만
# 되어 있고 수집 파이프라인에 연결되지 않았습니다. 최근 개찰한 용역 공고 중
# 예비가격 행이 아직 없는 공고번호만 단건(inqryDiv=2)으로 조회합니다.
# 과거 기간 소급(stream_servc_prearng_range)은 하지 않습니다. 적재 뒤에는
# 비어 있는 dminstt_nm 을 공고 원장으로 잇고 기관별 사정률 통계를 다시
# 집계합니다. 재집계 호출부가 없어 표가 2026-10-07 에 멈춰 있던 결함(F-02)을
# 이 경로가 닫습니다.
# --------------------------------------------------------------------------- #

PREARNG_DAILY_SCHEDULE_NAME = "prearng_daily"
PREARNG_DAILY_JOB_TIMEOUT_SECONDS = 3600

# 매일 도는 증분이라 최근 개찰분만 봅니다. 개찰 직후에는 예비가격이 없을 수
# 있어 며칠 되돌아보고, 이미 적재된 공고번호는 제외해 재수집하지 않습니다.
PREARNG_DAILY_LOOKBACK_DAYS = 14

# 하루 신규 공고가 이 수를 넘으면 다음 날 이어서 수집합니다. 일일 개찰
# 최대 1,850건과 실패 재시도 500건을 함께 소화하도록 기본값은 설정
# PREARNG_DAILY_MAX_NOTICES(2,400)를 따릅니다.
PREARNG_DAILY_MAX_NOTICES = app_config.PREARNG_DAILY_MAX_NOTICES
# 예비가격 상세 호출 사이 최소 간격(초)입니다. 순간 429 를 피하도록 기본 0.15초를
# 쓰고 환경변수 PREARNG_REQUEST_INTERVAL_SECONDS 로 조정합니다.
PREARNG_REQUEST_INTERVAL_SECONDS = app_config.PREARNG_REQUEST_INTERVAL_SECONDS
# 개찰 수 대비 적재 비율이 이 아래로 떨어지면 사람에게 알립니다.
PREARNG_COVERAGE_ALERT_RATIO = 0.3
# 작업 제한 3,600초 전에 새 호출을 멈춰 처리분을 정상 기록할 시간을 남깁니다.
PREARNG_DAILY_CALL_BUDGET_SECONDS = PREARNG_DAILY_JOB_TIMEOUT_SECONDS - 600

# 야간 수집(02:00)과 결과 커버리지 감시(월요일 05:00) 뒤에 둡니다.
PREARNG_DAILY_HOUR = 6
PREARNG_DAILY_MINUTE = 0


def _notice_number_year(bid_ntce_no: str | None) -> int | None:
    """공고번호 접두에서 개찰 연도를 읽습니다. 알 수 없으면 None 입니다."""
    text = (bid_ntce_no or "").strip()
    if len(text) >= 3 and text[0] == "R" and text[1:3].isdigit():
        return 2000 + int(text[1:3])
    if len(text) >= 8 and text[:4].isdigit():
        return int(text[:4])
    return None


def _is_open_date_consistent(bid_ntce_no: str, openg_dt: datetime) -> bool:
    """공고번호 연도와 개찰 연도가 맞는지 확인합니다.

    공고번호에서 연도를 읽을 수 없는 시험용 번호는 거르지 않습니다. 실제
    11자리 레거시 번호와 RYY 접두 번호는 연도가 어긋나면 깨진 행으로 봅니다.
    """
    year = _notice_number_year(bid_ntce_no)
    # 12월 공고가 다음 해 1월에 개찰되는 정상 공고가 있으므로 개찰 연도는
    # 공고 연도와 같거나 바로 다음 해까지만 허용합니다.
    return year is None or year <= openg_dt.year <= year + 1


def _prearng_candidate_rows(
    db: Session, *, since: datetime, reference: datetime
) -> list[tuple[str, datetime, bool]]:
    """기간 안의 미적재 용역 공고를 4개 업종 여부와 함께 읽습니다."""
    collected_exists = (
        select(BidPrearngPrice.bid_ntce_no)
        .where(
            BidPrearngPrice.bid_ntce_no == BidAnnouncement.bid_ntce_no,
            BidPrearngPrice.category == "Servc",
        )
        .exists()
    )
    filters = (
        BidAnnouncement.category == "Servc",
        BidAnnouncement.bid_ntce_no.is_not(None),
        BidAnnouncement.openg_dt.is_not(None),
        BidAnnouncement.openg_dt >= since,
        BidAnnouncement.openg_dt <= reference,
        ~collected_exists,
    )
    industry_expr = case((industry_code_match_clause(), True), else_=False)
    stmt = select(
        BidAnnouncement.bid_ntce_no,
        BidAnnouncement.openg_dt,
        industry_expr.label("is_core4"),
    ).where(*filters)
    try:
        rows = db.execute(stmt).all()
        return [(str(no), openg_dt, bool(flag)) for no, openg_dt, flag in rows]
    except OperationalError as exc:
        message = str(exc).lower()
        if "bid_announcement_license_limits" not in message:
            raise
        # 업종 제한 표가 없는 경량 시험 DB 는 업종 우선 없이 최근 개찰 순만 씁니다.
        fallback = select(BidAnnouncement.bid_ntce_no, BidAnnouncement.openg_dt).where(*filters)
        return [(str(no), openg_dt, False) for no, openg_dt in db.execute(fallback).all()]


def select_new_servc_notices(
    db: Session,
    *,
    now: datetime | None = None,
    lookback_days: int = PREARNG_DAILY_LOOKBACK_DAYS,
    limit: int | None = None,
    excluded_out: list[int] | None = None,
) -> list[str]:
    """최근 개찰한 용역 공고 중 예비가격이 아직 없는 공고번호만 고릅니다.

    개찰일이 이미 지난 공고만 보고(lookback_days 이내), 공고번호 연도와 개찰
    연도가 어긋난 깨진 행을 뺍니다. 4개 업종(파견·경비·위생관리·유료직업소개)
    공고를 먼저, 그다음 최근 개찰 순으로 고릅니다. bid_prearng_prices 에 같은
    업무구분(Servc) 행이 있는 공고번호는 제외해 INSERT IGNORE 멱등 적재와 함께
    재수집을 막고, 정상 응답이 0건이던 공고는 Redis 기록이 남아 있는 동안
    제외합니다. 제외 건수는 로그와 excluded_out 에 남깁니다.
    """
    reference = now or kst_now(utcnow())
    effective_limit = app_config.PREARNG_DAILY_MAX_NOTICES if limit is None else limit
    if effective_limit <= 0:
        return []
    since = reference - timedelta(days=lookback_days)
    raw_rows = _prearng_candidate_rows(db, since=since, reference=reference)

    # 같은 공고번호의 여러 차수는 한 번만 보고, 업종 해당 여부는 하나라도 있으면 참입니다.
    by_notice: dict[str, tuple[datetime, bool]] = {}
    for notice, openg_dt, is_core4 in raw_rows:
        existing = by_notice.get(notice)
        if existing is None or openg_dt > existing[0] or (openg_dt == existing[0] and is_core4):
            by_notice[notice] = (openg_dt, is_core4)

    items = [(notice, openg_dt, flag) for notice, (openg_dt, flag) in by_notice.items()]
    items.sort(key=lambda item: item[0])
    items.sort(key=lambda item: item[1], reverse=True)
    items.sort(key=lambda item: 0 if item[2] else 1)

    selected: list[str] = []
    empty_excluded = 0
    broken_excluded = 0
    for notice, openg_dt, _is_core4 in items:
        if not _is_open_date_consistent(notice, openg_dt):
            broken_excluded += 1
            continue
        if is_prearng_notice_empty(notice):
            empty_excluded += 1
            continue
        selected.append(notice)
        if len(selected) >= effective_limit:
            break

    if broken_excluded:
        logger.info("예비가격 후보에서 개찰일이 깨진 공고 %d건을 제외했습니다.", broken_excluded)
    if empty_excluded:
        logger.info("예비가격 자료 없음으로 후보 %d건을 제외했습니다.", empty_excluded)
    if excluded_out is not None:
        excluded_out.append(empty_excluded)
    return selected


async def _notify_prearng_coverage_drop(
    notice_count: int, saved: int, *, failed_count: int = 0
) -> None:
    """개찰 대비 적재 비율이 크게 떨어지거나 절반 이상 실패하면 알립니다."""
    if notice_count <= 0:
        return
    ratio = saved / notice_count
    failed_ratio = failed_count / notice_count
    if ratio >= PREARNG_COVERAGE_ALERT_RATIO and failed_ratio < 0.5:
        return
    await notify(
        "예비가격 일일 적재 비율 급락",
        [
            f"대상 공고 {notice_count}건 중 적재 {saved}건 ({ratio:.1%})",
            f"실패 공고 {failed_count}건 ({failed_ratio:.1%})",
            f"경보 기준 적재 {PREARNG_COVERAGE_ALERT_RATIO:.0%} 미만 또는 실패 50% 이상",
        ],
        level="warning",
    )


def _select_new_servc_notices_thread() -> list[str]:
    """신규 용역 공고 선택을 스레드 전용 세션에서 수행합니다.

    SQLAlchemy Session 은 생성 스레드 밖으로 나가면 안 되므로, 이벤트 루프에서
    만든 세션을 asyncio.to_thread 인자로 넘기지 않고 이 함수 안에서 만들고 닫습니다.
    """
    session = SessionLocal()
    try:
        return select_new_servc_notices(session)
    finally:
        session.close()


def _persist_prearng_rows(rows: list[dict[str, Any]]) -> int:
    """예비가격 행을 스레드 전용 세션에서 적재하고 닫습니다.

    stream_servc_prearng_by_notices 가 sink 를 asyncio.to_thread 로 실행하므로
    바깥 세션을 클로저로 잡지 않고, 호출마다 실행 스레드 안에서 세션을 만듭니다.
    """
    session = SessionLocal()
    try:
        return _bulk_insert(session, BidPrearngPrice, rows)
    finally:
        session.close()


def _refresh_institution_sajeong_stats_thread() -> dict[str, Any]:
    """적재분의 수요기관명 연결과 기관별 통계 재집계를 수행합니다.

    후속 단계 실패는 로그로만 남깁니다. 수집은 이미 끝났으므로 이 함수의
    예외가 수집 결과 status 를 뒤집으면 안 됩니다. 연결과 두 재집계는 서로
    독립으로 시도해 한쪽 실패가 다른 쪽을 막지 않게 합니다.
    """
    result: dict[str, Any] = {"linked": 0, "stats_rebuilt": None}
    session = SessionLocal()
    try:
        try:
            result["linked"] = link_prearng_dminstt(session)
            session.commit()
        except Exception:
            session.rollback()
            logger.exception("예비가격 수요기관명 연결 실패")
            result["linked"] = None
        try:
            result["stats_rebuilt"] = rebuild_institution_sajeong_rate_stats(session)
        except Exception:
            session.rollback()
            logger.exception("기관별 사정률 통계 재집계 실패")
        try:
            result["win_interval_rebuilt"] = rebuild_win_interval_stats(session)
        except Exception:
            # 세션은 finally 에서 닫히며 실패한 트랜잭션을 되돌립니다. 사정률
            # 재집계는 이미 자체 커밋을 마쳤으므로 그 결과는 남습니다.
            logger.exception("승리 구간 통계 재집계 실패")
    finally:
        session.close()
    return result


async def _run_sajeong_stats_followup(saved: int) -> dict[str, Any]:
    """새 행이 적재된 경우에만 연결·재집계를 스레드에서 실행합니다."""
    if saved <= 0:
        return {}
    return await asyncio.to_thread(_refresh_institution_sajeong_stats_thread)


# --------------------------------------------------------------------------- #
# 2억미만 1억이상 띠 용역 공고 첨부 판별 일일 증분
#
# 신규 공고를 수집 시점이 아니라 하루 한 번 모아 판별합니다. 외부 첨부 호출이
# 있으므로 하루 상한을 두고, 남은 대상은 다음 날 14일 창에서 다시 잡힙니다.
# 기본값은 꺼짐이며 운영자가 BAND_REGIME_SCHEDULE_ENABLED 로 켭니다.
# --------------------------------------------------------------------------- #

BAND_REGIME_DAILY_SCHEDULE_NAME = "band_regime_daily"
BAND_REGIME_DAILY_JOB_TIMEOUT_SECONDS = 3600

# 매일 도는 증분이라 최근 14일 공고만 봅니다. 이미 CLASSIFIED·NO_ATTACHMENT 로
# 저장된 행은 스크립트의 대상 선정에서 제외되고 FAILED 행만 재시도됩니다.
BAND_REGIME_DAILY_LOOKBACK_DAYS = 14

# 하루 외부 첨부 다운로드 상한과 요청 사이 대기 초입니다. 상한을 넘긴 대상은
# 다음 날 같은 창에서 다시 대상이 됩니다.
BAND_REGIME_DAILY_MAX_CALLS = 60
BAND_REGIME_DAILY_SLEEP_SECONDS = 1.0

# 야간 수집(02:00)·예비가격 증분(06:00) 뒤에 둡니다.
BAND_REGIME_DAILY_HOUR = 6
BAND_REGIME_DAILY_MINUTE = 10


def _run_band_regime_daily_thread() -> dict[str, Any]:
    """판별 실행을 스레드 전용 세션에서 수행합니다.

    스크립트의 세션·HTTP 는 동기이므로 이벤트 루프에서 직접 부르지 않습니다.
    Session 은 생성 스레드 밖으로 나가면 안 되므로 이 함수 안에서 만들고 닫습니다.
    """
    # 스크립트는 mypy 정적 분석 대상이 아니므로 문자열 import 로 가져옵니다.
    import importlib

    classify = importlib.import_module("scripts.classify_band_regime")

    end = kst_today(utcnow())
    start = end - timedelta(days=BAND_REGIME_DAILY_LOOKBACK_DAYS - 1)
    session = SessionLocal()
    try:
        return classify.run_band_regime_classification(
            session,
            start=start,
            end=end,
            max_calls=BAND_REGIME_DAILY_MAX_CALLS,
            sleep=BAND_REGIME_DAILY_SLEEP_SECONDS,
            execute=True,
        )
    finally:
        session.close()


@traced_worker_task
@_record_schedule(BAND_REGIME_DAILY_SCHEDULE_NAME)
async def band_regime_daily_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """최근 14일 '2억미만 1억이상' 띠 용역 공고 첨부를 판별해 적재합니다.

    첨부 호출 상한(60회)에 걸려 남은 대상은 다음 날 다시 대상이 되므로 실패가
    아니라 success 로 기록하고 truncated 로 드러냅니다. 예외는 알림 1회로
    끝내고 결과를 돌려줘 다른 크론과 워커가 멈추지 않게 합니다.
    """
    if not settings.BAND_REGIME_SCHEDULE_ENABLED:
        logger.info("첨부 판별 일일 스케줄이 비활성화되어 있어 건너뜁니다.")
        return {"status": "skipped", "reason": "disabled"}

    try:
        summary = await asyncio.to_thread(_run_band_regime_daily_thread)
    except Exception as exc:
        logger.exception("첨부 판별 일일 스케줄 실패")
        await notify_task_failure("첨부 판별 일일 스케줄", summarize_error(exc))
        return {"status": "failed", **safe_error(exc)}

    return {
        "status": "success",
        "start": summary.get("start"),
        "end": summary.get("end"),
        "targets": summary.get("targets", 0),
        "calls_used": summary.get("calls_used", 0),
        "classified": summary.get("classified", 0),
        "no_attachment": summary.get("no_attachment", 0),
        "failed": summary.get("failed", 0),
        "skipped": summary.get("skipped", 0),
        "truncated": summary.get("status") == "truncated",
    }


@traced_worker_task
@_record_schedule(
    PREARNG_DAILY_SCHEDULE_NAME,
    success_statuses=frozenset(
        {"success", "skipped", "partial_time_budget", "partial_quota_limit"}
    ),
)
async def prearng_daily_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """최근 개찰한 신규 용역 공고의 예비가격 상세를 매일 증분 수집합니다.

    나라장터를 공고번호 단건(inqryDiv=2)으로만 호출하며, 과거 기간 소급은 하지
    않습니다. 새 행을 적재했으면 수요기관명 연결과 기관별 사정률 통계 재집계를
    이어서 실행합니다. 후속 단계가 실패해도 수집 결과 status 는 바꾸지 않고
    linked·stats_rebuilt 값과 로그로만 드러냅니다. 실패 공고는
    RangeCollectionError 의 failed_ranges 로 남겨 수동 재수집 근거로 삼습니다.

    조회·적재·후속 집계에 쓰는 Session 은 스레드 경계를 넘기지 않고 각 실행
    스레드 안에서 SessionLocal 로 만들고 닫습니다.
    """
    notices = await asyncio.to_thread(_select_new_servc_notices_thread)
    if not notices:
        logger.info("예비가격 일일 증분: 신규 용역 공고가 없어 건너뜁니다.")
        return {"status": "skipped", "reason": "no_new_notices", "notice_count": 0}

    logger.info("예비가격 일일 증분 수집 시작 (신규 용역 공고 %d건)", len(notices))
    deferred: list[str] = []
    deferred_reasons: dict[str, str] = {}

    def _deferred_counts() -> tuple[int, int, int]:
        time_count = sum(1 for reason in deferred_reasons.values() if reason == "time_budget")
        quota_count = sum(1 for reason in deferred_reasons.values() if reason == "quota_limit")
        return len(deferred), time_count, quota_count

    stream_func = stream_servc_prearng_by_notices
    try:
        stream_signature = inspect.signature(stream_func)
        stream_parameters = stream_signature.parameters
        has_var_keyword = any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in stream_parameters.values()
        )
        accepts_budget_kwargs = "budget_seconds" in stream_parameters or has_var_keyword
        accepts_interval_kwarg = (
            "min_request_interval_seconds" in stream_parameters or has_var_keyword
        )
    except (TypeError, ValueError):
        accepts_budget_kwargs = False
        accepts_interval_kwarg = False
    stream_kwargs: dict[str, Any] = {}
    if accepts_interval_kwarg:
        stream_kwargs["min_request_interval_seconds"] = PREARNG_REQUEST_INTERVAL_SECONDS
    if accepts_budget_kwargs:
        stream_kwargs.update(
            budget_seconds=PREARNG_DAILY_CALL_BUDGET_SECONDS,
            deferred_out=deferred,
            deferred_reasons_out=deferred_reasons,
        )
    try:
        saved = await stream_func(notices, _persist_prearng_rows, **stream_kwargs)
    except RangeCollectionError as exc:
        logger.error("예비가격 일일 증분 부분 실패: %s", mask_credentials(exc))
        failed_notices = [notice for notice, _ in exc.failed_ranges]
        failed_error_types = dict(exc.failed_error_types)
        failed_types: dict[str, int] = {}
        for notice in failed_notices:
            error_type = failed_error_types.get(notice, "unknown")
            failed_types[error_type] = failed_types.get(error_type, 0) + 1
        deferred_count, time_count, quota_count = _deferred_counts()
        attempted_count = len(notices) - deferred_count
        await _notify_prearng_coverage_drop(
            attempted_count, exc.saved, failed_count=len(failed_notices)
        )
        followup = await _run_sajeong_stats_followup(exc.saved)
        outcome: dict[str, Any] = {
            "status": "partial_failure",
            "notice_count": len(notices),
            "saved": exc.saved,
            "failed_count": len(failed_notices),
            "failed_notices": failed_notices,
            "failed_types": failed_types,
            "failed_error_types": failed_error_types,
            "deferred_count": deferred_count,
            "deferred_time_count": time_count,
            "deferred_quota_count": quota_count,
            **followup,
        }
        if deferred_count:
            outcome["note"] = (
                f"실패 {len(failed_notices)}건, 시간·한도 예산으로 {deferred_count}건 남음 "
                f"(시간 부족 {time_count}건, 호출 한도 {quota_count}건)"
            )
        return outcome
    deferred_count, time_count, quota_count = _deferred_counts()
    attempted_count = len(notices) - deferred_count
    await _notify_prearng_coverage_drop(attempted_count, saved)
    followup = await _run_sajeong_stats_followup(saved)
    if deferred_count:
        status = "partial_quota_limit" if quota_count else "partial_time_budget"
        logger.warning(
            "예비가격 일일 증분이 %s 상태로 종료: 처리 %d건, 남은 %d건 (시간 %d, 한도 %d)",
            status,
            attempted_count,
            deferred_count,
            time_count,
            quota_count,
        )
        outcome = {
            "status": status,
            "notice_count": len(notices),
            "saved": saved,
            "deferred_count": deferred_count,
            "deferred_time_count": time_count,
            "deferred_quota_count": quota_count,
            "note": (
                f"시간·한도 예산으로 {deferred_count}건 남음 "
                f"(시간 부족 {time_count}건, 호출 한도 {quota_count}건)"
            ),
            **followup,
        }
        return outcome
    return {"status": "success", "notice_count": len(notices), "saved": saved, **followup}


# --------------------------------------------------------------------------- #
# 메인 화면 요약 예열
# --------------------------------------------------------------------------- #
#
# 365일·입찰 중 건수는 bid_announcements 대형 테이블 집계라 요청 경로에서
# 세면 6분 넘게 걸리고 동시 요청이 같은 질의를 겹쳐 실행합니다. 이 크론이
# 10분마다 캐시를 채워 요청 경로는 캐시만 읽게 합니다. 캐시 TTL(2시간)이
# 주기보다 훨씬 길어 예열이 한두 번 실패해도 화면이 비지 않습니다.
# 같은 시각 중복 실행은 arq cron 의 unique 기본값이 막습니다.
HOME_SUMMARY_WARM_SCHEDULE_NAME = "home_summary_warm"
# 기본 job_timeout(1800초)보다 길게 둡니다. 집계 한 건이 6분을 넘길 수 있고
# 두 지표를 이어서 세기 때문입니다. 이 때문에 10분 주기와 겹칠 수 있어 앞
# 실행이 진행 중이면 아래 선점으로 건너뜁니다.
HOME_SUMMARY_WARM_JOB_TIMEOUT_SECONDS = 3600
HOME_SUMMARY_WARM_MINUTES = {0, 10, 20, 30, 40, 50}
HOME_SUMMARY_WARM_CLAIM_KEY = "bidbox:schedule:home_summary_warm_claim"


def _warm_home_summary_thread() -> dict[str, int]:
    """예열 집계를 스레드 전용 세션에서 수행합니다.

    Session 은 생성 스레드 밖으로 나가면 안 되므로 여기서 만들고 닫습니다.
    """
    session = SessionLocal()
    try:
        return warm_home_summary_cache(session)
    finally:
        session.close()


@traced_worker_task
@_record_schedule(HOME_SUMMARY_WARM_SCHEDULE_NAME)
async def warm_home_summary_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """메인 화면의 365일·입찰 중 건수 캐시를 미리 채웁니다.

    집계 1회가 6분을 넘길 수 있어 실패를 예외로 올리지 않고 status 로 드러냅니다.
    다음 주기가 다시 시도하므로 실패가 곧 화면 장애가 되지 않습니다.
    잡 타임아웃(3600초)이 주기(10분)보다 길어 앞 실행이 남아 있을 수 있으므로
    드리프트 감시와 같은 선점으로 겹친 실행을 건너뜁니다.
    """
    claim = acquire_schedule_claim(
        "home_summary_warm",
        key=HOME_SUMMARY_WARM_CLAIM_KEY,
        ttl_seconds=HOME_SUMMARY_WARM_JOB_TIMEOUT_SECONDS,
    )
    if claim.status == ScheduleClaimStatus.ALREADY_CLAIMED:
        logger.info("메인 화면 요약 예열이 이미 실행 중이어서 건너뜁니다.")
        return {"status": "skipped", "reason": "already_running"}
    if not claim.acquired:
        logger.warning(
            "Redis 접근 불가로 메인 화면 요약 예열 선점 없이 진행합니다 (key=%s, status=%s)",
            HOME_SUMMARY_WARM_CLAIM_KEY,
            claim.status.value,
        )

    try:
        counts = await asyncio.to_thread(_warm_home_summary_thread)
    except Exception as exc:
        logger.exception("메인 화면 요약 예열 실패")
        return {"status": "failed", **safe_error(exc)}
    finally:
        # 성공, 실패, 예외, 취소 어느 경로로 끝나도 자기 토큰일 때만 해제합니다.
        if claim.acquired and claim.token:
            release_schedule_claim(key=HOME_SUMMARY_WARM_CLAIM_KEY, token=claim.token)
    logger.info("메인 화면 요약 예열 완료: %s", counts)
    return {"status": "success", **counts}


def _warm_bid_preference_thread(user_id: int) -> dict[str, Any]:
    """관심 조건 하나의 예열을 스레드 전용 세션에서 수행합니다.

    Session 은 생성 스레드 밖으로 나가면 안 되므로 여기서 만들고 닫습니다.
    """
    session = SessionLocal()
    try:
        prefs = warm_stored_bid_preference(session, user_id)
        if prefs is None:
            return {"status": "skipped", "reason": "empty"}
        return {
            "status": "success",
            "license_codes": list(prefs.license_codes),
            "region_code": prefs.region_code,
        }
    finally:
        session.close()


@traced_worker_task
async def warm_bid_preference_task(ctx: dict[str, Any], user_id: int) -> dict[str, Any]:
    """관심 조건 저장 직후 그 조건 하나만 예열합니다.

    마이페이지 저장이 만든 조건은 다음 10분 주기 예열 전까지 '집계 중' 으로
    남습니다. 저장 라우트가 이 작업을 넣어 그 대기를 없앱니다. 실패를 예외로
    올리면 worker 가 같은 집계를 재시도하므로 status 로만 알립니다.
    """
    try:
        return await asyncio.to_thread(_warm_bid_preference_thread, user_id)
    except Exception as exc:
        logger.exception("관심 조건 예열 실패 (user_id=%s)", user_id)
        return {"status": "failed", **safe_error(exc)}


# --------------------------------------------------------------------------- #
# 비교 통계 스냅숏 보충
# --------------------------------------------------------------------------- #
#
# 비교 분석 요청 경로는 스냅숏이 하나라도 없거나 낡으면 실시간 집계 대신
# pending 으로 즉시 답합니다. 이 크론이 5분마다 빠진 스냅숏만 채워 pending
# 구간을 짧게 유지합니다. 신선하면 PK 조회 5건만 하고 끝납니다. 재집계가
# 5분을 넘을 수 있어 앞 실행이 남아 있으면 선점으로 건너뜁니다.
COMPARE_STATS_WARM_SCHEDULE_NAME = "compare_stats_snapshot_warm"
COMPARE_STATS_WARM_MINUTES = {0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55}
COMPARE_STATS_WARM_JOB_TIMEOUT_SECONDS = 3600
COMPARE_STATS_WARM_CLAIM_KEY = "bidbox:schedule:compare_stats_warm_claim"


def _warm_compare_stats_snapshots_thread() -> dict[str, Any]:
    """스냅숏이 없거나 낡았을 때만 재집계합니다.

    Session 은 생성 스레드 밖으로 나가면 안 되므로 여기서 만들고 닫습니다.
    """
    from src.app.services import compare_stats_snapshots

    session = SessionLocal()
    try:
        missing = compare_stats_snapshots.missing_or_stale_snapshot_keys(session)
        if not missing:
            return {"status": "skipped", "reason": "snapshots_fresh", "missing": []}
        outcome = compare_stats_snapshots.rebuild_compare_stats_snapshots(session)
        return {**outcome, "missing_before": missing}
    finally:
        session.close()


@traced_worker_task
@_record_schedule(COMPARE_STATS_WARM_SCHEDULE_NAME)
async def compare_stats_snapshot_warm_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """비교 통계 스냅숏이 없거나 낡았을 때만 다시 집계합니다.

    신선하면 재집계 없이 skipped 로 끝나 5분 주기가 부하를 만들지 않습니다.
    잡 타임아웃(3600초)이 주기(5분)보다 길어 앞 실행이 남아 있을 수 있으므로
    메인 화면 예열과 같은 선점으로 겹친 실행을 건너뜁니다.
    """
    claim = acquire_schedule_claim(
        "compare_stats_snapshot_warm",
        key=COMPARE_STATS_WARM_CLAIM_KEY,
        ttl_seconds=COMPARE_STATS_WARM_JOB_TIMEOUT_SECONDS,
    )
    if claim.status == ScheduleClaimStatus.ALREADY_CLAIMED:
        logger.info("비교 통계 스냅숏 보충이 이미 실행 중이어서 건너뜁니다.")
        return {"status": "skipped", "reason": "already_running"}
    if not claim.acquired:
        logger.warning(
            "Redis 접근 불가로 비교 통계 스냅숏 보충 선점 없이 진행합니다 (key=%s, status=%s)",
            COMPARE_STATS_WARM_CLAIM_KEY,
            claim.status.value,
        )

    try:
        outcome = await asyncio.to_thread(_warm_compare_stats_snapshots_thread)
    except Exception as exc:
        logger.exception("비교 통계 스냅숏 보충 실패")
        return {"status": "failed", **safe_error(exc)}
    finally:
        # 성공, 실패, 예외, 취소 어느 경로로 끝나도 자기 토큰일 때만 해제합니다.
        if claim.acquired and claim.token:
            release_schedule_claim(key=COMPARE_STATS_WARM_CLAIM_KEY, token=claim.token)
    logger.info("비교 통계 스냅숏 보충 완료: %s", outcome)
    return outcome


# --------------------------------------------------------------------------- #
# 시·도 용역 통계 RAG 캐시 예열
# --------------------------------------------------------------------------- #
#
# 시·도 단위 용역 통계 질문은 5년 창 집계가 다섯 번 돌아 첫 답이 1분을 넘습니다.
# 반면 질문 문구는 17개 시·도에서 거의 같은 형태로 반복됩니다. 수집 뒤와 하루
# 한 번 미리 계산해 두면 첫 질문이 캐시 적중으로 끝납니다. 예열 질문 목록과
# 계획 수립은 src/tasks/rag_stats_warm.py 한 곳에 둡니다.
RAG_STATS_WARM_SCHEDULE_NAME = "rag_stats_warm"
# 기존 야간 작업(02:00 수집, 03:00 재학습, 04:00 드리프트, 05:00 커버리지)과 낮
# 시간 증분 수집(평일 07:10 부터) 사이에 비는 시각입니다. 한 회차가 30분 안팎이라
# 06:00 에 시작해도 07:10 회차와 겹치지 않습니다.
RAG_STATS_WARM_HOUR = 6
RAG_STATS_WARM_MINUTE = 0
# 34개 질문의 5년 창 집계를 순차로 돌면 30분을 넘길 수 있습니다. 기본
# job_timeout(1800초)보다 길게 두고, 선점 TTL 도 같은 값으로 잡아 잡이 도는
# 동안 같은 예열이 겹쳐 돌지 않게 합니다.
RAG_STATS_WARM_JOB_TIMEOUT_SECONDS = 5400
RAG_STATS_WARM_CLAIM_KEY = "bidbox:schedule:rag_stats_warm_claim"
# 수집 뒤 훅이 큐에 넣는 작업 이름. worker.WorkerSettings.functions 의 함수 이름과
# 같아야 arq 가 실행합니다.
RAG_STATS_WARM_JOB_NAME = "warm_rag_region_stats_task"
# 예열 스레드가 취소 신호를 확인할 수 있게 실행 스레드에 심는 중단 플래그입니다.
_warm_stop_event: ContextVar[threading.Event | None] = ContextVar(
    "warm_rag_stats_stop_event", default=None
)


async def _enqueue_rag_stats_warm(ctx: dict[str, Any]) -> dict[str, Any]:
    """수집 뒤 예열을 arq 작업 큐에 넣고 적재 결과를 돌려줍니다.

    수집 태스크 안에서 예열을 직접 실행하면 수집 시험이 실제 DB 세션을 열고
    5년 창 집계 34개를 운영 MySQL 에 보냅니다. 또 Redis 선점 키를 써서 시험이
    운영 Redis 를 건드립니다. 큐에 넣기만 하면 수집 경로는 DB·Redis 상태와
    무관하게 끝나고, 실제 예열은 워커의 warm_rag_region_stats_task 가 순차로
    수행합니다. 적재 실패는 수집 결과를 바꾸지 않고 결과에만 드러냅니다.
    """
    if not settings.CHATBOT_BACKGROUND_ENABLED:
        logger.info("챗봇 배경 작업이 꺼져 있어 시·도 용역 통계 예열을 큐에 넣지 않습니다.")
        return {"status": "skipped", "reason": "chatbot_background_disabled"}
    redis = ctx.get("redis") if isinstance(ctx, dict) else None
    enqueue_job = getattr(redis, "enqueue_job", None)
    if redis is None or enqueue_job is None:
        logger.info("Arq redis 연결이 없어 시·도 용역 통계 예열을 큐에 넣지 않습니다.")
        return {"status": "skipped", "reason": "no_arq_redis"}
    try:
        job = await enqueue_job(RAG_STATS_WARM_JOB_NAME)
    except Exception as exc:
        logger.warning("시·도 용역 통계 예열 적재 실패: %s", summarize_error(exc))
        return {"status": "failed", "reason": "enqueue_failed", **safe_error(exc)}
    job_id = getattr(job, "job_id", None)
    logger.info("시·도 용역 통계 예열을 큐에 넣었습니다 (job_id=%s)", job_id)
    return {"status": "enqueued", "job_id": job_id}


def _warm_rag_stats_thread() -> dict[str, Any]:
    """예열을 스레드 전용 세션에서 수행합니다.

    Session 은 생성 스레드 밖으로 나가면 안 되므로 여기서 만들고 닫습니다.
    """
    from src.tasks.rag_stats_warm import warm_rag_region_stats

    session = SessionLocal()
    try:
        return warm_rag_region_stats(session, stop_event=_warm_stop_event.get())
    finally:
        session.close()


def _run_warm_thread_with_stop(stop_event: threading.Event) -> dict[str, Any]:
    token = _warm_stop_event.set(stop_event)
    try:
        return _warm_rag_stats_thread()
    finally:
        _warm_stop_event.reset(token)


async def _run_rag_stats_warm() -> dict[str, Any]:
    """선점을 잡고 예열을 실행하며, 실패는 예외 대신 결과로 돌려줍니다.

    크론(warm_rag_region_stats_task)과 수집 뒤 훅이 큐에 넣은 작업이 이 진입점을
    씁니다. 수집 태스크는 이 함수를 직접 부르지 않고 enqueue 만 합니다. 예열이
    실패해도 수집 결과를 바꾸지 않아야 하고, 앞선 예열이 아직 돌고 있으면 겹쳐
    돌지 않도록 warm_home_summary_task 와 같은 Redis 선점을 씁니다.
    """
    if not settings.CHATBOT_BACKGROUND_ENABLED:
        logger.info("챗봇 배경 작업이 꺼져 있어 시·도 용역 통계 예열을 건너뜁니다.")
        return {"status": "skipped", "reason": "chatbot_background_disabled"}
    claim = await asyncio.to_thread(
        acquire_schedule_claim,
        RAG_STATS_WARM_SCHEDULE_NAME,
        key=RAG_STATS_WARM_CLAIM_KEY,
        ttl_seconds=RAG_STATS_WARM_JOB_TIMEOUT_SECONDS,
    )
    if claim.status == ScheduleClaimStatus.ALREADY_CLAIMED:
        logger.info("시·도 용역 통계 예열이 이미 실행 중이어서 건너뜁니다.")
        return {"status": "skipped", "reason": "already_running"}
    if not claim.acquired:
        logger.warning(
            "Redis 접근 불가로 시·도 용역 통계 예열 선점 없이 진행합니다 (key=%s, status=%s)",
            RAG_STATS_WARM_CLAIM_KEY,
            claim.status.value,
        )

    loop = asyncio.get_running_loop()
    stop_event = threading.Event()
    done = asyncio.Event()
    holder: dict[str, Any] = {}

    def _runner() -> None:
        try:
            holder["outcome"] = _run_warm_thread_with_stop(stop_event)
        except BaseException as exc:
            holder["error"] = exc
        finally:
            loop.call_soon_threadsafe(done.set)

    try:
        loop.run_in_executor(None, _runner)
        try:
            await done.wait()
        except asyncio.CancelledError:
            # to_thread 와 달리 실행 중 스레드는 취소되지 않습니다. 다음 질문을
            # 시작하지 않도록 중단 신호를 주고, 현재 질문이 끝나 스레드가 종료된
            # 뒤에만 선점 키를 풀어 다음 회차와 겹쳐 돌지 않게 합니다.
            stop_event.set()
            while not done.is_set():
                try:
                    await done.wait()
                except asyncio.CancelledError:
                    continue
            raise
        error = holder.get("error")
        if error is not None:
            raise error
        outcome = holder["outcome"]
    except Exception as exc:
        logger.exception("시·도 용역 통계 예열 실패")
        return {"status": "failed", **safe_error(exc)}
    finally:
        # 성공, 실패, 예외, 취소 어느 경로로 끝나도 자기 토큰일 때만 해제합니다.
        if claim.acquired and claim.token:
            await asyncio.to_thread(
                release_schedule_claim,
                key=RAG_STATS_WARM_CLAIM_KEY,
                token=claim.token,
            )
    logger.info("시·도 용역 통계 예열 완료: %s", outcome)
    return outcome


@traced_worker_task
@_record_schedule(RAG_STATS_WARM_SCHEDULE_NAME)
async def warm_rag_region_stats_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """하루 한 번 시·도 용역 통계 RAG 캐시를 미리 채웁니다.

    캐시 TTL(1시간)이 회차 간격보다 짧은 시간대는 낮 시간 증분 수집 뒤 훅이
    메웁니다. 이 크론은 야간 수집 뒤 비는 이른 아침 구간을 담당합니다.
    """
    return await _run_rag_stats_warm()


# ============================================================================
# 4단계 부정당 제재 일일 수집 (설계서 8.2)
# ============================================================================

SANCTION_SYNC_SCHEDULE_NAME = "sanction_sync"
# 05:20 KST. 월요일 05:00 낙찰결과 커버리지, 06:00 용역 예비가격 증분과
# 겹치지 않으면서 야간 수집(02:00) 결과를 본 뒤에 돕니다.
SANCTION_SYNC_HOUR = 5
SANCTION_SYNC_MINUTE = 20
SANCTION_SYNC_JOB_TIMEOUT_SECONDS = 3600
# 첫 실행에는 직전 성공 기록이 없으므로 최근 3년을 훑습니다. API 가 조회 시점에
# 유효한 제재만 돌려주므로 이후 회차는 하루치 증분이면 충분하지만, 첫 회차가
# 30일만 보면 그 전에 시작해 아직 유효한 제재가 영구 누락됩니다. 부정당업자
# 입찰참가자격 제한의 법정 상한이 2년(국가계약법 시행령 제76조)이므로 공고
# 마감 여유를 더해 3년(윤년 포함 1,096일)을 최소 범위로 둡니다.
SANCTION_SYNC_INITIAL_LOOKBACK_DAYS = 365 * 3 + 1


def _sanction_sync_start_date(session: Session, today: date) -> tuple[date, bool]:
    """직전 성공 수집 다음 날과 첫 실행 여부를 돌려준다.

    우선순위는 영구 실행 이력(`schedule_run_log`)이고, 없으면
    `g2b_sanctions` 의 마지막 수집 시각을 쓴다. 둘 다 없으면 첫 실행으로 보고
    3년 전부터 훑는다. 오늘 성공 기록이 있어도 오늘을 다시 조회해 공백 없이
    멱등하게 upsert 한다.
    """
    last_started_at = session.execute(
        select(ScheduleRunLog.started_at)
        .where(
            ScheduleRunLog.schedule_name == SANCTION_SYNC_SCHEDULE_NAME,
            ScheduleRunLog.success.is_(True),
        )
        .order_by(ScheduleRunLog.started_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if last_started_at is not None:
        return min(kst_now(last_started_at).date() + timedelta(days=1), today), False

    last_fetched_at = session.execute(select(func.max(G2BSanction.fetched_at))).scalar_one_or_none()
    if last_fetched_at is not None:
        return min(kst_now(last_fetched_at).date() + timedelta(days=1), today), False

    return today - timedelta(days=SANCTION_SYNC_INITIAL_LOOKBACK_DAYS), True


@traced_worker_task
@_record_schedule(SANCTION_SYNC_SCHEDULE_NAME)
async def sanction_sync_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """매일 05:20 KST, 부정당제재를 기간 조회해 `g2b_sanctions` 에 누적한다.

    조달청 API 는 만료·해제 건을 돌려주지 않으므로 응답에서 사라진 행을
    지우지 않는다. 키가 비어 있으면 HTTP 호출 없이 `disabled` 로 끝낸다.
    """
    if not settings.G2B_USRINFO_SERVICE_KEY.strip():
        logger.info("G2B_USRINFO_SERVICE_KEY 가 비어 있어 부정당제재 수집을 건너뜁니다.")
        return {"status": "disabled", "reason": "G2B_USRINFO_SERVICE_KEY 미설정"}

    def _sync() -> Any:
        # 호출 시점 import 로 worker.py 와의 순환 import 를 피합니다.
        import httpx

        from src.app.services.business.sanction_store import (
            ingest_sanctions,
            record_coverage_start,
        )

        session = SessionLocal()
        try:
            end_date = kst_today()
            start_date, is_initial = _sanction_sync_start_date(session, end_date)
            with httpx.Client() as client:
                result = ingest_sanctions(
                    session,
                    client=client,
                    service_key=settings.G2B_USRINFO_SERVICE_KEY,
                    start_date=start_date,
                    end_date=end_date,
                    now=utcnow(),
                )
            # 첫 수집만 전체 범위를 대표한다. 증분 회차의 시작일로 범위를 덮으면
            # 아직 백필하지 않은 과거를 수집한 것처럼 보이게 된다.
            if is_initial and result.status == "success":
                record_coverage_start(start_date)
            return result
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    try:
        result = await asyncio.to_thread(_sync)
    except Exception as exc:
        logger.exception("부정당제재 수집 실패")
        return {"status": "failed", **safe_error(exc)}

    logger.info(
        "부정당제재 수집 완료: 수집 %d건, 신규 %d건, 갱신 %d건",
        result.fetched,
        result.inserted,
        result.updated,
    )
    return {
        "status": result.status,
        "fetched": result.fetched,
        "inserted": result.inserted,
        "updated": result.updated,
    }


# ============================================================================
# 4단계 낙찰 실적 자동 산출 (설계서 8.3)
# ============================================================================

WIN_RECORDS_REFRESH_SCHEDULE_NAME = "win_records_refresh"
# 03:50 KST. 월요일 03:00 주간 재학습, 04:00 드리프트 감시, 05:20 제재 수집과
# 겹치지 않으면서 야간 수집(02:00) 결과를 본 뒤에 돕니다.
WIN_RECORDS_REFRESH_HOUR = 3
WIN_RECORDS_REFRESH_MINUTE = 50
WIN_RECORDS_REFRESH_JOB_TIMEOUT_SECONDS = 3600


@traced_worker_task
@_record_schedule(WIN_RECORDS_REFRESH_SCHEDULE_NAME)
async def win_records_refresh_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """매일 03:50 KST, 등록 회원의 낙찰 실적을 `account_win_records` 에 다시 쓴다.

    사업자번호 암호화 키(D1)나 복호화 모듈이 아직 없으면 DB 를 훑지 않고
    `disabled` 로 끝난다. 집계 실패는 예외 대신 status 로 드러낸다.
    """
    if not str(getattr(settings, "BIZNO_ENCRYPTION_KEY", "")).strip():
        logger.info("BIZNO_ENCRYPTION_KEY 가 비어 있어 낙찰 실적 산출을 건너뜁니다.")
        return {"status": "disabled", "reason": "BIZNO_ENCRYPTION_KEY 미설정"}

    def _refresh() -> Any:
        # 호출 시점 import 로 worker.py 와의 순환 import 를 피합니다.
        from src.app.services.business.win_records import refresh_win_records

        session = SessionLocal()
        try:
            return refresh_win_records(session, now=utcnow())
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    try:
        result = await asyncio.to_thread(_refresh)
    except ImportError as exc:
        logger.info("사업자번호 복호화 모듈이 없어 낙찰 실적 산출을 건너뜁니다: %s", exc)
        return {"status": "disabled", "reason": "identity 모듈 없음"}
    except Exception as exc:
        logger.exception("낙찰 실적 산출 실패")
        return {"status": "failed", **safe_error(exc)}

    logger.info(
        "낙찰 실적 산출 완료: 사용자 %d명, 훑은 행 %d건, 기록 %d건",
        result.users,
        result.rows_scanned,
        result.records_written,
    )
    return {
        "status": "success",
        "users": result.users,
        "rows_scanned": result.rows_scanned,
        "records_written": result.records_written,
    }


# ============================================================================
# ML 자동 승격 매일 워커 작업
# ============================================================================

ML_AUTO_PROMOTION_SCHEDULE_NAME = "ml_auto_promotion"
# 05:30 KST. 월요일 03:00 주간 재학습, 매일 04:00 드리프트 감시, 05:00 커버리지,
# 05:20 제재 수집, 06:00 예정가격/06:10 밴드 레짐과 겹치지 않는 시각입니다.
ML_AUTO_PROMOTION_HOUR = 5
ML_AUTO_PROMOTION_MINUTE = 30
ML_AUTO_PROMOTION_JOB_TIMEOUT_SECONDS = 3600
ML_AUTO_PROMOTION_CLAIM_KEY = "bidbox:schedule:ml_auto_promotion_claim"
ML_AUTO_PROMOTION_CLAIM_TTL_SECONDS = max(
    ML_AUTO_PROMOTION_JOB_TIMEOUT_SECONDS, SCHEDULE_CLAIM_MIN_TTL_SECONDS
)
ML_AUTO_PROMOTION_SUCCESS_STATUSES = frozenset(
    {"skipped", "no_candidate", "held", "pending", "promoted", "rolled_back", "kept_current"}
)


def _acquire_ml_auto_promotion_claim() -> ScheduleClaimResult:
    return acquire_schedule_claim(
        "ml_auto_promotion",
        key=ML_AUTO_PROMOTION_CLAIM_KEY,
        ttl_seconds=ML_AUTO_PROMOTION_CLAIM_TTL_SECONDS,
    )


def _weekly_retrain_claim_held() -> bool:
    """주간·드리프트 재학습이 같은 선점 키를 잡고 있으면 True 를 돌려줍니다."""
    client = get_schedule_redis_conn().client()
    if client is None:
        return False
    try:
        return bool(client.get(WEEKLY_RETRAIN_CLAIM_KEY))
    except Exception as exc:
        logger.warning("재학습 선점 상태 조회 실패: %s", exc)
        return False


def _run_ml_auto_promotion_engine() -> dict[str, Any]:
    from src.ml.auto_promotion import run_auto_promotion

    session = SessionLocal()
    try:
        return run_auto_promotion(
            session=session,
            apply=True,
            enabled=bool(getattr(settings, "ML_AUTO_PROMOTION_ENABLED", False)),
        )
    finally:
        session.close()


def _normalize_ml_auto_promotion_result(result: dict[str, Any]) -> dict[str, Any]:
    """현재 모델이 낫다는 정상 판정을 승격 실행 실패와 구분합니다.

    엔진은 둘 다 rejected 로 돌려주므로 그대로 두면 교체하지 않은 날마다
    실행 이력과 알림이 실패로 남습니다.
    """
    if result.get("status") != "rejected":
        return result
    if "promotion_failed" in (result.get("reason_codes") or []):
        return result
    return {**result, "status": "kept_current", "engine_status": "rejected"}


def _ml_auto_promotion_notification_lines(result: dict[str, Any], status_label: str) -> list[str]:
    lines = [
        f"결과: {status_label} ({result.get('status')})",
        f"서빙 버전: {result.get('serving_version') or '-'}",
        f"후보 버전: {result.get('candidate_version') or result.get('version') or '-'}",
    ]
    reason_codes = result.get("reason_codes") or result.get("reason")
    if reason_codes:
        lines.append(f"사유: {reason_codes}")
    reasons = result.get("reasons")
    if reasons:
        for reason in reasons[:3]:
            lines.append(f"- {reason}")
    metrics = result.get("metrics") or {}
    if "not_applicable_excluded_count" in metrics:
        excluded_count = metrics.get("not_applicable_excluded_count")
        excluded_reasons = metrics.get("not_applicable_exclusion_reasons") or {}
        lines.append(f"예측 비적용 제외: {excluded_count}건 {excluded_reasons}")
    if metrics.get("shared_error_count"):
        lines.append(f"공통 실패: {metrics.get('shared_error_count')}건")
    if metrics.get("excluded_count"):
        lines.append(f"표본 제외: {metrics.get('excluded_count')}건")
    return lines


async def _notify_ml_auto_promotion_result(result: dict[str, Any]) -> None:
    status = str(result.get("status") or "")
    if status == "kept_current" and result.get("already_judged"):
        # 같은 후보를 이미 거부해 알린 뒤이므로 매일 되풀이하지 않습니다.
        return
    mapping = {
        "kept_current": ("ML 자동 승격 판정: 현재 모델 유지", "교체 안 함", "info"),
        "promoted": ("ML 자동 승격 완료", "승격", "info"),
        "rolled_back": ("ML 자동 승격 복구", "복구", "warning"),
        "held": ("ML 자동 승격 보류", "보류", "warning"),
        "pending": ("ML 자동 승격 보류", "보류", "warning"),
        "rejected": ("ML 자동 승격 실패", "실패", "error"),
        "rollback_failed": ("ML 자동 승격 실패", "복구 실패", "error"),
        "failed": ("ML 자동 승격 실패", "실패", "error"),
    }
    entry = mapping.get(status)
    if entry is None:
        return
    title, status_label, level = entry
    try:
        await notify(
            title,
            _ml_auto_promotion_notification_lines(result, status_label),
            level=level,
        )
    except Exception as exc:
        logger.warning("ML 자동 승격 알림 발신 실패: %s", exc)


@traced_worker_task
@_record_schedule(
    ML_AUTO_PROMOTION_SCHEDULE_NAME,
    success_statuses=ML_AUTO_PROMOTION_SUCCESS_STATUSES,
)
async def ml_auto_promotion_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """매일 05:30 KST, 꺼져 있지 않으면 자동 승격 엔진을 한 번 돌립니다."""
    if not bool(getattr(settings, "ML_AUTO_PROMOTION_ENABLED", False)):
        logger.info("자동 승격이 비활성화되어 있어 건너뜁니다.")
        return {"status": "skipped", "reason": "disabled"}

    # worker.py 가 이 모듈을 import 하므로 순환 import 를 피해 호출 시점에 가져옵니다.
    from src.tasks.worker import heavy_task_guard

    async with heavy_task_guard("ml_auto_promotion_task"):
        claim = _acquire_ml_auto_promotion_claim()
        if claim.status == ScheduleClaimStatus.ALREADY_CLAIMED:
            logger.info("ML 자동 승격이 이미 실행 중이어서 건너뜁니다.")
            return {"status": "skipped", "reason": "already_running"}
        if not claim.acquired:
            logger.warning(
                "Redis 접근 불가로 ML 자동 승격 선점 없이 진행합니다 (key=%s, status=%s)",
                ML_AUTO_PROMOTION_CLAIM_KEY,
                claim.status.value,
            )

        try:
            if await asyncio.to_thread(_weekly_retrain_claim_held):
                logger.info("재학습이 진행 중이어서 ML 자동 승격을 건너뜁니다.")
                return {"status": "skipped", "reason": "retrain_running"}
            try:
                result = _normalize_ml_auto_promotion_result(
                    await asyncio.to_thread(_run_ml_auto_promotion_engine)
                )
            except Exception as exc:
                logger.exception("ML 자동 승격 실행 실패")
                result = {"status": "failed", **safe_error(exc)}
            await _notify_ml_auto_promotion_result(result)
            return result
        finally:
            if claim.acquired and claim.token:
                release_schedule_claim(key=ML_AUTO_PROMOTION_CLAIM_KEY, token=claim.token)


# ---------------------------------------------------------------------------
# 코어4 하한율 초과분 모델 정기 재학습·자동 교체
# ---------------------------------------------------------------------------
CORE4_FLOOR_RETRAIN_SCHEDULE_NAME = "core4_floor_retrain"
# 00:30 KST. 매일 02:00 데이터 최신화, 월요일 03:00 주간 재학습, 매일 04:00
# 드리프트 감시, 매일 05:30 자동 승격과 겹치지 않는 시각입니다. 후보 학습은
# 7일 간격으로만 하고, 대기 중 후보의 짝 비교는 매일 이 슬롯에서 확인합니다.
CORE4_FLOOR_RETRAIN_HOUR = 0
CORE4_FLOOR_RETRAIN_MINUTE = 30
CORE4_FLOOR_RETRAIN_JOB_TIMEOUT_SECONDS = 10800
CORE4_FLOOR_RETRAIN_CLAIM_KEY = "bidbox:schedule:core4_floor_retrain_claim"
CORE4_FLOOR_RETRAIN_CLAIM_TTL_SECONDS = max(
    CORE4_FLOOR_RETRAIN_JOB_TIMEOUT_SECONDS, SCHEDULE_CLAIM_MIN_TTL_SECONDS
)
CORE4_FLOOR_RETRAIN_SUCCESS_STATUSES = frozenset(
    {
        "disabled",
        "fresh",
        "wait",
        "reject",
        "promoted",
        "rolled_back",
        "skipped",
    }
)


def _acquire_core4_floor_retrain_claim() -> ScheduleClaimResult:
    return acquire_schedule_claim(
        "core4_floor_retrain",
        key=CORE4_FLOOR_RETRAIN_CLAIM_KEY,
        ttl_seconds=CORE4_FLOOR_RETRAIN_CLAIM_TTL_SECONDS,
    )


def _core4_floor_conflicting_claim_held() -> bool:
    """무거운 다른 스케줄 선점이 살아 있으면 True 를 돌려줍니다."""
    client = get_schedule_redis_conn().client()
    if client is None:
        return False
    watched = (
        SCHEDULE_COLLECTION_CLAIM_KEY,
        WEEKLY_RETRAIN_CLAIM_KEY,
        DRIFT_MONITOR_CLAIM_KEY,
        ML_AUTO_PROMOTION_CLAIM_KEY,
    )
    try:
        return any(bool(client.get(key)) for key in watched)
    except Exception as exc:
        logger.warning("코어4 재학습 충돌 선점 상태 조회 실패: %s", exc)
        return False


def _run_core4_floor_retrain_engine() -> dict[str, Any]:
    from src.ml.core4_floor_retrain import run_core4_floor_retrain

    session = SessionLocal()
    try:
        return run_core4_floor_retrain(session=session)
    finally:
        session.close()


async def _notify_core4_floor_retrain_result(result: dict[str, Any]) -> None:
    payload = result.get("notification") if isinstance(result, dict) else None
    if not isinstance(payload, dict):
        return
    title = str(payload.get("title") or "").strip()
    if not title:
        return
    lines = [str(line) for line in (payload.get("lines") or [])]
    level = str(payload.get("level") or "info")
    try:
        await notify(title, lines, level=level)
    except Exception as exc:
        logger.warning("코어4 하한율 재학습 알림 발신 실패: %s", exc)


@traced_worker_task
@_record_schedule(
    CORE4_FLOOR_RETRAIN_SCHEDULE_NAME,
    success_statuses=CORE4_FLOOR_RETRAIN_SUCCESS_STATUSES,
)
async def core4_floor_retrain_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """매일 00:30 KST, 스위치가 켜져 있고 주기가 되었거나 대기 후보가 있으면 실행합니다."""
    from src.app.core import config as app_config

    if not bool(getattr(app_config, "ML_CORE4_FLOOR_MODEL_ENABLED", False)):
        logger.info("코어4 하한율 모델 스위치가 꺼져 있어 정기 재학습을 건너뜁니다.")
        return {"status": "disabled", "reason": "ML_CORE4_FLOOR_MODEL_ENABLED=false"}

    if not bool(getattr(app_config, "ML_CORE4_FLOOR_RETRAIN_ENABLED", False)):
        logger.info("코어4 하한율 정기 재학습 스위치가 꺼져 있어 작업을 건너뜁니다.")
        return {"status": "disabled", "reason": "ML_CORE4_FLOOR_RETRAIN_ENABLED=false"}

    # worker.py 가 이 모듈을 import 하므로 순환 import 를 피해 호출 시점에 가져옵니다.
    from src.tasks.worker import heavy_task_guard

    async with heavy_task_guard("core4_floor_retrain_task"):
        claim = _acquire_core4_floor_retrain_claim()
        if claim.status == ScheduleClaimStatus.ALREADY_CLAIMED:
            logger.info("코어4 하한율 정기 재학습이 이미 실행 중이어서 건너뜁니다.")
            return {"status": "skipped", "reason": "already_running"}
        if not claim.acquired:
            logger.error(
                "코어4 하한율 정기 재학습 claim 획득 실패 (fail-closed, status=%s, detail=%s)",
                claim.status.value,
                claim.detail,
            )
            return {
                "status": "failed",
                "reason": claim.status.value,
                "error": claim.detail,
            }

        try:
            if await asyncio.to_thread(_core4_floor_conflicting_claim_held):
                logger.info("다른 무거운 작업 선점이 살아 있어 코어4 재학습을 건너뜁니다.")
                return {"status": "skipped", "reason": "conflicting_heavy_task"}
            try:
                result = await asyncio.to_thread(_run_core4_floor_retrain_engine)
            except Exception as exc:
                logger.exception("코어4 하한율 정기 재학습 실행 실패")
                result = {"status": "failed", **safe_error(exc)}
                with suppress(Exception):
                    await notify_task_failure(
                        "코어4 하한율 정기 재학습", str(result.get("error") or exc)
                    )
            await _notify_core4_floor_retrain_result(result)
            return result
        finally:
            if claim.acquired and claim.token:
                release_schedule_claim(key=CORE4_FLOOR_RETRAIN_CLAIM_KEY, token=claim.token)


# ---------------------------------------------------------------------------
# 4개 업종 학습 범위 비교: 개찰 전 예측 저장과 개찰 뒤 자동 채점
# ---------------------------------------------------------------------------
CORE4_PROSPECTIVE_PREDICT_TASK_NAME = "core4_prospective_predict_task"
CORE4_PROSPECTIVE_SCORE_TASK_NAME = "core4_prospective_score_task"
CORE4_PROSPECTIVE_MODULE = "src.ml.core4_prospective"
CORE4_PROSPECTIVE_PROJECT_ROOT = Path(__file__).resolve().parents[2]
CORE4_PROSPECTIVE_JOB_TIMEOUT_SECONDS = 3600


async def _run_core4_prospective_cli(subcommand: str) -> dict[str, Any]:
    """비교 실험은 별도 프로세스에서 돌려 서빙 프로세스 전역 상태를 건드리지 않는다."""
    args = [sys.executable, "-m", CORE4_PROSPECTIVE_MODULE, subcommand]
    try:
        process = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(CORE4_PROSPECTIVE_PROJECT_ROOT),
        )
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                process.communicate(),
                timeout=CORE4_PROSPECTIVE_JOB_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            process.kill()
            await process.communicate()
            logger.error("코어4 비교 실험 %s 작업이 제한 시간을 넘어 종료되었습니다.", subcommand)
            return {"status": "failed", "reason": "timeout", "command": subcommand}
    except Exception as exc:
        logger.exception("코어4 비교 실험 %s 작업 실행 실패", subcommand)
        return {"status": "failed", **safe_error(exc), "command": subcommand}

    stdout_text = stdout_bytes.decode("utf-8", errors="replace").strip()
    stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()
    if process.returncode != 0:
        logger.error(
            "코어4 비교 실험 %s 작업 실패 (code=%s): %s",
            subcommand,
            process.returncode,
            stderr_text[-1000:],
        )
        payload: Any = None
        if stdout_text:
            try:
                payload = json.loads(stdout_text)
            except json.JSONDecodeError:
                payload = None
        result: dict[str, Any] = payload if isinstance(payload, dict) else {}
        result.setdefault("status", "failed")
        if result.get("status") == "ok":
            result["status"] = "failed"
        result.setdefault("reason", "nonzero_exit")
        result["returncode"] = process.returncode
        result["command"] = subcommand
        result["stderr"] = stderr_text[-1000:]
        return result
    try:
        payload = json.loads(stdout_text) if stdout_text else {}
    except json.JSONDecodeError:
        payload = {"stdout": stdout_text[-1000:]}
    if isinstance(payload, dict):
        payload.setdefault("status", "ok")
        return payload
    return {"status": "ok", "result": payload}


def _core4_prospective_failure_counts(result: Any) -> tuple[int, list[str]]:
    outcome = result if isinstance(result, dict) else {}
    failures = outcome.get("failures")
    raw_failed = outcome.get("failed_count")
    if isinstance(raw_failed, int) and not isinstance(raw_failed, bool):
        failed_count = raw_failed
    elif isinstance(failures, list):
        failed_count = len(failures)
    else:
        failed_count = 1
    error_types: set[str] = set()
    if isinstance(failures, list):
        for item in failures:
            if isinstance(item, dict) and item.get("error_type"):
                error_types.add(str(item["error_type"]))
    single_type = outcome.get("error_type")
    if single_type:
        error_types.add(str(single_type))
    if not error_types:
        reason = str(outcome.get("reason") or "")
        if reason == "timeout":
            error_types.add("TimeoutError")
        elif reason:
            error_types.add(reason)
        else:
            error_types.add("UnknownError")
    return failed_count, sorted(error_types)


def _notify_core4_prospective_failure(
    task_title: str,
) -> Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]:
    """성공이 아닌 비교 실험 결과를 건수·오류 종류만으로 알립니다."""

    def decorator(task: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        @wraps(task)
        async def wrapped(*args: Any, **kwargs: Any) -> Any:
            try:
                result = await task(*args, **kwargs)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                summary = f"실패 1건 / 오류 종류: {type(exc).__name__}"
                try:
                    await notify_task_failure(task_title, summary)
                except Exception:
                    logger.warning("코어4 비교 실험 실패 알림 발신 실패 (무시됨): %s", task_title)
                raise
            if isinstance(result, dict) and result.get("status") == "ok":
                return result
            failed_count, error_types = _core4_prospective_failure_counts(result)
            summary = f"실패 {failed_count}건 / 오류 종류: {', '.join(error_types)}"
            try:
                await notify_task_failure(task_title, summary)
            except Exception:
                logger.warning("코어4 비교 실험 실패 알림 발신 실패 (무시됨): %s", task_title)
            return result

        return wrapped

    return decorator


@traced_worker_task
@_notify_core4_prospective_failure("코어4 개찰 전 예측 비교")
@_record_schedule(CORE4_PROSPECTIVE_PREDICT_TASK_NAME, success_statuses=frozenset({"ok"}))
async def core4_prospective_predict_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """매일 07:17 KST, 아직 마감·개찰 전인 대상 공고에 세 예측을 저장합니다."""
    return await _run_core4_prospective_cli("predict")


@traced_worker_task
@_notify_core4_prospective_failure("코어4 개찰 후 채점 비교")
@_record_schedule(CORE4_PROSPECTIVE_SCORE_TASK_NAME, success_statuses=frozenset({"ok"}))
async def core4_prospective_score_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """매일 07:47 KST, 개찰 결과가 생긴 예측 기록을 자동 채점합니다."""
    return await _run_core4_prospective_cli("score")
