import asyncio
import concurrent.futures
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

import httpx
from fastapi import APIRouter, Response, status
from sqlalchemy import text

from src.app.core.config import settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/health", tags=["Health"])

CHECK_TIMEOUT_SECONDS = 2.0
WARMUP_TIMEOUT_SECONDS = 300.0
# 실행 중인 확인을 추적해 타임아웃 뒤에도 끝나지 않은 확인을 같은 이름으로
# 다시 띄우지 않습니다. 의존성 하나가 막히면 요청마다 스레드가 쌓이던 문제입니다.
# 값은 (시작 시각, 결과)이며, 동시에 들어온 요청은 같은 결과를 함께 기다립니다.
_inflight_checks: dict[
    tuple[str, Callable[..., Any]], tuple[float, concurrent.futures.Future[Any]]
] = {}
_inflight_lock = threading.Lock()
_ORIGINAL_TO_THREAD = asyncio.to_thread


def _start_daemon_check(name: str, check: Callable[[], Any]) -> asyncio.Future[Any] | None:
    """확인을 데몬 스레드로 띄우거나, 방금 시작된 같은 확인의 결과를 함께 기다립니다.

    제한 시간을 넘기고도 끝나지 않은 확인이 있으면 None 을 돌려줍니다. 막 시작된 확인까지
    None 으로 답하면 동시에 들어온 두 번째 요청이 정상 서버를 장애로 보게 됩니다.
    """
    key = (name, check)
    with _inflight_lock:
        running = _inflight_checks.get(key)
        if running is not None:
            started_at, shared = running
            if time.monotonic() - started_at >= CHECK_TIMEOUT_SECONDS:
                return None
            return asyncio.wrap_future(shared)

        shared = concurrent.futures.Future()
        # 실행 중으로 표시해, 기다리다 떠난 요청이 다른 요청의 결과를 취소하지 못하게 합니다.
        shared.set_running_or_notify_cancel()

        def worker() -> None:
            outcome: Any = None
            error: Exception | None = None
            try:
                outcome = check()
            except Exception as exc:
                error = exc
            finally:
                with _inflight_lock:
                    _inflight_checks.pop(key, None)
            if error is not None:
                shared.set_exception(error)
            else:
                shared.set_result(outcome)

        _inflight_checks[key] = (time.monotonic(), shared)
        threading.Thread(target=worker, name=f"health-check-{name}", daemon=True).start()
        return asyncio.wrap_future(shared)


def _check_mysql() -> None:
    from src.app.core.db import engine

    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))


def _check_redis() -> None:
    import redis

    client = redis.Redis.from_url(
        settings.REDIS_URL,
        socket_connect_timeout=CHECK_TIMEOUT_SECONDS,
        socket_timeout=CHECK_TIMEOUT_SECONDS,
    )
    try:
        client.ping()
    finally:
        client.close()


def _check_meilisearch() -> None:
    headers = (
        {"Authorization": f"Bearer {settings.MEILI_MASTER_KEY}"}
        if settings.MEILI_MASTER_KEY
        else {}
    )
    response = httpx.get(
        f"{settings.MEILI_URL.rstrip('/')}/health",
        headers=headers,
        timeout=CHECK_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    if response.json().get("status") != "available":
        raise RuntimeError("unexpected_health_status")


def _check_model_registry() -> None:
    from src.ml.model_registry import CATEGORY_DEFAULT_MODELS, ModelRegistry

    unavailable = [
        model_id
        for model_id in set(CATEGORY_DEFAULT_MODELS.values())
        if ModelRegistry.get_model(model_id) is None
    ]
    if unavailable:
        raise RuntimeError("serving_model_unavailable")


def _check_chromadb() -> None:
    from src.rag.chroma_client import verify_default_collection

    verify_default_collection()


class WarmupState:
    """애플리케이션 기동 시점의 백그라운드 예열(warmup) 진행 및 완료 상태를 추적합니다."""

    def __init__(self) -> None:
        self._started: bool = False
        self._started_at: float | None = None
        self._llm: bool = True
        self._predictor: bool = True
        self._vector: bool = True
        self._search: bool = True
        self._llm_done: bool = True
        self._predictor_done: bool = True
        self._vector_done: bool = True
        self._search_done: bool = True
        self._llm_error: str | None = None
        self._predictor_error: str | None = None
        self._vector_error: str | None = None
        self._search_error: str | None = None

    def start(self) -> None:
        self._started = True
        self._started_at = time.monotonic()
        self._llm = False
        self._predictor = False
        self._vector = False
        self._search = False
        self._llm_done = False
        self._predictor_done = False
        self._vector_done = False
        self._search_done = False
        self._llm_error = None
        self._predictor_error = None
        self._vector_error = None
        self._search_error = None

    def reset(self) -> None:
        self._started = False
        self._started_at = None
        self._llm = True
        self._predictor = True
        self._vector = True
        self._search = True
        self._llm_done = True
        self._predictor_done = True
        self._vector_done = True
        self._search_done = True
        self._llm_error = None
        self._predictor_error = None
        self._vector_error = None
        self._search_error = None

    def mark_llm_done(
        self, success: bool = True, skipped: bool = False, error: str | None = None
    ) -> None:
        self._llm = success or skipped
        self._llm_done = True
        self._llm_error = error

    def mark_predictor_done(
        self, success: bool = True, skipped: bool = False, error: str | None = None
    ) -> None:
        self._predictor = success or skipped
        self._predictor_done = True
        self._predictor_error = error

    def mark_vector_done(
        self, success: bool = True, skipped: bool = False, error: str | None = None
    ) -> None:
        self._vector = success or skipped
        self._vector_done = True
        self._vector_error = error

    def mark_search_done(
        self, success: bool = True, skipped: bool = False, error: str | None = None
    ) -> None:
        self._search = success or skipped
        self._search_done = True
        self._search_error = error

    @property
    def is_started(self) -> bool:
        return self._started

    def _snapshot(self) -> tuple[dict[str, dict[str, Any]], bool]:
        """현재 예열 상태와 모든 작업의 종료 여부를 계산합니다.

        예열이 일정 시간 넘게 끝나지 않으면 남은 작업을 실패로 간주해 ready 응답이
        영구 503 에 갇히지 않게 합니다.
        """
        timed_out = (
            self._started
            and self._started_at is not None
            and (time.monotonic() - self._started_at) >= WARMUP_TIMEOUT_SECONDS
        )
        raw = (
            ("llm", self._llm, self._llm_done, self._llm_error),
            ("predictor", self._predictor, self._predictor_done, self._predictor_error),
            ("vector_search", self._vector, self._vector_done, self._vector_error),
            ("search", self._search, self._search_done, self._search_error),
        )
        details: dict[str, dict[str, Any]] = {}
        finished = True
        for name, ok, done, error in raw:
            if timed_out and not done:
                ok = False
                done = True
                error = error or "warmup_timeout"
            if not done:
                finished = False
            details[name] = {"ok": ok, "error": error}
        return details, finished

    @property
    def completed(self) -> bool:
        if not self._started:
            return True
        details, _ = self._snapshot()
        return all(detail["ok"] for detail in details.values())

    @property
    def finished(self) -> bool:
        if not self._started:
            return True
        _, finished = self._snapshot()
        return finished

    def get_summary(self) -> dict[str, Any]:
        details, finished = self._snapshot()
        return {
            "completed": all(detail["ok"] for detail in details.values()),
            "finished": finished,
            "started": self._started,
            "details": details,
        }


warmup_state = WarmupState()


def _check_llm() -> dict[str, Any]:
    started_at = time.perf_counter()
    try:
        from src.rag.llm import build_backend

        backend = build_backend()
        if backend is None:
            return {
                "ok": False,
                "provider": getattr(settings, "LLM_PROVIDER", "unknown"),
                "detail": "llm_backend_unavailable",
                "latency_ms": round((time.perf_counter() - started_at) * 1000, 3),
            }
        available = backend.available()
        return {
            "ok": bool(available),
            "provider": getattr(backend, "name", settings.LLM_PROVIDER),
            "detail": None if available else "llm_service_unavailable",
            "latency_ms": round((time.perf_counter() - started_at) * 1000, 3),
        }
    except Exception as exc:
        # 원문 예외 메시지에는 DSN·키·내부 경로가 섞일 수 있으므로 응답에는 분류만
        # 싣고 원문은 로그로만 남깁니다. 다른 의존성 점검(_run_check)과 같은 규칙입니다.
        logger.warning("LLM 헬스체크 실패: %s", exc)
        return {
            "ok": False,
            "provider": getattr(settings, "LLM_PROVIDER", "unknown"),
            "detail": _safe_failure_detail(exc),
            "latency_ms": round((time.perf_counter() - started_at) * 1000, 3),
        }


def _safe_failure_detail(exc: BaseException) -> str:
    classification = "timeout" if isinstance(exc, TimeoutError) else "dependency_check_failed"
    return f"{type(exc).__name__}: {classification}"


def _determine_readiness_status(
    checks: dict[str, dict[str, Any]],
    warmup_status: dict[str, Any],
    llm_status: dict[str, Any],
) -> tuple[str, bool]:
    """운영 게이트를 적용해 readiness 상태와 503 여부를 결정합니다."""
    critical_checks = {"mysql", "redis", "model_registry"}
    if settings.READINESS_REQUIRE_WARMUP:
        critical_checks.add("warmup")
    if settings.READINESS_REQUIRE_LLM:
        critical_checks.add("llm")

    critical_failed = any(not checks[name]["ok"] for name in ("mysql", "redis", "model_registry"))
    if "warmup" in critical_checks:
        warmup_finished = bool(warmup_status.get("finished", warmup_status.get("completed", False)))
        predictor = warmup_status.get("details", {}).get("predictor", {})
        predictor_failed = bool(warmup_status.get("started")) and not bool(
            predictor.get("ok", True)
        )
        if not warmup_finished or predictor_failed:
            critical_failed = True
    if "llm" in critical_checks and not llm_status["ok"]:
        critical_failed = True

    if critical_failed:
        return "not_ready", True
    if (
        not all(check["ok"] for check in checks.values())
        or not warmup_status["completed"]
        or not llm_status["ok"]
    ):
        return "degraded", False
    return "ready", False


async def _run_check(name: str, check: Callable[[], None]) -> tuple[str, dict[str, Any]]:
    started_at = time.perf_counter()
    if asyncio.to_thread is not _ORIGINAL_TO_THREAD:
        try:
            await asyncio.wait_for(asyncio.to_thread(check), timeout=CHECK_TIMEOUT_SECONDS)
        except TimeoutError as exc:
            logger.warning("헬스체크 시간 초과: %s", name)
            result = {"ok": False, "detail": _safe_failure_detail(exc)}
        except Exception as exc:
            logger.exception("헬스체크 실패: %s", name)
            result = {"ok": False, "detail": _safe_failure_detail(exc)}
        else:
            result = {"ok": True, "detail": None}
        result["latency_ms"] = round((time.perf_counter() - started_at) * 1000, 3)
        return name, result
    future = _start_daemon_check(name, check)
    if future is None:
        logger.warning("헬스체크가 이전 실행에서 아직 끝나지 않았습니다: %s", name)
        result = {"ok": False, "detail": _safe_failure_detail(TimeoutError())}
    else:
        try:
            await asyncio.wait_for(future, timeout=CHECK_TIMEOUT_SECONDS)
        except TimeoutError as exc:
            logger.warning("헬스체크 시간 초과: %s", name)
            result = {"ok": False, "detail": _safe_failure_detail(exc)}
        except Exception as exc:
            logger.exception("헬스체크 실패: %s", name)
            result = {"ok": False, "detail": _safe_failure_detail(exc)}
        else:
            result = {"ok": True, "detail": None}
    result["latency_ms"] = round((time.perf_counter() - started_at) * 1000, 3)
    return name, result


async def _run_llm_check() -> dict[str, Any]:
    """LLM 확인에도 시간 제한을 걸고, 끝나지 않은 이전 확인은 다시 띄우지 않습니다."""
    started_at = time.perf_counter()
    if asyncio.to_thread is not _ORIGINAL_TO_THREAD:
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(_check_llm), timeout=CHECK_TIMEOUT_SECONDS
            )
        except TimeoutError as exc:
            logger.warning("LLM 헬스체크 시간 초과")
            return {
                "ok": False,
                "provider": getattr(settings, "LLM_PROVIDER", "unknown"),
                "detail": _safe_failure_detail(exc),
                "latency_ms": round((time.perf_counter() - started_at) * 1000, 3),
            }
    future = _start_daemon_check("llm", _check_llm)
    if future is None:
        logger.warning("LLM 헬스체크가 이전 실행에서 아직 끝나지 않았습니다")
        return {
            "ok": False,
            "provider": getattr(settings, "LLM_PROVIDER", "unknown"),
            "detail": _safe_failure_detail(TimeoutError()),
            "latency_ms": round((time.perf_counter() - started_at) * 1000, 3),
        }
    try:
        result = await asyncio.wait_for(future, timeout=CHECK_TIMEOUT_SECONDS)
    except TimeoutError as exc:
        logger.warning("LLM 헬스체크 시간 초과")
        return {
            "ok": False,
            "provider": getattr(settings, "LLM_PROVIDER", "unknown"),
            "detail": _safe_failure_detail(exc),
            "latency_ms": round((time.perf_counter() - started_at) * 1000, 3),
        }
    except Exception as exc:
        logger.warning("LLM 헬스체크 실패: %s", exc)
        return {
            "ok": False,
            "provider": getattr(settings, "LLM_PROVIDER", "unknown"),
            "detail": _safe_failure_detail(exc),
            "latency_ms": round((time.perf_counter() - started_at) * 1000, 3),
        }
    if not isinstance(result, dict):
        return {
            "ok": False,
            "provider": getattr(settings, "LLM_PROVIDER", "unknown"),
            "detail": _safe_failure_detail(RuntimeError("invalid_llm_check_result")),
            "latency_ms": round((time.perf_counter() - started_at) * 1000, 3),
        }
    return result


@router.get("")
def health_check():
    return {
        "status": "healthy",
        "service": "refac_bid_box",
        "environment": settings.ENVIRONMENT,
        "framework": "FastAPI (ASGI)",
        "database": "MySQL 8 (Docker)",
        "task_queue": "Arq (asyncio)",
    }


@router.get("/served-version", summary="실제 서빙 모델 버전 조회")
def served_version_check():
    """인메모리 모델과 디스크 승격본의 버전 상태를 조회합니다."""
    from src.ml.model_registry import ModelRegistry

    models = ModelRegistry.list_served_versions()
    mismatches = [model for model in models if model["status"] == "mismatch"]
    return {
        "status": "mismatch" if mismatches else "ok",
        "models": models,
        "mismatches": mismatches,
    }


@router.get("/live")
async def liveness_check():
    return {"status": "alive"}


@router.get("/worker", summary="Arq 워커와 스케줄 관측 상태 조회")
def worker_observation():
    """워커 관측 기록을 조회합니다. Redis 장애 시 각 값은 미상으로 반환합니다."""
    try:
        from src.app.core.cache import CacheLayer
        from src.tasks.worker import (
            QUEUE_BACKLOG_KEY,
            SCHEDULE_STATUS_KEY,
            WORKER_HEARTBEAT_KEY,
        )

        observation_cache = CacheLayer()
        # backup 워커는 별도 키(BACKUP_WORKER_HEARTBEAT_KEY)를 사용하며,
        # /health/worker 관측 상태는 일반 워커(WORKER_HEARTBEAT_KEY) 조회를 유지합니다.
        worker = observation_cache.get(WORKER_HEARTBEAT_KEY)
        queue = observation_cache.get(QUEUE_BACKLOG_KEY)
        schedules = observation_cache.get(SCHEDULE_STATUS_KEY)
        return {
            "worker": worker if isinstance(worker, dict) else None,
            "queue": queue if isinstance(queue, dict) else None,
            "schedules": schedules if isinstance(schedules, dict) else None,
        }
    except Exception:
        return {"worker": None, "queue": None, "schedules": None}


@router.get("/ready")
async def readiness_check(response: Response):
    checks = dict(
        await asyncio.gather(
            _run_check("mysql", _check_mysql),
            _run_check("redis", _check_redis),
            _run_check("meilisearch", _check_meilisearch),
            _run_check("model_registry", _check_model_registry),
            _run_check("chromadb", _check_chromadb),
        )
    )

    llm_status = await _run_llm_check()
    warmup_status = warmup_state.get_summary()

    readiness_status, not_ready = _determine_readiness_status(
        checks,
        warmup_status,
        llm_status,
    )
    if not_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return {
        "status": readiness_status,
        "checks": checks,
        "warmup": warmup_status,
        "llm": llm_status,
    }
