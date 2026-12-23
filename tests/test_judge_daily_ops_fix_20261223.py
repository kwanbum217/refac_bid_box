"""4개 업종 일일 판정 KST 크론과 오류 경고 표시를 고정합니다."""

from __future__ import annotations

from pathlib import Path

import pytest


def test_judge_daily_cron_registers_kst_0330_and_2140() -> None:
    from src.tasks import judge_daily_task, worker

    cron_kst = getattr(judge_daily_task, "JUDGE_DAILY_CRON_KST", None)
    assert cron_kst == ((3, 30), (21, 40))
    assert not hasattr(judge_daily_task, "JUDGE_DAILY_CRON_UTC")

    jobs = [
        job
        for job in worker.WorkerSettings.cron_jobs
        if getattr(job.coroutine, "__name__", "") == "judge_daily_task"
    ]
    assert {(job.hour, job.minute) for job in jobs} == {(3, 30), (21, 40)}


def test_error_alert_first_line_shows_failure_and_uncollected_counts() -> None:
    from src.tasks import judge_daily_task

    error = judge_daily_task.safe_error(
        RuntimeError("DB 연결 실패 serviceKey=SECRET1234\nSELECT * FROM hidden")
    )
    result = {
        "status": "error",
        "candidates": 0,
        "judged": 0,
        "written": 0,
        "failures": [],
        **error,
    }

    lines = judge_daily_task._alert_lines(result, "status:error")

    first = lines[0]
    assert "실행 실패" in first
    assert "RuntimeError" in first
    assert "DB 연결 실패" in first
    assert "SECRET1234" not in first
    assert "SELECT * FROM hidden" not in first
    assert "미수집" in first
    assert "미집계" in first
    assert "실패" in judge_daily_task._alert_title(result)


def test_non_error_alert_wording_and_title_are_unchanged() -> None:
    from src.tasks import judge_daily_task

    result = {
        "status": "failed",
        "candidates": 10,
        "judged": 5,
        "written": 5,
        "unjudged": 3,
        "overdue_24h": 1,
        "failures": [],
    }
    lines = judge_daily_task._alert_lines(result, "status:failed")

    assert lines[0] == "모집단 10건 · 이번 판정 5건 · 새 행 5건"
    assert lines[1] == "미판정 잔량 3건 · 24시간 초과 1건"
    assert judge_daily_task._alert_title(result) == "4개 업종 일일 판정 경고"


@pytest.mark.asyncio
async def test_task_exception_sends_failure_alert_with_safe_error(
    monkeypatch, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    from src.tasks import judge_daily_task

    statuses = judge_daily_task.ScheduleClaimStatus
    monkeypatch.setattr(judge_daily_task, "_judge_daily_enabled", lambda: True)
    monkeypatch.setattr(
        judge_daily_task,
        "_acquire_judge_daily_claim",
        lambda: SimpleNamespace(acquired=False, status=statuses.REDIS_UNAVAILABLE, token=None),
    )

    def fail_thread() -> dict[str, object]:
        raise RuntimeError("API 오류 serviceKey=SECRET1234\nSQL 상세")

    monkeypatch.setattr(judge_daily_task, "_run_judge_daily_thread", fail_thread)
    monkeypatch.setattr(judge_daily_task, "_load_state", lambda _path: {})
    monkeypatch.setattr(judge_daily_task, "_save_state", lambda _path, _payload: None)
    captured: dict[str, object] = {}

    async def fake_notify(title: str, lines: list[str], *, level: str = "info") -> None:
        captured["title"] = title
        captured["lines"] = lines
        captured["level"] = level

    monkeypatch.setattr(judge_daily_task, "notify", fake_notify)
    monkeypatch.setattr(
        judge_daily_task, "JUDGE_DAILY_STATE_PATH", tmp_path / "state.json", raising=False
    )

    outcome = await judge_daily_task.judge_daily_task({})

    assert outcome["status"] == "error"
    assert captured["level"] == "warning"
    assert "실패" in str(captured["title"])
    lines = list(captured["lines"])
    assert "실행 실패" in lines[0]
    assert "RuntimeError" in lines[0]
    assert "API 오류" in lines[0]
    assert "SECRET1234" not in lines[0]
    assert "미수집" in lines[0]
