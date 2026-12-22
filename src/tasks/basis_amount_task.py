"""
src/tasks/basis_amount_task.py

용역 기초금액·예비가격 범위 정기 수집 태스크.

평일·주말 모두 매시 한 번 최근 2일 구간을, 하루 한 번 최근 7일 구간을 나라장터
등록일시 기준으로 다시 받아 `bid_basis_amounts` 에 멱등 저장합니다. 두 실행은
같은 Redis claim 키를 써서 겹치면 한쪽이 건너뛰고, 실패는 결과의 status 로
드러내 조용히 success 로 끝나지 않습니다.

설정 값은 이 모듈 상수로 둡니다(환경변수 추가 없음). arq 크론은 컨테이너
TZ(Asia/Seoul)를 따르는 KST 기준이므로 시각 상수도 KST 이며, 매시 10분 증분 수집·판정 크론·야간 수집과 겹치지 않는
분을 고릅니다.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from src.app.core.db import SessionLocal
from src.app.core.observability import traced_worker_task
from src.app.core.timeutil import kst_today
from src.app.services.basis_amounts import (
    BasisAmountSaveResult,
    collect_basis_amounts,
    upsert_basis_amounts,
)
from src.tasks.error_payload import safe_error
from src.tasks.scheduled_tasks import (
    SCHEDULE_CLAIM_MIN_TTL_SECONDS,
    ScheduleClaimResult,
    ScheduleClaimStatus,
    _record_schedule,
    acquire_schedule_claim,
    release_schedule_claim,
)

logger = logging.getLogger(__name__)

BASIS_AMOUNT_SCHEDULE_NAME = "basis_amount_collect"
BASIS_AMOUNT_HOURLY_SCHEDULE_NAME = "basis_amount_hourly"
BASIS_AMOUNT_DAILY_SCHEDULE_NAME = "basis_amount_daily"
BASIS_AMOUNT_HOURLY_JOB_NAME = "basis_amount_hourly_task"
BASIS_AMOUNT_DAILY_JOB_NAME = "basis_amount_daily_task"
BASIS_AMOUNT_JOB_TIMEOUT_SECONDS = 2400
BASIS_AMOUNT_HOURLY_JOB_TIMEOUT_SECONDS = 2400
BASIS_AMOUNT_DAILY_JOB_TIMEOUT_SECONDS = 2400
BASIS_AMOUNT_CLAIM_KEY = "bidbox:schedule:basis_amount_collect_claim"
BASIS_AMOUNT_CLAIM_TTL_SECONDS = max(
    int(BASIS_AMOUNT_DAILY_JOB_TIMEOUT_SECONDS),
    SCHEDULE_CLAIM_MIN_TTL_SECONDS,
)
BASIS_AMOUNT_HOURLY_LOOKBACK_DAYS = 2
BASIS_AMOUNT_DAILY_LOOKBACK_DAYS = 7
# KST 기준. 매시 10분 증분 수집, 판정(18:30·12:40 KST), 야간 수집(02:00~06:00)과
# 겹치지 않도록 5분 배수도 피합니다.
BASIS_AMOUNT_HOURLY_CRON_MINUTE = 23
BASIS_AMOUNT_DAILY_CRON_HOUR = 0
BASIS_AMOUNT_DAILY_CRON_MINUTE = 27


def basis_amount_window_dates(
    lookback_days: int, now_utc: datetime | None = None
) -> tuple[str, str]:
    """KST 달력 기준 최근 lookback_days 일(당일 포함)의 YYYYMMDD 시작·종료일."""
    if lookback_days < 1:
        raise ValueError("lookback_days 는 1 이상이어야 합니다")
    today = kst_today(now_utc)
    start = today - timedelta(days=lookback_days - 1)
    return start.strftime("%Y%m%d"), today.strftime("%Y%m%d")


def _acquire_basis_amount_claim(schedule_name: str) -> ScheduleClaimResult:
    return acquire_schedule_claim(
        schedule_name,
        key=BASIS_AMOUNT_CLAIM_KEY,
        ttl_seconds=BASIS_AMOUNT_CLAIM_TTL_SECONDS,
    )


def _empty_result(status: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": status,
        "fetched": 0,
        "inserted": 0,
        "updated": 0,
        "blank": 0,
        "unchanged": 0,
        "stale": 0,
    }
    payload.update(extra)
    return payload


async def _collect_window(lookback_days: int, *, now_utc: datetime | None = None) -> dict[str, Any]:
    start_date, end_date = basis_amount_window_dates(lookback_days, now_utc)
    save_totals = BasisAmountSaveResult()

    def sink(rows: list[dict[str, Any]]) -> BasisAmountSaveResult:
        session = SessionLocal()
        try:
            outcome = upsert_basis_amounts(session, rows)
            session.commit()
            save_totals.add(outcome)
            return outcome
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    collection = await collect_basis_amounts(start_date, end_date, sink)
    return {
        "status": "success",
        "window_start": start_date,
        "window_end": end_date,
        "fetched": collection.fetched,
        **save_totals.as_dict(),
    }


async def _run_basis_amount_task(schedule_name: str, lookback_days: int) -> dict[str, Any]:
    claim = _acquire_basis_amount_claim(schedule_name)
    if claim.status == ScheduleClaimStatus.ALREADY_CLAIMED:
        logger.info("기초금액 수집 고리가 이미 실행 중이라 이번 실행을 건너뜁니다")
        return _empty_result("skipped", reason="already_running")
    if not claim.acquired:
        logger.warning("기초금액 수집 선점을 얻지 못해 선점 없이 진행합니다: %s", claim.status)

    try:
        return await _collect_window(lookback_days)
    except Exception as exc:
        logger.exception("기초금액 수집 실행 실패")
        error_payload = safe_error(exc)
        return _empty_result(
            "failed",
            reason=error_payload["error"],
            **error_payload,
        )
    finally:
        if claim.acquired and claim.token:
            release_schedule_claim(key=BASIS_AMOUNT_CLAIM_KEY, token=claim.token)


@traced_worker_task
@_record_schedule(BASIS_AMOUNT_HOURLY_SCHEDULE_NAME)
async def basis_amount_hourly_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """매시 한 번 최근 2일 기초금액·예비가격 범위를 수집합니다."""
    del ctx
    return await _run_basis_amount_task(
        BASIS_AMOUNT_HOURLY_SCHEDULE_NAME,
        BASIS_AMOUNT_HOURLY_LOOKBACK_DAYS,
    )


@traced_worker_task
@_record_schedule(BASIS_AMOUNT_DAILY_SCHEDULE_NAME)
async def basis_amount_daily_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """하루 한 번 최근 7일 기초금액·예비가격 범위를 수집합니다."""
    del ctx
    return await _run_basis_amount_task(
        BASIS_AMOUNT_DAILY_SCHEDULE_NAME,
        BASIS_AMOUNT_DAILY_LOOKBACK_DAYS,
    )


__all__ = [
    "BASIS_AMOUNT_CLAIM_KEY",
    "BASIS_AMOUNT_CLAIM_TTL_SECONDS",
    "BASIS_AMOUNT_DAILY_CRON_HOUR",
    "BASIS_AMOUNT_DAILY_CRON_MINUTE",
    "BASIS_AMOUNT_DAILY_JOB_NAME",
    "BASIS_AMOUNT_DAILY_JOB_TIMEOUT_SECONDS",
    "BASIS_AMOUNT_DAILY_LOOKBACK_DAYS",
    "BASIS_AMOUNT_DAILY_SCHEDULE_NAME",
    "BASIS_AMOUNT_HOURLY_CRON_MINUTE",
    "BASIS_AMOUNT_HOURLY_JOB_NAME",
    "BASIS_AMOUNT_HOURLY_JOB_TIMEOUT_SECONDS",
    "BASIS_AMOUNT_HOURLY_LOOKBACK_DAYS",
    "BASIS_AMOUNT_HOURLY_SCHEDULE_NAME",
    "BASIS_AMOUNT_JOB_TIMEOUT_SECONDS",
    "BASIS_AMOUNT_SCHEDULE_NAME",
    "basis_amount_daily_task",
    "basis_amount_hourly_task",
    "basis_amount_window_dates",
]
