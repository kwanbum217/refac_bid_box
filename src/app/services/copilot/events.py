"""코파일럿 이용 이벤트 기록과 보존 삭제.

설계 정본: `docs/design/ai_bid_copilot_stages_design_20261130.md` 6.1,
결정 D2-1(보존 13개월).

| 항목 | 규칙 |
| --- | --- |
| 수집 | 화면 동작 5종(`chip_open`, `card_view`, `tab_open`, `question_click`, `report_print`) |
| 한도 | 사용자당 분당 120건, 초과분은 기록하지 않고 버림 |
| 보존 | 13개월 지난 행을 월 1회 배치로 삭제 |

한도는 기존 Redis 요청 제한기와 같은 `RedisConnection` 위에서 고정 윈도우
카운터(`INCR` + `EXPIRE`)로 셉니다. 기존 제한기들은 초과 시 429 를 던지거나
Redis 장애 시 fail-closed 로 막는데, 이용 이벤트는 화면 동작이라 429 로
사용자 화면을 깨뜨리면 안 되고 초과분만 조용히 버려야 합니다. 그래서 클래스는
재사용하지 않고 같은 연결 부품만 씁니다.

Redis 오류 시에는 한도를 판정할 수 없으므로 기록을 계속합니다. 관측 데이터가
서비스 장애를 만들지 않게 하는 쪽이 이용 기록 누락보다 우선입니다.
"""

from __future__ import annotations

import calendar
import logging
from datetime import datetime
from typing import Any, cast

from sqlalchemy import CursorResult, delete, select
from sqlalchemy.orm import Session

from src.app.core.cache import RedisConnection
from src.app.core.timeutil import utcnow
from src.app.models.copilot import CopilotUsageEvent

logger = logging.getLogger(__name__)

EVENT_KINDS: tuple[str, ...] = (
    "chip_open",
    "card_view",
    "tab_open",
    "question_click",
    "report_print",
)

EVENTS_PER_MINUTE_LIMIT = 120
EVENT_RATE_LIMIT_TTL_SECONDS = 120
EVENT_RATE_LIMIT_KEY_PREFIX = "copilot:events:"

EVENT_RETENTION_MONTHS = 13
EVENT_PURGE_BATCH_SIZE = 5000

# 모델 컬럼 길이와 같게 맞춥니다. 넘치는 값은 잘라서 저장하지 않고 그대로 두면
# MySQL 엄격 모드에서 INSERT 가 실패하므로 여기서 상한을 지킵니다.
_TEXT_LIMITS: dict[str, int] = {
    "bid_ntce_no": 40,
    "bid_ntce_ord": 10,
    "card": 20,
}

_event_rate_conn = RedisConnection(label="copilot_events_rate_limit")


def minute_bucket(now: datetime) -> int:
    """분 단위 고정 윈도우 식별자(epoch 분)."""
    return int(now.timestamp() // 60)


def rate_limit_key(user_id: int, now: datetime) -> str:
    """사용자·분 단위 카운터 키."""
    return f"{EVENT_RATE_LIMIT_KEY_PREFIX}{user_id}:{minute_bucket(now)}"


def allow_event(user_id: int, now: datetime) -> bool:
    """이번 분에 남은 한도가 있는지 확인하고 카운터를 하나 올립니다.

    Redis 를 쓸 수 없으면 한도를 판정하지 못하므로 기록을 허용합니다.
    """
    try:
        client = _event_rate_conn.client()
        if client is None:
            return True
        key = rate_limit_key(user_id, now)
        pipe = client.pipeline()
        pipe.incr(key)
        pipe.expire(key, EVENT_RATE_LIMIT_TTL_SECONDS)
        count = int(pipe.execute()[0])
        return count <= EVENTS_PER_MINUTE_LIMIT
    except Exception as exc:
        _event_rate_conn.invalidate(exc)
        logger.warning("코파일럿 이용 이벤트 한도 확인 중 Redis 오류, 기록을 계속합니다: %s", exc)
        return True


def _clean_text(payload: dict[str, Any], field: str, default: str = "") -> str:
    value = payload.get(field)
    if value is None:
        return default
    return str(value)[: _TEXT_LIMITS[field]]


def _clean_dwell_ms(payload: dict[str, Any]) -> int | None:
    value = payload.get("dwell_ms")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def record_event(
    session: Session,
    *,
    user_id: int,
    payload: dict[str, Any],
    now: datetime | None = None,
) -> CopilotUsageEvent | None:
    """이용 이벤트 1건을 기록합니다. 한도 초과면 기록하지 않고 None 을 돌려줍니다.

    한도 검사를 INSERT 앞에 두어 초과분이 저장되는 경로를 만들지 않습니다.
    """
    recorded_at = now or utcnow()
    event = payload.get("event")
    if event not in EVENT_KINDS:
        raise ValueError(f"등록되지 않은 이용 이벤트입니다: {event!r}")

    if not allow_event(user_id, recorded_at):
        logger.info("코파일럿 이용 이벤트 분당 한도 초과로 버립니다 (user_id=%s)", user_id)
        return None

    row = CopilotUsageEvent(
        user_id=user_id,
        event=str(event),
        bid_ntce_no=_clean_text(payload, "bid_ntce_no"),
        bid_ntce_ord=_clean_text(payload, "bid_ntce_ord") or "000",
        card=_clean_text(payload, "card") or None,
        dwell_ms=_clean_dwell_ms(payload),
        created_at=recorded_at,
    )
    session.add(row)
    session.commit()
    return row


def subtract_months(value: datetime, months: int) -> datetime:
    """달력 기준 months 개월 전 시각을 돌려줍니다.

    말일 보정은 대상 달의 마지막 날로 자릅니다(3월 31일 - 1개월 = 2월 28/29일).
    """
    year = value.year
    month = value.month - months
    while month <= 0:
        month += 12
        year -= 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)


def purge_old_events(
    session: Session,
    *,
    now: datetime | None = None,
    retention_months: int = EVENT_RETENTION_MONTHS,
    batch_size: int = EVENT_PURGE_BATCH_SIZE,
) -> int:
    """보존 기간을 넘긴 행을 id 순 배치로 삭제하고 삭제 건수를 돌려줍니다.

    한 번에 전 행을 지우면 긴 잠금이 걸리므로 batch_size 만큼 끊어 지우고
    배치마다 commit 합니다. 경계는 엄격한 미만(`created_at < 기준`)이라
    보존 기간 정각에 있는 행은 남깁니다.
    """
    if batch_size <= 0:
        raise ValueError("batch_size 는 1 이상이어야 합니다")
    cutoff = subtract_months(now or utcnow(), retention_months)

    total = 0
    while True:
        ids = list(
            session.execute(
                select(CopilotUsageEvent.id)
                .where(CopilotUsageEvent.created_at < cutoff)
                .order_by(CopilotUsageEvent.id)
                .limit(batch_size)
            )
            .scalars()
            .all()
        )
        if not ids:
            break
        result = cast(
            "CursorResult[Any]",
            session.execute(delete(CopilotUsageEvent).where(CopilotUsageEvent.id.in_(ids))),
        )
        session.commit()
        total += int(result.rowcount or 0)
        if len(ids) < batch_size:
            break
    return total
