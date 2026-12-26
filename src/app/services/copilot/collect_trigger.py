"""AI 입찰 코파일럿 3단계 첨부 수집 요청.

설계 정본: `docs/design/ai_bid_copilot_stages_design_20261130.md` 7.1,
결정 D3-2(요청 시점 수집).

| 결과 | 의미 |
| --- | --- |
| `stored` | 저장된 첨부가 이미 있어 큐에 넣지 않음 |
| `queued` | 이번 요청이 수집 작업(또는 옛 규칙 버전만 남은 공고의 재분석 작업)을 큐에 넣음 |
| `in_progress` | 다른 요청이 이미 수집·재분석 중 |
| `failed_recent` | 최근 시도가 실패했거나 Redis·큐 장애로 조용히 건너뜀 |

저장된 첨부가 있는 공고라도 리스크 결과가 옛 규칙 버전 행뿐이면(현재 버전 행
0건, 옛 버전 행 1건 이상) 내려받기 없이 저장된 첨부 텍스트만으로 재분석하는
작업을 큐에 넣습니다. 규칙 버전을 올린 뒤에도 옛 값이 화면에 남지 않게 하려는
것이며, 결과가 하나도 없던 공고는 지금처럼 `stored` 입니다.

중복 수집은 Redis `SET NX EX 900` 잠금으로 막습니다. 02 카드를 여러 번 열어도
작업이 한 번만 들어가고, 같은 공고의 첨부가 모두 `failed` 이면서 억제 표시가
남아 있으면 다시 넣지 않습니다. 작업이 예외로 끝난 경우에도
`mark_collect_failed` 가 남기는 실패 표시를 먼저 확인하므로 빠르게 실패하는
공고를 카드 요청마다 다시 큐에 넣지 않습니다. 저장된 첨부가 0건인 채로 끝난
작업도(첨부 링크가 없어 전부 `skipped` 인 경우 포함) 표시를 남겨, 카드를 열
때마다 수집 작업이 다시 등록되어 카드가 영원히 `collecting` 에 머무는 일을
막습니다. 다만 억제 기간은 첫 실패 사유로 나눕니다. 내려받기·추출 실패가 있는
경우와 `success` 가 아닌 그 밖의 결과는 1시간만 쉬고 곧 다시 시도하는 반면,
첨부가 정말 없거나 전부 건너뛴 경우는 24시간 쉽니다. MySQL 일시
오류(교착·잠금 대기 초과)로 짧은 재시도까지 실패한 경우는 그보다 더 짧은
15분입니다. Redis 를 쓸 수 없을 때는 큐에 넣지 않고 `failed_recent` 로 넘겨
카드 응답 자체는 깨뜨리지 않습니다.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.app.core.cache import RedisConnection
from src.app.models.attachments import ATTACHMENT_STATUS_FAILED, BidAttachmentFile
from src.app.services.copilot.qualification import SEOUL_TZ
from src.app.services.copilot.risk_findings import (
    has_legacy_only_findings,
    has_stored_attachments,
)

logger = logging.getLogger(__name__)

COLLECT_TASK_NAME = "collect_and_analyze_notice"
ANALYZE_TASK_NAME = "analyze_stored_notice"
COLLECT_KEY_PREFIX = "copilot:collect:"
COLLECT_FAILED_SUFFIX = ":failed"

# 수집 작업 1회의 상한입니다. 작업이 이보다 오래 걸리면 중복 잠금이 풀려 다음
# 요청이 다시 큐에 넣을 수 있지만, 카드 재조회 주기(2분)보다 충분히 깁니다.
COLLECT_LOCK_TTL_SECONDS = 900

# 실패 표시 보존 시간입니다. 첨부가 정말 없거나 전부 건너뛴 경우처럼 곧 다시
# 시도해도 결과가 같을 가능성이 큰 경우에는 하루 동안 자동 재시도를 쉬게 합니다.
COLLECT_FAILED_TTL_SECONDS = 24 * 60 * 60

# 내려받기·추출이 일시적으로 실패했거나 success 가 아닌 그 밖의 결과로 끝났을
# 때는 24시간 대신 1시간만 쉬게 합니다. 잠깐의 장애 때문에 첨부가 있는 공고가
# 하루 종일 수집 불가로 보이지 않도록, 다음 카드 요청이 곧 다시 시도합니다.
COLLECT_SHORT_FAILED_TTL_SECONDS = 60 * 60

# MySQL 일시 오류(교착 1213, 잠금 대기 초과 1205)로 짧은 재시도까지 모두
# 실패했을 때는 24시간 대신 짧게만 쉬게 합니다. 잠깐의 경합 때문에 첨부가 있는
# 공고가 하루 종일 수집 불가로 보이지 않도록, 다음 카드 요청이 곧 다시 시도합니다.
COLLECT_TRANSIENT_FAILED_TTL_SECONDS = 15 * 60

RESULT_STORED = "stored"
RESULT_QUEUED = "queued"
RESULT_IN_PROGRESS = "in_progress"
RESULT_FAILED_RECENT = "failed_recent"

_collect_conn = RedisConnection(label="copilot_collect_trigger")


def suppress_ttl_seconds(result: dict[str, Any]) -> int | None:
    """수집 작업 결과에 맞는 재시도 억제 TTL(초)을 돌려줍니다.

    None 이면 억제하지 않습니다. 첫 실패 사유로 기간을 나눕니다.

    | 결과 | TTL |
    | --- | --- |
    | `status` 가 `not_found` | 24시간 |
    | 첨부 링크가 0개라 `stored=failed=skipped=0` | 24시간 |
    | `stored=0`, `failed>0`(내려받기·추출 실패) | 1시간 |
    | `stored=0`, `failed=0`, `skipped>0`(전부 건너뜀) | 24시간 |
    | 그 밖에 `status` 가 `success` 가 아닌 값 | 1시간 |

    `stored` 가 1건이라도 있으면 억제하지 않습니다. 저장 0건인 결과는 모두
    억제 대상이므로, 카드 요청마다 다시 큐에 들어가는 재등록 순환은 생기지
    않습니다.
    """
    status = result.get("status")
    try:
        stored = int(result.get("stored") or 0)
        failed = int(result.get("failed") or 0)
        skipped = int(result.get("skipped") or 0)
    except (TypeError, ValueError):
        return COLLECT_SHORT_FAILED_TTL_SECONDS
    if status == "not_found":
        return COLLECT_FAILED_TTL_SECONDS
    if stored > 0:
        return None
    if stored == 0 and failed == 0 and skipped == 0:
        return COLLECT_FAILED_TTL_SECONDS
    if status != "success":
        return COLLECT_SHORT_FAILED_TTL_SECONDS
    if failed > 0:
        return COLLECT_SHORT_FAILED_TTL_SECONDS
    return COLLECT_FAILED_TTL_SECONDS


def should_suppress_retry(result: dict[str, Any]) -> bool:
    """수집 작업 결과가 재시도 억제 대상인지 판단합니다.

    저장된 첨부가 0건이면 실패·건너뜀 수와 무관하게 억제합니다. 첨부 링크가
    없어 아무것도 저장하지 못한 공고도 카드 요청마다 다시 큐에 들어가 카드가
    영원히 `collecting` 에 머무는 일을 막습니다. 억제 기간은
    `suppress_ttl_seconds` 가 첫 실패 사유로 정합니다.
    """
    return suppress_ttl_seconds(result) is not None


def get_collect_redis() -> RedisConnection:
    """카드 API 가 수집 요청에 쓰는 Redis 연결을 주입합니다."""
    return _collect_conn


def lock_key(bid_ntce_no: str, bid_ntce_ord: str) -> str:
    return f"{COLLECT_KEY_PREFIX}{bid_ntce_no}:{bid_ntce_ord}"


def failed_key(bid_ntce_no: str, bid_ntce_ord: str) -> str:
    return f"{lock_key(bid_ntce_no, bid_ntce_ord)}{COLLECT_FAILED_SUFFIX}"


def _normalize(bid_ntce_no: str, bid_ntce_ord: str) -> tuple[str, str] | None:
    notice_no = str(bid_ntce_no or "").strip()
    if not notice_no:
        return None
    notice_ord = str(bid_ntce_ord or "000").strip() or "000"
    return notice_no, notice_ord


def _redis_client(redis: Any) -> Any:
    """RedisConnection 또는 Redis 클라이언트에서 클라이언트를 꺼냅니다."""
    if redis is None:
        return _collect_conn.client()
    getter = getattr(redis, "client", None)
    if callable(getter):
        return getter()
    return redis


def suppression_retry_after(
    bid_ntce_no: str,
    bid_ntce_ord: str = "000",
    *,
    now: datetime | None = None,
    redis: Any = None,
) -> datetime | None:
    """24시간 재시도 억제 표시가 남은 공고의 재시도 예정 시각입니다.

    실패 표시의 남은 TTL 을 지금 시각에 더해 돌려줍니다. 표시가 없거나 TTL 을
    읽을 수 없으면(값이 없음·만료 없음 포함) None 입니다. Redis·큐 일시 장애로
    카드 응답 자체를 막지 않도록 오류는 모두 삼킵니다(fail-open).
    """
    normalized = _normalize(bid_ntce_no, bid_ntce_ord)
    if normalized is None:
        return None
    notice_no, notice_ord = normalized
    try:
        client = _redis_client(redis)
        if client is None:
            return None
        ttl = client.ttl(failed_key(notice_no, notice_ord))
    except Exception as exc:
        logger.warning("코파일럿 재시도 억제 TTL 조회 실패 (무시됨): %s", exc)
        return None
    try:
        seconds = int(ttl)
    except (TypeError, ValueError):
        return None
    if seconds <= 0:
        return None
    current = now or datetime.now(SEOUL_TZ)
    current = (
        current.replace(tzinfo=SEOUL_TZ) if current.tzinfo is None else current.astimezone(SEOUL_TZ)
    )
    return current + timedelta(seconds=seconds)


def _safe_delete(client: Any, key: str) -> None:
    try:
        client.delete(key)
    except Exception as exc:
        logger.warning("코파일럿 첨부 수집 잠금 해제 실패 (무시됨): %s", exc)


def _all_attempts_failed(session: Session, bid_ntce_no: str, bid_ntce_ord: str) -> bool:
    statuses = list(
        session.scalars(
            select(BidAttachmentFile.status).where(
                BidAttachmentFile.bid_ntce_no == bid_ntce_no,
                BidAttachmentFile.bid_ntce_ord == bid_ntce_ord,
            )
        )
    )
    return bool(statuses) and all(status == ATTACHMENT_STATUS_FAILED for status in statuses)


def _enqueue_collect_job(bid_ntce_no: str, bid_ntce_ord: str) -> bool:
    """Arq 큐에 수집·분석 작업을 넣습니다. 시험은 이 함수를 대체합니다."""
    from src.app.services.automation_jobs import enqueue_arq_job_reporting_dedupe

    created = enqueue_arq_job_reporting_dedupe(
        COLLECT_TASK_NAME,
        bid_ntce_no=bid_ntce_no,
        bid_ntce_ord=bid_ntce_ord,
    )
    return created is True


def _enqueue_reanalyze_job(bid_ntce_no: str, bid_ntce_ord: str) -> bool:
    """Arq 큐에 저장된 첨부 재분석 작업을 넣습니다. 시험은 이 함수를 대체합니다."""
    from src.app.services.automation_jobs import enqueue_arq_job_reporting_dedupe

    created = enqueue_arq_job_reporting_dedupe(
        ANALYZE_TASK_NAME,
        bid_ntce_no=bid_ntce_no,
        bid_ntce_ord=bid_ntce_ord,
    )
    return created is True


def request_collection(
    session: Session,
    redis: Any,
    *,
    bid_ntce_no: str,
    bid_ntce_ord: str = "000",
    now: datetime | None = None,
) -> str:
    """02 카드 첫 요청 시점에 첨부 수집 작업을 한 번만 큐에 넣습니다.

    반환값은 `stored`/`queued`/`in_progress`/`failed_recent` 중 하나입니다.
    `now` 는 호출 시각을 맞추기 위한 인자이며 잠금 TTL 은 Redis 가 셉니다.
    저장된 첨부가 있고 결과가 옛 규칙 버전 행뿐이면 수집 대신 재분석 작업을
    넣습니다. 잠금·실패 억제 표시는 수집 작업과 같은 키와 TTL 을 씁니다.
    옛 버전 행뿐이라도 현재 규칙으로 0건이 확인되면 분석이 끝난 것이므로
    `stored` 를 돌려줍니다.
    """
    del now  # 시각은 Redis TTL 과 작업 쪽 기록이 담당합니다.
    normalized = _normalize(bid_ntce_no, bid_ntce_ord)
    if normalized is None:
        return RESULT_FAILED_RECENT
    notice_no, notice_ord = normalized

    stored = has_stored_attachments(session, notice_no, notice_ord)
    reanalyze = stored and has_legacy_only_findings(session, notice_no, notice_ord)
    if stored and not reanalyze:
        return RESULT_STORED

    client: Any = None
    try:
        client = _redis_client(redis)
        if client is None:
            logger.warning("코파일럿 첨부 수집: Redis 연결이 없어 큐에 넣지 않습니다.")
            return RESULT_FAILED_RECENT
        if client.get(failed_key(notice_no, notice_ord)):
            # 작업이 예외(내려받기·추출·DB 오류)로 끝나도 남는 24시간 억제 표시입니다.
            return RESULT_FAILED_RECENT
        if _all_attempts_failed(session, notice_no, notice_ord):
            # 표시가 만료된 뒤에도 첨부가 모두 실패로 남아 있으면 다시 넣지 않습니다.
            return RESULT_FAILED_RECENT
        if not client.set(
            lock_key(notice_no, notice_ord),
            "1",
            ex=COLLECT_LOCK_TTL_SECONDS,
            nx=True,
        ):
            return RESULT_IN_PROGRESS
    except Exception as exc:
        if isinstance(redis, RedisConnection) or redis is None:
            _collect_conn.invalidate(exc)
        logger.warning("코파일럿 첨부 수집 요청 중 Redis 오류, 큐에 넣지 않습니다: %s", exc)
        return RESULT_FAILED_RECENT

    try:
        enqueue = _enqueue_reanalyze_job if reanalyze else _enqueue_collect_job
        if not enqueue(notice_no, notice_ord):
            _safe_delete(client, lock_key(notice_no, notice_ord))
            return RESULT_FAILED_RECENT
    except Exception as exc:
        logger.warning("코파일럿 첨부 수집 작업 등록 실패, 큐에 넣지 않습니다: %s", exc)
        _safe_delete(client, lock_key(notice_no, notice_ord))
        return RESULT_FAILED_RECENT
    return RESULT_QUEUED


async def release_collect_lock(redis: Any, bid_ntce_no: str, bid_ntce_ord: str = "000") -> None:
    """작업이 끝난 뒤 중복 방지 잠금을 지웁니다. 실패는 무시합니다."""
    normalized = _normalize(bid_ntce_no, bid_ntce_ord)
    if redis is None or normalized is None:
        return
    notice_no, notice_ord = normalized
    try:
        await redis.delete(lock_key(notice_no, notice_ord))
    except Exception as exc:
        logger.warning("코파일럿 첨부 수집 잠금 해제 실패 (무시됨): %s", exc)


async def clear_collect_failed(redis: Any, bid_ntce_no: str, bid_ntce_ord: str = "000") -> None:
    """수집이 성공하면 24시간 재시도 억제 표시를 지웁니다. 실패는 무시합니다."""
    normalized = _normalize(bid_ntce_no, bid_ntce_ord)
    if redis is None or normalized is None:
        return
    notice_no, notice_ord = normalized
    try:
        await redis.delete(failed_key(notice_no, notice_ord))
    except Exception as exc:
        logger.warning("코파일럿 첨부 수집 실패 표시 삭제 실패 (무시됨): %s", exc)


async def mark_collect_failed(
    redis: Any,
    bid_ntce_no: str,
    bid_ntce_ord: str = "000",
    *,
    ttl_seconds: int | None = None,
) -> None:
    """저장된 첨부 없이 실패만 남았을 때 재시도 억제 표시를 둡니다.

    `ttl_seconds` 를 주지 않으면 24시간입니다. 짧은 재시도까지 실패한 일시 DB
    오류처럼 곧 다시 시도해도 되는 경우에만 짧은 TTL 을 넘깁니다.
    """
    normalized = _normalize(bid_ntce_no, bid_ntce_ord)
    if redis is None or normalized is None:
        return
    notice_no, notice_ord = normalized
    ttl = COLLECT_FAILED_TTL_SECONDS if ttl_seconds is None else int(ttl_seconds)
    try:
        await redis.set(
            failed_key(notice_no, notice_ord),
            "1",
            ex=ttl,
        )
    except Exception as exc:
        logger.warning("코파일럿 첨부 수집 실패 표시 기록 실패 (무시됨): %s", exc)
