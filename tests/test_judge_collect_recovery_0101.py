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
_MISSING = object()
_DERIVE = object()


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
    started_at: object = COLLECT_STARTED,
    collect_started_at: object = COLLECT_STARTED,
    updated_at: object = _DERIVE,
    run_id: object = "judge-20261230-050000-recover",
    later_stage_status: dict[str, str] | None = None,
) -> tuple[Path, dict]:
    from scripts.judge_autopilot import SCHEMA_VERSION, STAGES

    stages = {stage: {"status": "pending"} for stage in STAGES}
    collect_state: dict = {"status": collect_status}
    if collect_started_at is not _MISSING:
        collect_state["started_at"] = collect_started_at
    if collect_status == "completed":
        collect_state["finished_at"] = COLLECT_STARTED
    stages["collect"] = collect_state
    for stage, stage_status in (later_stage_status or {}).items():
        stages[stage] = {"status": stage_status}
    payload: dict = {
        "schema_version": SCHEMA_VERSION,
        "status": status,
        "current_stage": current_stage,
        "context": {} if context is None else context,
        "stages": stages,
    }
    if run_id is not _MISSING:
        payload["run_id"] = run_id
    if started_at is not _MISSING:
        payload["started_at"] = started_at
    if updated_at is _DERIVE:
        updated_at = collect_started_at if isinstance(collect_started_at, str) else started_at
    if updated_at is not _MISSING:
        payload["updated_at"] = updated_at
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


def _assert_skip_preserved(autopilot, calls, schedule_path: Path, state_path: Path, now) -> None:
    from scripts.judge_autopilot import run_if_due

    before_schedule = schedule_path.read_bytes()
    before_state = state_path.read_bytes()
    assert run_if_due(autopilot, now) == 0
    assert calls == []
    assert schedule_path.read_bytes() == before_schedule
    assert state_path.read_bytes() == before_state


def test_operational_control_recovers_once_in_same_cycle(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    schedule_path, _ = _write_schedule(
        autopilot,
        attempted_at="2026-12-30T10:49:02.968856+09:00",
    )
    _write_state(
        autopilot,
        started_at="2026-12-30T01:49:04+00:00",
        collect_started_at="2026-12-30T01:49:04+00:00",
        updated_at="2026-12-30T01:49:04+00:00",
    )
    now = datetime(2027, 1, 1, 15, 0, tzinfo=KST)

    assert run_if_due(autopilot, now) == 0
    assert calls == ["run"]
    record = json.loads(schedule_path.read_text(encoding="utf-8"))
    assert record["result"] == "done"
    assert record["recovery_attempts"] == 1
    assert record["attempted_at"] == "2026-12-30T10:49:02.968856+09:00"

    assert run_if_due(autopilot, now + timedelta(hours=2)) == 0
    assert calls == ["run"]
    again = json.loads(schedule_path.read_text(encoding="utf-8"))
    assert again["recovery_attempts"] == 1


def test_equivalent_instants_across_timezones_and_precision_recover(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    _write_schedule(autopilot, attempted_at="2026-12-30T05:00:05.000000+09:00")
    _write_state(
        autopilot,
        started_at="2026-12-29T20:00:05+00:00",
        collect_started_at="2026-12-30T05:00:05+09:00",
        updated_at="2026-12-29T20:00:05Z",
    )

    assert run_if_due(autopilot, NOW) == 0
    assert calls == ["run"]
    record = json.loads(_schedule_path(autopilot).read_text(encoding="utf-8"))
    assert record["recovery_attempts"] == 1


@pytest.mark.parametrize(
    "state_kwargs",
    [
        pytest.param(
            {
                "started_at": "2026-12-30T07:00:00+09:00",
                "collect_started_at": "2026-12-30T07:00:00+09:00",
                "updated_at": "2026-12-30T07:00:00+09:00",
            },
            id="all-future",
        ),
        pytest.param(
            {
                "started_at": "2027-01-06T05:00:00+09:00",
                "collect_started_at": "2027-01-06T05:00:00+09:00",
                "updated_at": "2027-01-06T05:00:00+09:00",
            },
            id="next-slot",
        ),
        pytest.param(
            {
                "collect_started_at": "2026-12-30T07:00:00+09:00",
                "updated_at": "2026-12-30T07:00:00+09:00",
            },
            id="collect-future",
        ),
        pytest.param(
            {"updated_at": "2026-12-30T07:00:00+09:00"},
            id="updated-future",
        ),
    ],
)
def test_future_state_timestamps_are_not_recovered(tmp_path: Path, state_kwargs: dict) -> None:
    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    schedule_path, _ = _write_schedule(autopilot)
    state_path, _ = _write_state(autopilot, **state_kwargs)

    _assert_skip_preserved(autopilot, calls, schedule_path, state_path, NOW)


def test_future_schedule_attempted_at_is_not_recovered(tmp_path: Path) -> None:
    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    schedule_path, _ = _write_schedule(
        autopilot,
        attempted_at="2026-12-30T08:00:00+09:00",
    )
    state_path, _ = _write_state(
        autopilot,
        started_at="2026-12-30T09:00:00+09:00",
        collect_started_at="2026-12-30T09:00:00+09:00",
        updated_at="2026-12-30T09:00:00+09:00",
    )

    _assert_skip_preserved(autopilot, calls, schedule_path, state_path, NOW)


def test_non_utf8_state_is_preserved_without_running(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    schedule_path, _ = _write_schedule(autopilot)
    state_path = autopilot.paths["state"]
    state_path.parent.mkdir(parents=True, exist_ok=True)
    bad_state = b"\xff\xfe{bad json"
    state_path.write_bytes(bad_state)
    before_schedule = schedule_path.read_bytes()
    error: Exception | None = None
    try:
        code = run_if_due(autopilot, NOW)
    except Exception as exc:
        code = None
        error = exc

    assert code == 0, f"손상 상태에서 run_if_due 가 예외로 중단되었습니다: {error!r}"
    assert calls == []
    assert schedule_path.read_bytes() == before_schedule
    assert state_path.read_bytes() == bad_state


def test_non_utf8_schedule_is_preserved_without_running(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    schedule_path = _schedule_path(autopilot)
    schedule_path.parent.mkdir(parents=True, exist_ok=True)
    bad_schedule = b'\xff\xfe{"slot":'
    schedule_path.write_bytes(bad_schedule)
    state_path, _ = _write_state(autopilot)
    before_state = state_path.read_bytes()
    error: Exception | None = None
    try:
        code = run_if_due(autopilot, NOW)
    except Exception as exc:
        code = None
        error = exc

    assert code == 0, f"손상 일정에서 run_if_due 가 예외로 중단되었습니다: {error!r}"
    assert calls == []
    assert schedule_path.read_bytes() == bad_schedule
    assert state_path.read_bytes() == before_state


@pytest.mark.parametrize(
    "run_id",
    [
        pytest.param(_MISSING, id="missing"),
        pytest.param(None, id="null"),
        pytest.param("", id="empty"),
        pytest.param("   ", id="blank"),
        pytest.param(123, id="int"),
        pytest.param(["id"], id="list"),
    ],
)
def test_missing_or_invalid_state_run_id_is_not_recovered(tmp_path: Path, run_id: object) -> None:
    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    schedule_path, _ = _write_schedule(autopilot)
    state_path, _ = _write_state(autopilot, run_id=run_id)

    _assert_skip_preserved(autopilot, calls, schedule_path, state_path, NOW)


def test_matching_schedule_run_id_recovers_once(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    _write_schedule(autopilot, run_id="judge-20261230-050000-recover")
    _write_state(autopilot, run_id="judge-20261230-050000-recover")

    assert run_if_due(autopilot, NOW) == 0
    assert calls == ["run"]
    record = json.loads(_schedule_path(autopilot).read_text(encoding="utf-8"))
    assert record["recovery_attempts"] == 1


@pytest.mark.parametrize(
    "record_run_id",
    [
        pytest.param("other-run", id="mismatch"),
        pytest.param("", id="empty"),
        pytest.param(None, id="null"),
        pytest.param(123, id="int"),
        pytest.param(True, id="bool"),
    ],
)
def test_mismatched_or_invalid_schedule_run_id_is_not_recovered(
    tmp_path: Path, record_run_id: object
) -> None:
    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    schedule_path, _ = _write_schedule(autopilot, run_id=record_run_id)
    state_path, _ = _write_state(autopilot)

    _assert_skip_preserved(autopilot, calls, schedule_path, state_path, NOW)


@pytest.mark.parametrize(
    "state_kwargs",
    [
        pytest.param({"started_at": _MISSING}, id="state-started-missing"),
        pytest.param({"started_at": None}, id="state-started-null"),
        pytest.param({"started_at": ""}, id="state-started-empty"),
        pytest.param({"started_at": "not-a-time"}, id="state-started-invalid"),
        pytest.param({"started_at": "2026-12-29T20:00:10"}, id="state-started-naive"),
        pytest.param({"started_at": 1700000000}, id="state-started-int"),
        pytest.param({"collect_started_at": _MISSING}, id="collect-started-missing"),
        pytest.param({"collect_started_at": None}, id="collect-started-null"),
        pytest.param({"collect_started_at": "not-a-time"}, id="collect-started-invalid"),
        pytest.param({"collect_started_at": "2026-12-29T20:00:10"}, id="collect-started-naive"),
        pytest.param({"collect_started_at": 123}, id="collect-started-int"),
        pytest.param({"updated_at": _MISSING}, id="updated-missing"),
        pytest.param({"updated_at": None}, id="updated-null"),
        pytest.param({"updated_at": "not-a-time"}, id="updated-invalid"),
        pytest.param({"updated_at": "2026-12-29T20:00:10"}, id="updated-naive"),
        pytest.param({"updated_at": 123}, id="updated-int"),
    ],
)
def test_corrupt_or_missing_state_timestamps_are_not_recovered(
    tmp_path: Path, state_kwargs: dict
) -> None:
    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    schedule_path, _ = _write_schedule(autopilot)
    state_path, _ = _write_state(autopilot, **state_kwargs)

    _assert_skip_preserved(autopilot, calls, schedule_path, state_path, NOW)


@pytest.mark.parametrize(
    "attempted_at",
    [
        pytest.param(_MISSING, id="missing"),
        pytest.param(None, id="null"),
        pytest.param("", id="empty"),
        pytest.param("not-a-time", id="invalid"),
        pytest.param("2026-12-30T05:00:05", id="naive"),
        pytest.param(1767038405, id="int"),
    ],
)
def test_corrupt_or_missing_schedule_attempted_at_is_not_recovered(
    tmp_path: Path, attempted_at: object
) -> None:
    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    schedule_path, record = _write_schedule(autopilot)
    if attempted_at is _MISSING:
        record.pop("attempted_at", None)
    else:
        record["attempted_at"] = attempted_at
    schedule_path.write_text(
        json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    state_path, _ = _write_state(autopilot)

    _assert_skip_preserved(autopilot, calls, schedule_path, state_path, NOW)


@pytest.mark.parametrize(
    ("schedule_kwargs", "state_kwargs"),
    [
        pytest.param(
            {},
            {"started_at": "2026-12-29T19:59:59+00:00"},
            id="state-started-before-slot",
        ),
        pytest.param(
            {},
            {
                "collect_started_at": "2026-12-29T19:59:59+00:00",
                "updated_at": "2026-12-29T20:00:10+00:00",
            },
            id="collect-started-before-slot",
        ),
        pytest.param(
            {},
            {"updated_at": "2026-12-29T19:59:59+00:00"},
            id="updated-before-slot",
        ),
        pytest.param(
            {"attempted_at": "2026-12-30T04:59:59+09:00"},
            {},
            id="attempted-before-slot",
        ),
        pytest.param(
            {"attempted_at": "2026-12-30T05:00:15+09:00"},
            {},
            id="attempted-after-state-started",
        ),
        pytest.param(
            {},
            {
                "started_at": "2026-12-29T20:00:12+00:00",
                "collect_started_at": "2026-12-29T20:00:10+00:00",
                "updated_at": "2026-12-29T20:00:15+00:00",
            },
            id="state-started-after-collect-started",
        ),
        pytest.param(
            {},
            {
                "started_at": "2026-12-29T20:00:10+00:00",
                "collect_started_at": "2026-12-29T20:00:15+00:00",
                "updated_at": "2026-12-29T20:00:12+00:00",
            },
            id="collect-started-after-updated",
        ),
    ],
)
def test_out_of_order_or_out_of_cycle_timestamps_are_not_recovered(
    tmp_path: Path, schedule_kwargs: dict, state_kwargs: dict
) -> None:
    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    schedule_path, _ = _write_schedule(autopilot, **schedule_kwargs)
    state_path, _ = _write_state(autopilot, **state_kwargs)

    _assert_skip_preserved(autopilot, calls, schedule_path, state_path, NOW)


def test_lock_recheck_uses_injected_now_for_timestamp_bounds(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot, calls, _ = _autopilot_with_calls(tmp_path)
    schedule_path, original = _write_schedule(autopilot)
    _write_state(autopilot)
    original_acquire = autopilot._acquire_lock

    def racing_acquire():
        original_acquire()
        _write_state(
            autopilot,
            started_at="2026-12-30T07:00:00+09:00",
            collect_started_at="2026-12-30T07:00:00+09:00",
            updated_at="2026-12-30T07:00:00+09:00",
        )

    autopilot._acquire_lock = racing_acquire

    assert run_if_due(autopilot, NOW) == 0
    assert calls == []
    assert json.loads(schedule_path.read_text(encoding="utf-8")) == original
    assert autopilot._lock_file is None
