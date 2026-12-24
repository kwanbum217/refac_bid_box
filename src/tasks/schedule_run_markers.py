"""worker 강제 종료로 남은 스케줄 실행 표식을 찾아냅니다.

실행 시작 시 Redis 에 실행별 표식(스케줄 이름, 시작 시각, worker 식별자, 실행별
고유 id)을 TTL 과 함께 남기고 정상 종료 시 지웁니다. worker 는 하트비트마다
자신의 생존 표식을 짧은 TTL 로 갱신합니다. 탐지기는 실행 표식의 주인 worker
생존 표식이 사라진 경우에만 강제 종료로 판정합니다.

Redis 를 쓸 수 없으면 호출부가 아무것도 실패로 처리하지 않도록, 이 모듈은
CacheLayer 의 메모리 대체값을 사용하지 않고 원시 Redis 클라이언트만 씁니다.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from src.app.core.config import settings

logger = logging.getLogger(__name__)

SCHEDULE_RUN_MARKER_PREFIX = "bidbox:schedule:run:"
WORKER_LIVENESS_KEY_PREFIX = "bidbox:worker:alive:"

# 가장 긴 스케줄 작업 타임아웃은 3시간이다. 실행 표식이 작업 도중 만료되면
# 살아 있는 실행을 죽은 것으로 오판하므로 그보다 충분히 길게 둔다.
SCHEDULE_RUN_MARKER_TTL_SECONDS = 24 * 60 * 60
# 하트비트 간격의 네 배를 최소로 둔다. 하트비트가 한 번 늦어도 살아 있는
# worker 의 실행을 실패로 처리하지 않는다.
WORKER_LIVENESS_MIN_TTL_SECONDS = 120
WORKER_LIVENESS_TTL_MULTIPLIER = 4
DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 30
SCAN_COUNT = 500


@dataclass(frozen=True)
class ScheduleRunMarker:
    """강제 종료로 판정한 스케줄 실행 표식."""

    schedule_name: str
    started_at: datetime
    worker_id: str
    run_id: str
    marker_key: str


def marker_key(schedule_name: str, run_id: str) -> str:
    return f"{SCHEDULE_RUN_MARKER_PREFIX}{schedule_name}:{run_id}"


def worker_liveness_key(worker_id: str) -> str:
    return f"{WORKER_LIVENESS_KEY_PREFIX}{worker_id}"


def worker_liveness_ttl_seconds() -> int:
    interval = getattr(settings, "WORKER_HEARTBEAT_INTERVAL_SECONDS", None)
    try:
        interval_value = int(interval)
    except (TypeError, ValueError):
        interval_value = DEFAULT_HEARTBEAT_INTERVAL_SECONDS
    interval_value = max(1, interval_value)
    return max(
        WORKER_LIVENESS_MIN_TTL_SECONDS,
        interval_value * WORKER_LIVENESS_TTL_MULTIPLIER,
    )


def refresh_worker_liveness(client: Any, worker_id: str) -> None:
    """현재 worker 프로세스의 생존 표식을 갱신합니다."""
    client.setex(worker_liveness_key(worker_id), worker_liveness_ttl_seconds(), "1")


def register_schedule_run(
    client: Any,
    *,
    schedule_name: str,
    started_at: datetime,
    worker_id: str,
    run_id: str,
) -> str:
    """스케줄 실행 시작 표식을 남기고 표식 키를 돌려줍니다."""
    key = marker_key(schedule_name, run_id)
    normalized_started_at = started_at
    if normalized_started_at.tzinfo is not None:
        normalized_started_at = normalized_started_at.astimezone(UTC).replace(tzinfo=None)
    payload = json.dumps(
        {
            "schedule_name": schedule_name,
            "started_at": normalized_started_at.isoformat(),
            "worker_id": worker_id,
            "run_id": run_id,
        },
        ensure_ascii=False,
    )
    client.setex(key, SCHEDULE_RUN_MARKER_TTL_SECONDS, payload)
    return key


def clear_schedule_run(client: Any, marker_key_value: str) -> None:
    """정상 종료한 실행의 표식을 지웁니다."""
    client.delete(marker_key_value)


def _decode_text(value: Any) -> str | None:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        return value
    return None


def _parse_marker(key: str, raw_value: Any) -> ScheduleRunMarker | None:
    text = _decode_text(raw_value)
    if text is None:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    schedule_name = data.get("schedule_name")
    worker_id = data.get("worker_id")
    started_raw = data.get("started_at")
    run_id = data.get("run_id")
    if (
        not isinstance(schedule_name, str)
        or not isinstance(worker_id, str)
        or not isinstance(started_raw, str)
    ):
        return None
    try:
        started_at = datetime.fromisoformat(started_raw)
    except ValueError:
        return None
    if started_at.tzinfo is not None:
        started_at = started_at.astimezone(UTC).replace(tzinfo=None)
    return ScheduleRunMarker(
        schedule_name=schedule_name,
        started_at=started_at,
        worker_id=worker_id,
        run_id=run_id if isinstance(run_id, str) else "",
        marker_key=key,
    )


def find_and_claim_killed_runs(client: Any) -> list[ScheduleRunMarker]:
    """주인 worker 생존 표식이 사라진 실행 표식을 원자적으로 선점합니다.

    표식 삭제(DEL)가 1을 돌려준 호출자만 그 실행을 가져갑니다. 두 탐지기가
    동시에 같은 표식을 봐도 기록과 알림은 한 번만 일어납니다.

    스캔 자체가 실패하면 아무것도 선점하지 않고 예외를 올립니다. 개별 표식
    확인이 실패하면 그 표식은 건드리지 않고 넘어가며, 이미 선점한 표식은
    그대로 돌려줍니다.
    """
    keys = list(client.scan_iter(match=f"{SCHEDULE_RUN_MARKER_PREFIX}*", count=SCAN_COUNT))
    claimed: list[ScheduleRunMarker] = []
    for raw_key in keys:
        key = _decode_text(raw_key)
        if key is None:
            continue
        try:
            raw_value = client.get(key)
            if raw_value is None:
                continue
            marker = _parse_marker(key, raw_value)
            if marker is None:
                logger.warning("스케줄 실행 표식 해석 실패 (건너뜀): %s", key)
                continue
            if client.get(worker_liveness_key(marker.worker_id)) is not None:
                continue
            if int(client.delete(key) or 0) != 1:
                continue
        except Exception:
            logger.warning("스케줄 실행 표식 확인 실패 (건너뜀): %s", key, exc_info=True)
            continue
        claimed.append(marker)
    return claimed
