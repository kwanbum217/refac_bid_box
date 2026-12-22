"""현재 모델 유지 판정이 실패 이력·실패 알림으로 남지 않는지 검증합니다."""

from contextlib import asynccontextmanager

import pytest


def _prepare(monkeypatch, engine_result):
    from src.app.core.config import settings
    from src.tasks import scheduled_tasks, worker

    recorded: list[bool] = []
    sent: list[tuple[str, str]] = []

    @asynccontextmanager
    async def _guard(_name):
        yield

    class _Claim:
        status = scheduled_tasks.ScheduleClaimStatus.ACQUIRED
        acquired = True
        token = ""

    async def _notify(title, lines, *, level="info"):
        sent.append((title, level))

    def _record(*args, **kwargs):
        recorded.append(kwargs["success"] if "success" in kwargs else args[2])

    monkeypatch.setattr(settings, "ML_AUTO_PROMOTION_ENABLED", True)
    monkeypatch.setattr(worker, "heavy_task_guard", _guard)
    monkeypatch.setattr(worker, "record_schedule_result", _record)
    monkeypatch.setattr(scheduled_tasks, "_acquire_ml_auto_promotion_claim", _Claim)
    monkeypatch.setattr(scheduled_tasks, "_weekly_retrain_claim_held", lambda: False)
    monkeypatch.setattr(
        scheduled_tasks, "_run_ml_auto_promotion_engine", lambda: dict(engine_result)
    )
    monkeypatch.setattr(scheduled_tasks, "notify", _notify)
    return scheduled_tasks.ml_auto_promotion_task, recorded, sent


@pytest.mark.asyncio
async def test_quality_rejection_is_recorded_as_success_and_notified_as_info(monkeypatch):
    task, recorded, sent = _prepare(
        monkeypatch,
        {
            "status": "rejected",
            "reason_codes": ["not_significantly_better"],
            "reasons": ["차이 없음"],
        },
    )

    result = await task({})

    assert result["status"] == "kept_current"
    assert result["engine_status"] == "rejected"
    assert recorded == [True]
    assert sent == [("ML 자동 승격 판정: 현재 모델 유지", "info")]


@pytest.mark.asyncio
async def test_already_judged_rejection_is_not_notified_again(monkeypatch):
    task, recorded, sent = _prepare(
        monkeypatch,
        {
            "status": "rejected",
            "reason_codes": ["existing_verdict_not_approved"],
            "already_judged": True,
        },
    )

    result = await task({})

    assert result["status"] == "kept_current"
    assert recorded == [True]
    assert sent == []


@pytest.mark.asyncio
async def test_promotion_execution_failure_stays_failure(monkeypatch):
    task, recorded, sent = _prepare(
        monkeypatch,
        {"status": "rejected", "reason_codes": ["promotion_failed"], "reasons": ["복사 실패"]},
    )

    result = await task({})

    assert result["status"] == "rejected"
    assert recorded == [False]
    assert sent == [("ML 자동 승격 실패", "error")]
