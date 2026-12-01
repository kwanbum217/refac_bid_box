"""코파일럿 관측(설계서 9.4).

카드 API 지연·오류율과 01 카드 판정 분포를 일별로 모아 규칙 회귀를 감시합니다.
새 테이블 없이 기존 Redis 연결 위의 해시 카운터만 씁니다.

| 항목 | 키 | 값 |
| --- | --- | --- |
| 요청 지표 | `copilot:metrics:{YYYYMMDD KST}:{endpoint}` | 호출 수, 5xx 수, 지연 구간, 상태 코드 계열 |
| 판정 분포 | `copilot:verdicts:{YYYYMMDD KST}` | GO_SCOPE·CHECK·NO_GO 건수 |

보존은 35일입니다. 키에 사용자·공고를 넣지 않고 엔드포인트 이름만 넣어
키가 늘어나는 경로를 만들지 않습니다. 지연은 정확한 분위수 대신 구간 버킷으로
세고, 조회 결과에는 버킷으로 추정한 p95 구간을 함께 줍니다.

Redis 오류는 모두 삼킵니다. 관측이 코파일럿 API 응답을 깨뜨리거나 막아서는
안 되므로, 기록·조회 실패는 경고 로그만 남기고 빈 지표를 돌려줍니다.
"""

from __future__ import annotations

import logging
import math
from collections import Counter
from datetime import datetime, timedelta
from typing import Any

from src.app.core.cache import RedisConnection
from src.app.core.timeutil import kst_now, utcnow

logger = logging.getLogger(__name__)

METRICS_KEY_PREFIX = "copilot:metrics:"
VERDICT_KEY_PREFIX = "copilot:verdicts:"
METRICS_TTL_SECONDS = 35 * 24 * 60 * 60
MAX_DAYS = 35

ENDPOINTS: tuple[str, ...] = ("summary", "cards", "chips", "events")
VERDICT_CODES: tuple[str, ...] = ("GO_SCOPE", "CHECK", "NO_GO")
LATENCY_BUCKETS: tuple[str, ...] = ("lt_50", "lt_100", "lt_300", "lt_1000", "gte_1000")
STATUS_CLASSES: tuple[str, ...] = ("status_2xx", "status_3xx", "status_4xx", "status_5xx")

_metrics_conn = RedisConnection(label="copilot_metrics")


def get_metrics_redis() -> RedisConnection:
    """관측 카운터에 쓰는 Redis 연결을 돌려줍니다."""
    return _metrics_conn


def day_key(now: datetime | None = None) -> str:
    """KST 달력 기준 일 키(YYYYMMDD)."""
    return kst_now(now).strftime("%Y%m%d")


def metrics_key(day: str, endpoint: str) -> str:
    return f"{METRICS_KEY_PREFIX}{day}:{endpoint}"


def verdict_key(day: str) -> str:
    return f"{VERDICT_KEY_PREFIX}{day}"


def latency_bucket(elapsed_ms: float) -> str:
    """지연(ms)을 구간 이름으로 바꿉니다. 경계값은 상한 미만입니다."""
    value = max(float(elapsed_ms), 0.0)
    if value < 50:
        return "lt_50"
    if value < 100:
        return "lt_100"
    if value < 300:
        return "lt_300"
    if value < 1000:
        return "lt_1000"
    return "gte_1000"


def status_class(status_code: int) -> str:
    """상태 코드를 2xx~5xx 계열 이름으로 바꿉니다. 범위 밖은 5xx 로 봅니다."""
    group = status_code // 100
    if group in (2, 3, 4):
        return f"status_{group}xx"
    return "status_5xx"


def _client(redis: RedisConnection | None) -> Any:
    if redis is None:
        return None
    return redis.client()


def _note_failure(redis: RedisConnection | None, exc: Exception, what: str) -> None:
    logger.warning("코파일럿 %s 기록·조회 중 Redis 오류, 무시합니다: %s", what, exc)
    if isinstance(redis, RedisConnection):
        redis.invalidate(exc)


def record_request(
    redis: RedisConnection | None,
    *,
    endpoint: str,
    status_code: int,
    elapsed_ms: float,
    now: datetime | None = None,
) -> None:
    """요청 1건의 호출 수·지연 구간·상태 코드 계열을 셉니다."""
    try:
        client = _client(redis)
        if client is None:
            return
        key = metrics_key(day_key(now), endpoint)
        pipe = client.pipeline()
        pipe.hincrby(key, "count", 1)
        pipe.hincrby(key, latency_bucket(elapsed_ms), 1)
        pipe.hincrby(key, status_class(status_code), 1)
        if status_code >= 500:
            pipe.hincrby(key, "error_count", 1)
        pipe.expire(key, METRICS_TTL_SECONDS)
        pipe.execute()
    except Exception as exc:
        _note_failure(redis, exc, "요청 지표")


def record_verdicts(
    redis: RedisConnection | None,
    *,
    verdict_codes: list[str] | tuple[str, ...],
    now: datetime | None = None,
) -> None:
    """01 카드 판정 결과를 판정별로 셉니다. 등록된 3종 외 값은 버립니다."""
    counts = Counter(str(code) for code in verdict_codes if str(code) in VERDICT_CODES)
    if not counts:
        return
    try:
        client = _client(redis)
        if client is None:
            return
        key = verdict_key(day_key(now))
        pipe = client.pipeline()
        for code, count in counts.items():
            pipe.hincrby(key, code, count)
        pipe.expire(key, METRICS_TTL_SECONDS)
        pipe.execute()
    except Exception as exc:
        _note_failure(redis, exc, "판정 분포")


def _int_map(raw: Any) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    values: dict[str, int] = {}
    for field, value in raw.items():
        try:
            values[str(field)] = int(value)
        except (TypeError, ValueError):
            continue
    return values


def _p95_bucket(buckets: dict[str, int]) -> str | None:
    """버킷 누적 분포에서 95번째 백분위가 들어가는 구간을 고릅니다."""
    total = sum(buckets.values())
    if total <= 0:
        return None
    threshold = math.ceil(total * 0.95)
    accumulated = 0
    for name in LATENCY_BUCKETS:
        accumulated += buckets[name]
        if accumulated >= threshold:
            return name
    return LATENCY_BUCKETS[-1]


def _endpoint_stats(raw: dict[str, int]) -> dict[str, Any]:
    count = raw.get("count", 0)
    errors = raw.get("error_count", 0)
    buckets = {name: raw.get(name, 0) for name in LATENCY_BUCKETS}
    return {
        "count": count,
        "error_count": errors,
        "error_rate": round(errors / count, 4) if count else 0.0,
        "latency_buckets": buckets,
        "p95_bucket": _p95_bucket(buckets),
        "status_classes": {name: raw.get(name, 0) for name in STATUS_CLASSES},
    }


def _verdict_stats(raw: dict[str, int]) -> tuple[dict[str, int], dict[str, float]]:
    counts = {code: raw.get(code, 0) for code in VERDICT_CODES}
    total = sum(counts.values())
    ratios = {code: (round(value / total, 4) if total else 0.0) for code, value in counts.items()}
    return counts, ratios


def _aggregate_endpoints(daily: list[dict[str, Any]], endpoint: str) -> dict[str, Any]:
    combined: dict[str, int] = {}
    for day in daily:
        raw = day["endpoints"][endpoint]
        combined["count"] = combined.get("count", 0) + raw["count"]
        combined["error_count"] = combined.get("error_count", 0) + raw["error_count"]
        for name, value in raw["latency_buckets"].items():
            combined[name] = combined.get(name, 0) + value
        for name, value in raw["status_classes"].items():
            combined[name] = combined.get(name, 0) + value
    return _endpoint_stats(combined)


def _empty_daily(days: int, now: datetime | None) -> list[dict[str, Any]]:
    today = kst_now(now).date()
    return [
        {
            "date": (today - timedelta(days=offset)).isoformat(),
            "endpoints": {endpoint: _endpoint_stats({}) for endpoint in ENDPOINTS},
            "verdicts": dict.fromkeys(VERDICT_CODES, 0),
            "verdict_ratios": dict.fromkeys(VERDICT_CODES, 0.0),
        }
        for offset in range(days - 1, -1, -1)
    ]


def _build_report(
    days: int, now: datetime | None, daily: list[dict[str, Any]], *, available: bool
) -> dict[str, Any]:
    verdict_totals: Counter[str] = Counter()
    for day in daily:
        verdict_totals.update(day["verdicts"])
    verdict_counts = {code: verdict_totals.get(code, 0) for code in VERDICT_CODES}
    total_verdicts = sum(verdict_counts.values())
    return {
        "days": days,
        "available": available,
        "generated_at": (now or utcnow()).isoformat(timespec="seconds") + "Z",
        "timezone": "Asia/Seoul",
        "endpoints": list(ENDPOINTS),
        "daily": daily,
        "totals": {
            "endpoints": {
                endpoint: _aggregate_endpoints(daily, endpoint) for endpoint in ENDPOINTS
            },
            "verdicts": verdict_counts,
            "verdict_ratios": {
                code: (round(value / total_verdicts, 4) if total_verdicts else 0.0)
                for code, value in verdict_counts.items()
            },
        },
    }


def read_metrics(
    redis: RedisConnection | None, *, days: int, now: datetime | None = None
) -> dict[str, Any]:
    """최근 days 일(오늘 포함)의 요청 지표와 판정 분포를 읽습니다."""
    if days < 1 or days > MAX_DAYS:
        raise ValueError(f"days 는 1 이상 {MAX_DAYS} 이하여야 합니다: {days}")

    try:
        client = _client(redis)
        if client is None:
            return _build_report(days, now, _empty_daily(days, now), available=False)

        today = kst_now(now).date()
        daily: list[dict[str, Any]] = []
        for offset in range(days - 1, -1, -1):
            target = today - timedelta(days=offset)
            day = target.strftime("%Y%m%d")
            endpoints = {
                endpoint: _endpoint_stats(_int_map(client.hgetall(metrics_key(day, endpoint))))
                for endpoint in ENDPOINTS
            }
            verdicts, ratios = _verdict_stats(_int_map(client.hgetall(verdict_key(day))))
            daily.append(
                {
                    "date": target.isoformat(),
                    "endpoints": endpoints,
                    "verdicts": verdicts,
                    "verdict_ratios": ratios,
                }
            )
        return _build_report(days, now, daily, available=True)
    except Exception as exc:
        _note_failure(redis, exc, "지표 조회")
        return _build_report(days, now, _empty_daily(days, now), available=False)
