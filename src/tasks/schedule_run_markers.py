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
import math
import threading
import time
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
# Mac 잠자기, 이벤트 루프를 오래 막는 작업, Redis 재시작 뒤에도 살아 있는
# worker 의 생존 표식이 잠깐 사라질 수 있어 최소 600초를 둔다.
WORKER_LIVENESS_MIN_TTL_SECONDS = 600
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


def _heartbeat_interval_seconds() -> float:
    raw = getattr(settings, "WORKER_HEARTBEAT_INTERVAL_SECONDS", None)
    try:
        interval = float(raw) if raw is not None else 0.0
    except (TypeError, ValueError):
        interval = 0.0
    if interval <= 0:
        interval = float(DEFAULT_HEARTBEAT_INTERVAL_SECONDS)
    return interval


def worker_liveness_ttl_seconds() -> int:
    interval = _heartbeat_interval_seconds()
    return max(
        WORKER_LIVENESS_MIN_TTL_SECONDS,
        math.ceil(interval * WORKER_LIVENESS_TTL_MULTIPLIER),
    )


def missing_liveness_min_gap_seconds() -> float:
    """연속 두 번 생존 표식이 없다고 판정하기 위한 최소 탐지 간격입니다."""
    return _heartbeat_interval_seconds()


def _monotonic() -> float:
    return time.monotonic()


class MissingLivenessTracker:
    """표식별로 생존 표식을 처음 보지 못한 단조 시각을 프로세스 메모리에 기억합니다."""

    def __init__(self) -> None:
        self._first_missing_at: dict[str, float] = {}
        self._lock = threading.Lock()

    def observe(self, marker_key: str, *, alive: bool) -> bool:
        """관측이 "하트비트 간격 이상 떨어진 연속 두 번 부재"면 True 입니다."""
        now = _monotonic()
        with self._lock:
            if alive:
                self._first_missing_at.pop(marker_key, None)
                return False
            first_missing_at = self._first_missing_at.get(marker_key)
            if first_missing_at is None:
                self._first_missing_at[marker_key] = now
                return False
            return now - first_missing_at >= missing_liveness_min_gap_seconds()

    def forget(self, marker_key: str) -> None:
        with self._lock:
            self._first_missing_at.pop(marker_key, None)

    def retain(self, marker_keys: set[str]) -> None:
        with self._lock:
            stale = [key for key in self._first_missing_at if key not in marker_keys]
            for key in stale:
                self._first_missing_at.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._first_missing_at.clear()


_missing_liveness_tracker = MissingLivenessTracker()


def reset_missing_liveness_state() -> None:
    """프로세스 메모리의 부재 관측 상태를 비웁니다(시험 및 초기화용)."""
    _missing_liveness_tracker.clear()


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


def find_and_claim_killed_runs(
    client: Any,
    *,
    exclude_worker_id: str | None = None,
    tracker: MissingLivenessTracker | None = None,
) -> list[ScheduleRunMarker]:
    """주인 worker 생존 표식이 사라진 실행 표식을 원자적으로 선점합니다.

    자기 worker 의 실행은 생존 표식이 없어도 절대 선점하지 않습니다. 다른
    worker 의 실행은 생존 표식이 처음 보이지 않은 시각을 프로세스 메모리에
    기억해 두고, 하트비트 간격 이상 떨어진 뒤에도 보이지 않을 때만 선점합니다.
    중간에 생존 표식이 확인되면 기억을 지웁니다.

    표식 삭제(DEL)가 1을 돌려준 호출자만 그 실행을 가져갑니다. 두 탐지기가
    동시에 같은 표식을 봐도 기록과 알림은 한 번만 일어납니다.

    스캔 자체가 실패하면 아무것도 선점하지 않고 예외를 올립니다. 개별 표식
    확인이 실패하면 그 표식은 건드리지 않고 넘어가며, 이미 선점한 표식은
    그대로 돌려줍니다.
    """
    active_tracker = tracker if tracker is not None else _missing_liveness_tracker
    keys = list(client.scan_iter(match=f"{SCHEDULE_RUN_MARKER_PREFIX}*", count=SCAN_COUNT))
    scanned_keys: set[str] = set()
    claimed: list[ScheduleRunMarker] = []
    for raw_key in keys:
        key = _decode_text(raw_key)
        if key is None:
            continue
        scanned_keys.add(key)
        try:
            raw_value = client.get(key)
            if raw_value is None:
                active_tracker.forget(key)
                continue
            marker = _parse_marker(key, raw_value)
            if marker is None:
                active_tracker.forget(key)
                logger.warning("스케줄 실행 표식 해석 실패 (건너뜀): %s", key)
                continue
            if marker.worker_id == exclude_worker_id:
                active_tracker.forget(key)
                continue
            alive = client.get(worker_liveness_key(marker.worker_id)) is not None
            if not active_tracker.observe(key, alive=alive):
                continue
            if int(client.delete(key) or 0) != 1:
                active_tracker.forget(key)
                continue
        except Exception:
            logger.warning("스케줄 실행 표식 확인 실패 (건너뜀): %s", key, exc_info=True)
            continue
        active_tracker.forget(key)
        claimed.append(marker)
    active_tracker.retain(scanned_keys)
    return claimed
