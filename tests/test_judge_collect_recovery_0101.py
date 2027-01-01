from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

KST = timezone(timedelta(hours=9))
SLOT = "2026-12-30T05:00:00+09:00"
NOW = datetime(2026, 12, 30, 6, 0, tzinfo=KST)
COLLECT_STARTED = "2026-12-29T20:00:10+00:00"


class _Interrupted(BaseException):
    """재부팅으로 실행기가 중간에 죽은 상황을 흉내낸다."""


def _schedule_path(autopilot) -> Path:
    return autopilot.paths["state"].parent / "schedule.json"


def _autopilot_with_calls(tmp_path: Path, *, ready: bool = True, status: str = "done"):
    from tests.test_judge_autopilot_20261205 import _autopilot

    autopilot = _autopilot(tmp_path)
    autopilot.paths["state"].parent.mkdir(parents=True, exist_ok=True)
    state = {"ready": ready}
    autopilot.readiness_problems = lambda: [] if state["ready"] else ["Docker"]
    calls: list[str] = []

    def run():
        calls.append("run")
        return {"status": status}

    autopilot.run = run
    return autopilot, calls, state


def _write_schedule(autopilot, **overrides) -> tuple[Path, dict]:
    record = {
        "slot": SLOT,
        "trigger": "schedule",
        "drift_windows_handled": [],
        "attempted_at": "2026-12-30T05:00:05+09:00",
        "result": "running",
    }
    record.update(overrides)
    path = _schedule_path(autopilot)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path, record


def _write_state(
    autopilot,
    *,
    status: str = "running",
    current_stage: str = "collect",
    collect_status: str = "running",
    context: dict | None = None,
    started_at: str = COLLECT_STARTED,
    collect_started_at: str | None = COLLECT_STARTED,
    later_stage_status: dict[str, str] | None = None,
) -> tuple[Path, dict]:
    from scripts.judge_autopilot import SCHEMA_VERSION, STAGES

    stages = {stage: {"status": "pending"} for stage in STAGES}
    collect_state: dict = {"status": collect_status}
    if collect_started_at is not None:
        collect_state["started_at"] = collect_started_at
    if collect_status == "completed":
        collect_state["finished_at"] = COLLECT_STARTED
    stages["collect"] = collect_state
    for stage, stage_status in (later_stage_status or {}).items():
        stages[stage] = {"status": stage_status}
    payload = {
        "schema_version": SCHEMA_VERSION,
        "run_id": "judge-20261230-050000-recover",
        "status": status,
        "current_stage": current_stage,
        "started_at": started_at,
        "updated_at": collect_started_at or started_at,
        "context": {} if context is None else context,
        "stages": stages,
    }
    path = autopilot.paths["state"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path, payload


def test_normal_completed_cycle_is_not_run_again(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    schedule_path, _ = _write_schedule(
        autopilot,
        result="done",
        finished_at="2026-12-30T05:10:00+09:00",
    )
    _write_state(autopilot, status="done", current_stage="done", collect_status="completed")
    before = schedule_path.read_text(encoding="utf-8")

    assert run_if_due(autopilot, NOW) == 0
    assert calls == []
    assert schedule_path.read_text(encoding="utf-8") == before


def test_interrupted_collect_recovers_once_in_same_cycle(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    _, original = _write_schedule(autopilot)
    _write_state(autopilot)

    assert run_if_due(autopilot, NOW) == 0
    assert calls == ["run"]
    record = json.loads(_schedule_path(autopilot).read_text(encoding="utf-8"))
    assert record["slot"] == SLOT
    assert record["result"] == "done"
    assert record["recovery_attempts"] == 1
    # 중단된 첫 시도의 증거를 덮어쓰지 않고 보존한다.
    assert record["attempted_at"] == original["attempted_at"]
    assert record["interrupted_attempt"]["attempted_at"] == original["attempted_at"]
    assert record["interrupted_attempt"]["result"] == "running"

    assert run_if_due(autopilot, NOW + timedelta(hours=1)) == 0
    assert calls == ["run"]
    again = json.loads(_schedule_path(autopilot).read_text(encoding="utf-8"))
    assert again["result"] == "done"
    assert again["recovery_attempts"] == 1


def test_failed_recovery_is_not_retried_in_same_cycle(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot, calls, _ = _autopilot_with_calls(tmp_path, status="failed")
    _write_schedule(autopilot)
    _write_state(autopilot)

    assert run_if_due(autopilot, NOW) == 1
    assert calls == ["run"]
    record = json.loads(_schedule_path(autopilot).read_text(encoding="utf-8"))
    assert record["result"] == "failed"
    assert record["recovery_attempts"] == 1

    assert run_if_due(autopilot, NOW + timedelta(minutes=30)) == 0
    assert calls == ["run"]


def test_recovery_is_not_repeated_after_second_interruption(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    _write_schedule(autopilot)
    _write_state(autopilot)

    def interrupted_run():
        calls.append("run")
        raise _Interrupted

    autopilot.run = interrupted_run

    with pytest.raises(_Interrupted):
        run_if_due(autopilot, NOW)
    assert calls == ["run"]
    after_first = _schedule_path(autopilot).read_text(encoding="utf-8")
    record = json.loads(after_first)
    assert record["result"] == "running"
    assert record["recovery_attempts"] == 1

    assert run_if_due(autopilot, NOW + timedelta(minutes=30)) == 0
    assert calls == ["run"]
    assert _schedule_path(autopilot).read_text(encoding="utf-8") == after_first


def test_held_lock_does_not_consume_or_duplicate_recovery(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due
    from tests.test_judge_autopilot_20261205 import _autopilot

    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    schedule_path, _ = _write_schedule(autopilot)
    state_path, _ = _write_state(autopilot)
    before_schedule = schedule_path.read_text(encoding="utf-8")
    before_state = state_path.read_text(encoding="utf-8")
    other = _autopilot(tmp_path)
    other._acquire_lock()
    try:
        assert run_if_due(autopilot, NOW) == 0
        assert calls == []
        assert schedule_path.read_text(encoding="utf-8") == before_schedule
        assert state_path.read_text(encoding="utf-8") == before_state
    finally:
        other._release_lock()

    assert run_if_due(autopilot, NOW + timedelta(minutes=5)) == 0
    assert calls == ["run"]
    record = json.loads(schedule_path.read_text(encoding="utf-8"))
    assert record["result"] == "done"
    assert record["recovery_attempts"] == 1


def test_incomplete_readiness_does_not_consume_recovery(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot, calls, readiness = _autopilot_with_calls(tmp_path, ready=False)
    schedule_path, _ = _write_schedule(autopilot)
    _write_state(autopilot)
    before = schedule_path.read_text(encoding="utf-8")

    assert run_if_due(autopilot, NOW) == 0
    assert calls == []
    assert schedule_path.read_text(encoding="utf-8") == before

    readiness["ready"] = True
    assert run_if_due(autopilot, NOW + timedelta(minutes=5)) == 0
    assert calls == ["run"]
    record = json.loads(schedule_path.read_text(encoding="utf-8"))
    assert record["result"] == "done"
    assert record["recovery_attempts"] == 1


def test_progressed_collect_artifacts_block_recovery_and_are_preserved(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    schedule_path, _ = _write_schedule(autopilot)
    state_path, _ = _write_state(autopilot)
    judge_results = autopilot.paths["judge_results"]
    judge_results.parent.mkdir(parents=True, exist_ok=True)
    judge_results.write_text('{"items": 1}\n', encoding="utf-8")
    started = datetime(2026, 12, 29, 20, 0, 10, tzinfo=UTC).timestamp()
    os.utime(judge_results, (started + 30, started + 30))
    before_schedule = schedule_path.read_text(encoding="utf-8")
    before_state = state_path.read_text(encoding="utf-8")

    assert run_if_due(autopilot, NOW) == 0
    assert calls == []
    assert schedule_path.read_text(encoding="utf-8") == before_schedule
    assert state_path.read_text(encoding="utf-8") == before_state
    assert judge_results.read_text(encoding="utf-8") == '{"items": 1}\n'

    judge_results.unlink()
    assert run_if_due(autopilot, NOW + timedelta(minutes=5)) == 0
    assert calls == ["run"]


@pytest.mark.parametrize(
    "state_kwargs",
    [
        {"current_stage": "build"},
        {"collect_status": "completed"},
        {"context": {"collect": {"items": 3}}},
        {"later_stage_status": {"gold_prepare": "running"}},
    ],
)
def test_non_interrupted_collect_state_is_not_recovered(tmp_path: Path, state_kwargs: dict) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    schedule_path, _ = _write_schedule(autopilot)
    state_path, _ = _write_state(autopilot, **state_kwargs)
    before_schedule = schedule_path.read_text(encoding="utf-8")
    before_state = state_path.read_text(encoding="utf-8")

    assert run_if_due(autopilot, NOW) == 0
    assert calls == []
    assert schedule_path.read_text(encoding="utf-8") == before_schedule
    assert state_path.read_text(encoding="utf-8") == before_state


def test_drift_trigger_and_corrupt_state_are_not_recovered(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    schedule_path, _ = _write_schedule(autopilot, trigger="drift")
    state_path, _ = _write_state(autopilot)
    before_schedule = schedule_path.read_text(encoding="utf-8")
    before_state = state_path.read_text(encoding="utf-8")

    assert run_if_due(autopilot, NOW) == 0
    assert calls == []
    assert schedule_path.read_text(encoding="utf-8") == before_schedule
    assert state_path.read_text(encoding="utf-8") == before_state

    _write_schedule(autopilot)
    state_path.write_text("{broken", encoding="utf-8")
    before_schedule = schedule_path.read_text(encoding="utf-8")
    before_broken = state_path.read_text(encoding="utf-8")
    assert run_if_due(autopilot, NOW) == 0
    assert calls == []
    assert schedule_path.read_text(encoding="utf-8") == before_schedule
    assert state_path.read_text(encoding="utf-8") == before_broken


def test_corrupt_schedule_is_preserved_without_running(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    schedule_path = _schedule_path(autopilot)
    schedule_path.parent.mkdir(parents=True, exist_ok=True)
    schedule_path.write_text("{broken", encoding="utf-8")
    _write_state(autopilot)

    assert run_if_due(autopilot, NOW) == 0
    assert calls == []
    assert schedule_path.read_text(encoding="utf-8") == "{broken"


def test_lock_recheck_preserves_concurrent_completion(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    schedule_path = _schedule_path(autopilot)
    completed = {
        "slot": SLOT,
        "trigger": "schedule",
        "drift_windows_handled": [],
        "attempted_at": "2026-12-30T05:00:05+09:00",
        "result": "done",
        "finished_at": "2026-12-30T05:05:00+09:00",
    }
    original_acquire = autopilot._acquire_lock

    def racing_acquire():
        original_acquire()
        schedule_path.parent.mkdir(parents=True, exist_ok=True)
        schedule_path.write_text(
            json.dumps(completed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    autopilot._acquire_lock = racing_acquire

    assert run_if_due(autopilot, NOW) == 0
    assert calls == []
    assert json.loads(schedule_path.read_text(encoding="utf-8")) == completed
    assert autopilot._lock_file is None


def test_previous_cycle_running_record_starts_new_cycle_normally(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    schedule_path, _ = _write_schedule(autopilot)
    _write_state(autopilot)
    next_cycle = datetime(2027, 1, 6, 6, 0, tzinfo=KST)

    assert run_if_due(autopilot, next_cycle) == 0
    assert calls == ["run"]
    record = json.loads(schedule_path.read_text(encoding="utf-8"))
    assert record["slot"] == "2027-01-06T05:00:00+09:00"
    assert record["result"] == "done"
    assert "recovery_attempts" not in record
