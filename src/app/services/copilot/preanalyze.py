"""입찰 중인 대상 업종 공고의 독소조항 사전 분석.

대상은 일일 판정 고리와 같은 모집단 가운데 입찰 마감(KST)이 남은 공고이며,
마감이 가까운 순서로 한 건씩 처리합니다. 수집·분석·잠금·실패 억제는 02 카드의
`collect_trigger` 와 작업 함수를 그대로 쓰고, 큐를 거치지 않고 순서대로 실행해
worker 슬롯과 외부 서버에 요청이 몰리지 않게 합니다.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, select
from sqlalchemy.orm import Session

from src.app.core.db import SessionLocal
from src.app.core.timeutil import utcnow
from src.app.models.bids import BidAnnouncement
from src.app.services.copilot import collect_trigger as trigger
from src.app.services.copilot.qualification import SEOUL_TZ
from src.app.services.copilot.risk_findings import (
    has_legacy_only_findings,
    has_stored_attachments,
    is_confirmed_empty_after_upgrade,
    load_findings,
)

logger = logging.getLogger(__name__)

# 입찰 중인 공고는 게시 후 몇 주 안에 마감하므로 이 창 밖의 공고는 보지 않습니다.
CANDIDATE_WINDOW_DAYS = 90
MIN_FREE_DISK_BYTES = 5 * 1024**3
# 정기 작업 타임아웃(3600초) 전에 새 공고 착수를 멈춥니다. 남은 것은 다음 실행이 잇습니다.
TIME_BUDGET_SECONDS = 3000.0

NoticeRunner = Callable[[dict[str, Any], str, str], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class PreanalyzeTarget:
    bid_ntce_no: str
    bid_ntce_ord: str
    deadline: datetime
    reanalyze: bool


def free_disk_bytes() -> int:
    from src.app.services.attachments.store import DEFAULT_STORAGE_ROOT

    path = Path(DEFAULT_STORAGE_ROOT).resolve()
    while not path.exists():
        path = path.parent
    return shutil.disk_usage(path).free


def _open_deadlines(session: Session, now: datetime) -> list[tuple[datetime, str, str]]:
    from scripts import reclass_batch as batch

    since = utcnow() - timedelta(days=CANDIDATE_WINDOW_DAYS)
    keys = {
        (target.bid_ntce_no, target.bid_ntce_ord)
        for target in batch.iter_core4_daily_candidates(session, since=since)
    }
    if not keys:
        return []
    local_now = now.astimezone(SEOUL_TZ).replace(tzinfo=None)
    rows = session.execute(
        select(
            BidAnnouncement.bid_ntce_no,
            BidAnnouncement.bid_ntce_ord,
            BidAnnouncement.bid_clse_dt,
        ).where(
            BidAnnouncement.category == "Servc",
            BidAnnouncement.bid_clse_dt > local_now,
        )
    ).all()
    return sorted({(row[2], row[0], row[1]) for row in rows if (row[0], row[1]) in keys})


def find_targets(
    session: Session, redis_client: Any, *, now: datetime | None = None
) -> list[PreanalyzeTarget]:
    """분석이 필요한 입찰 중 공고를 마감이 가까운 순서로 돌려줍니다.

    `redis_client` 가 None 이면 억제·잠금 표시를 확인하지 않습니다(드라이런 전용).
    """
    targets: list[PreanalyzeTarget] = []
    for deadline, notice_no, notice_ord in _open_deadlines(session, now or datetime.now(SEOUL_TZ)):
        stored = has_stored_attachments(session, notice_no, notice_ord)
        # 첨부가 있는데 현재 버전 결과가 없으면 내려받기 없이 다시 분석합니다.
        # 또 0건이면 작업 함수의 억제 표시가 반복을 막습니다.
        if stored and any(load_findings(session, [(notice_no, notice_ord)]).values()):
            continue
        if stored and is_confirmed_empty_after_upgrade(session, notice_no, notice_ord):
            continue
        reanalyze = stored
        if redis_client is not None and (
            redis_client.get(trigger.failed_key(notice_no, notice_ord))
            or redis_client.get(trigger.lock_key(notice_no, notice_ord))
        ):
            continue
        if not reanalyze and trigger._all_attempts_failed(session, notice_no, notice_ord):
            continue
        targets.append(PreanalyzeTarget(notice_no, notice_ord, deadline, reanalyze))
    return targets


async def run_preanalyze(
    ctx: dict[str, Any],
    *,
    limit: int,
    interval_seconds: float,
    collect: NoticeRunner,
    reanalyze: NoticeRunner,
    now: datetime | None = None,
    session_factory: Callable[[], Session] = SessionLocal,
    redis_client: Any = None,
    time_budget_seconds: float = TIME_BUDGET_SECONDS,
) -> dict[str, Any]:
    """대상 공고를 상한만큼 한 건씩 분석하고 결과 수를 돌려줍니다."""
    if free_disk_bytes() <= MIN_FREE_DISK_BYTES:
        return {"status": "skipped", "reason": "low_disk", "note": "디스크 여유 5GB 이하"}

    def _select() -> tuple[Any, list[PreanalyzeTarget]]:
        client = redis_client or trigger.get_collect_redis().client()
        if client is None:
            return None, []
        client.ping()
        session = session_factory()
        try:
            return client, find_targets(session, client, now=now)
        finally:
            session.close()

    try:
        client, targets = await asyncio.to_thread(_select)
    except Exception as exc:
        logger.exception("독소조항 사전 분석 대상 선정 실패")
        return {"status": "failed", "reason": f"select_failed: {type(exc).__name__}"}
    if client is None:
        return {"status": "failed", "reason": "redis_unavailable"}

    counts = {"analyzed": 0, "no_attachment": 0, "failed": 0}
    attempted = 0
    started = time.monotonic()
    for target in targets:
        if attempted >= limit or time.monotonic() - started >= time_budget_seconds:
            break
        notice_no, notice_ord = target.bid_ntce_no, target.bid_ntce_ord
        lock = trigger.lock_key(notice_no, notice_ord)
        try:
            if attempted:
                await asyncio.sleep(interval_seconds)
            if not client.set(lock, "1", ex=trigger.COLLECT_LOCK_TTL_SECONDS, nx=True):
                continue
            attempted += 1
            runner = reanalyze if target.reanalyze else collect
            result = await runner(ctx, notice_no, notice_ord)
            if result.get("status") != "success":
                counts["failed"] += 1
            elif trigger.should_suppress_retry(result):
                counts["no_attachment"] += 1
            else:
                counts["analyzed"] += 1
        except Exception:
            logger.exception("독소조항 사전 분석 실패 (%s/%s)", notice_no, notice_ord)
            counts["failed"] += 1
            try:
                client.delete(lock)
            except Exception:
                logger.warning("사전 분석 잠금 해제 실패 (무시됨)", exc_info=True)

    remaining = len(targets) - attempted
    all_failed = attempted > 0 and counts["failed"] == attempted
    return {
        "status": "failed" if all_failed else "success",
        "targets": len(targets),
        **counts,
        "remaining": remaining,
        "note": (
            f"대상 {len(targets)}, 분석 {counts['analyzed']}, "
            f"첨부 없음 {counts['no_attachment']}, 실패 {counts['failed']}, 남음 {remaining}"
        ),
    }


def _request_reanalysis(bid_ntce_no: str, bid_ntce_ord: str) -> str:
    """결과 행이 하나도 없는 저장 첨부 공고의 재분석을 큐에 넣습니다.

    `request_collection` 은 이 상태를 `stored` 로 두는 계약이라 여기서 같은 잠금·실패
    억제 키와 재분석 작업 등록 함수를 씁니다. 다시 0건이면 작업 함수의 24시간 억제
    표시가 열람마다 반복 예약되는 것을 막습니다.
    """
    redis = trigger.get_collect_redis()
    client = trigger._redis_client(redis)
    if client is None or client.get(trigger.failed_key(bid_ntce_no, bid_ntce_ord)):
        return trigger.RESULT_FAILED_RECENT
    lock = trigger.lock_key(bid_ntce_no, bid_ntce_ord)
    if not client.set(lock, "1", ex=trigger.COLLECT_LOCK_TTL_SECONDS, nx=True):
        return trigger.RESULT_IN_PROGRESS
    try:
        queued = trigger._enqueue_reanalyze_job(bid_ntce_no, bid_ntce_ord)
    except Exception:
        client.delete(lock)
        raise
    if not queued:
        client.delete(lock)
        return trigger.RESULT_FAILED_RECENT
    return trigger.RESULT_QUEUED


def _request_for_notice(session: Session, bid_ntce_no: str, bid_ntce_ord: str) -> str | None:
    if any(load_findings(session, [(bid_ntce_no, bid_ntce_ord)]).values()):
        return None
    stored = has_stored_attachments(session, bid_ntce_no, bid_ntce_ord)
    if stored and is_confirmed_empty_after_upgrade(session, bid_ntce_no, bid_ntce_ord):
        return None
    if stored and not has_legacy_only_findings(session, bid_ntce_no, bid_ntce_ord):
        return _request_reanalysis(bid_ntce_no, bid_ntce_ord)
    return trigger.request_collection(
        session,
        trigger.get_collect_redis(),
        bid_ntce_no=bid_ntce_no,
        bid_ntce_ord=bid_ntce_ord,
    )


def request_on_report_view(
    bind: Engine | Connection, bid_ntce_no: str, bid_ntce_ord: str
) -> str | None:
    """보고서를 연 미분석 공고의 분석을 예약합니다. 실패는 보고서에 영향을 주지 않습니다.

    보고서 요청의 세션에는 이용 기록이 걸려 있어 건드리지 않고, 같은 DB 에 별도 세션을
    열어 조회합니다. `open_thread_session` 은 get_db 재정의에서 요청 세션을 닫을 수 있어
    쓰지 않습니다.
    """
    try:
        with SessionLocal(bind=bind) as session:
            return _request_for_notice(session, bid_ntce_no, bid_ntce_ord)
    except Exception:
        logger.warning("보고서 열람 분석 예약 실패 (%s)", bid_ntce_no, exc_info=True)
        return None
