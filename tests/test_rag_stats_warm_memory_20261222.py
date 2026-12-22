"""
tests/test_rag_stats_warm_memory_20261222.py

시·도 용역 통계 예열이 기본 1800초 타임아웃으로 끊겨 스레드가 고아로 남고,
다음 회차와 겹쳐 메모리·DB 부하가 쌓이는 결함을 고정합니다.
"""

from __future__ import annotations

import asyncio
import threading
from unittest.mock import MagicMock

import pytest

from src.tasks import rag_stats_warm, scheduled_tasks, worker
from src.tasks.worker import WorkerSettings


def _acquired_claim(token: str) -> scheduled_tasks.ScheduleClaimResult:
    return scheduled_tasks.ScheduleClaimResult(
        status=scheduled_tasks.ScheduleClaimStatus.ACQUIRED,
        key=scheduled_tasks.RAG_STATS_WARM_CLAIM_KEY,
        owner=scheduled_tasks.RAG_STATS_WARM_SCHEDULE_NAME,
        ttl=scheduled_tasks.RAG_STATS_WARM_JOB_TIMEOUT_SECONDS,
        token=token,
    )


def test_enqueued_warm_job_uses_cron_timeout_in_arq_worker() -> None:
    """수집 뒤 훅이 큐에 넣은 예열 잡도 워커에서 5400초 상한을 써야 합니다."""
    from arq.worker import Worker

    registered = Worker(
        functions=WorkerSettings.functions,
        cron_jobs=WorkerSettings.cron_jobs,
        job_timeout=WorkerSettings.job_timeout,
        handle_signals=False,
    )

    function = registered.functions[scheduled_tasks.RAG_STATS_WARM_JOB_NAME]
    effective = registered.job_timeout_s if function.timeout_s is None else function.timeout_s
    assert scheduled_tasks.RAG_STATS_WARM_JOB_TIMEOUT_SECONDS == 5400
    assert registered.job_timeout_s == 1800
    assert effective == scheduled_tasks.RAG_STATS_WARM_JOB_TIMEOUT_SECONDS


def test_warm_stops_between_questions_and_keeps_finished_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """취소 신호가 오면 진행 중 질문까지만 끝내고 다음 질문은 시작하지 않습니다."""
    import inspect

    assert "stop_event" in inspect.signature(rag_stats_warm.warm_rag_region_stats).parameters
    executed: list[str] = []
    stop_event = threading.Event()

    def _fake_retrieve(db, plan):
        executed.append(plan.semantic_query)
        stop_event.set()

    monkeypatch.setattr(rag_stats_warm, "retrieve_structured_data", _fake_retrieve)
    outcome = rag_stats_warm.warm_rag_region_stats(
        MagicMock(),
        questions=["서울 용역 낙찰률 알려줘", "부산 용역 낙찰률 알려줘"],
        stop_event=stop_event,
    )

    assert executed == ["서울 용역 낙찰률 알려줘"]
    assert outcome["succeeded"] == 1
    assert outcome.get("stopped") is True
    assert outcome["status"] == "cancelled"


def test_cancellation_waits_thread_and_releases_claim_after_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """취소돼도 작업 스레드가 멈춘 뒤에만 선점 키를 풀어 다음 회차와 겹치지 않게 합니다."""
    started = threading.Event()
    release = threading.Event()
    observed: dict[str, object] = {}
    released: list[tuple[str, str]] = []

    monkeypatch.setattr(
        scheduled_tasks, "acquire_schedule_claim", lambda owner, **k: _acquired_claim("warm-token")
    )
    monkeypatch.setattr(
        scheduled_tasks,
        "release_schedule_claim",
        lambda key, token: released.append((key, token)),
    )

    def _fake_thread() -> dict[str, object]:
        observed["stop_event"] = scheduled_tasks._warm_stop_event.get()
        started.set()
        release.wait(timeout=5)
        return {"status": "success"}

    monkeypatch.setattr(scheduled_tasks, "_warm_rag_stats_thread", _fake_thread)

    async def _scenario() -> None:
        task = asyncio.create_task(scheduled_tasks._run_rag_stats_warm())
        await asyncio.get_running_loop().run_in_executor(None, started.wait, 2)
        task.cancel()
        await asyncio.sleep(0.05)
        stop_event = observed.get("stop_event")
        assert isinstance(stop_event, threading.Event)
        assert stop_event.is_set()
        assert released == []
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_scenario())

    assert released == [(scheduled_tasks.RAG_STATS_WARM_CLAIM_KEY, "warm-token")]


def test_warm_job_timeout_constant_matches_worker_function_registration() -> None:
    """함수 목록에도 같은 타임아웃이 적용돼 크론과 큐 적재 잡의 상한이 일치합니다."""
    assert worker.RAG_STATS_WARM_JOB_TIMEOUT_SECONDS == 5400
    registered = {
        getattr(getattr(fn, "coroutine", fn), "__name__", ""): getattr(fn, "timeout_s", None)
        for fn in WorkerSettings.functions
    }
    assert registered[scheduled_tasks.RAG_STATS_WARM_JOB_NAME] == 5400
