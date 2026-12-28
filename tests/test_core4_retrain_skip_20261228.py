"""코어4 하한율 모델 정기 재학습 스위치 시험.

새 설정은 기본값이 꺼짐이며, 꺼져 있으면 예약 작업이 선점 획득·엔진 실행·알림
없이 disabled 로 끝납니다. 새 심볼은 시험 함수 안에서 조회하고, 기준 코드에서는
단언 실패로 떨어지게 둡니다.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _patch_schedule_recording(monkeypatch):
    from src.tasks import worker

    records: list[tuple[str, object, bool]] = []

    def record(schedule_name, outcome, success):
        records.append((schedule_name, outcome, success))

    monkeypatch.setattr(worker, "start_schedule_run_marker", lambda *a, **k: None)
    monkeypatch.setattr(worker, "clear_schedule_run_marker", lambda *a, **k: None)
    monkeypatch.setattr(worker, "record_schedule_result", record)
    return records


def _patch_task_dependencies(monkeypatch, *, engine_result=None):
    from src.tasks import scheduled_tasks, worker

    calls = {
        "claim": 0,
        "conflict": 0,
        "guard": 0,
        "engine": 0,
        "notify": 0,
        "failure_notify": 0,
        "release": 0,
    }

    @asynccontextmanager
    async def fake_guard(task_name):
        assert task_name == "core4_floor_retrain_task"
        calls["guard"] += 1
        yield

    def fake_claim():
        calls["claim"] += 1
        return scheduled_tasks.ScheduleClaimResult(
            status=scheduled_tasks.ScheduleClaimStatus.ACQUIRED,
            key=scheduled_tasks.CORE4_FLOOR_RETRAIN_CLAIM_KEY,
            owner="core4_floor_retrain",
            ttl=scheduled_tasks.CORE4_FLOOR_RETRAIN_CLAIM_TTL_SECONDS,
            token="test-token",
        )

    def fake_conflict():
        calls["conflict"] += 1
        return False

    def fake_engine():
        calls["engine"] += 1
        return dict(engine_result or {"status": "fresh"})

    async def fake_notify(result):
        calls["notify"] += 1

    async def fake_failure_notify(*args, **kwargs):
        calls["failure_notify"] += 1

    def fake_release(key=None, token=None, **kwargs):
        calls["release"] += 1
        assert key == scheduled_tasks.CORE4_FLOOR_RETRAIN_CLAIM_KEY
        assert token == "test-token"  # noqa: S105
        return True

    monkeypatch.setattr(worker, "heavy_task_guard", fake_guard)
    monkeypatch.setattr(scheduled_tasks, "_acquire_core4_floor_retrain_claim", fake_claim)
    monkeypatch.setattr(scheduled_tasks, "_core4_floor_conflicting_claim_held", fake_conflict)
    monkeypatch.setattr(scheduled_tasks, "_run_core4_floor_retrain_engine", fake_engine)
    monkeypatch.setattr(scheduled_tasks, "_notify_core4_floor_retrain_result", fake_notify)
    monkeypatch.setattr(scheduled_tasks, "notify_task_failure", fake_failure_notify)
    monkeypatch.setattr(scheduled_tasks, "release_schedule_claim", fake_release)
    return calls


def test_retrain_skip_flag_defaults_off():
    from src.app.core import config as app_config

    assert getattr(app_config, "ML_CORE4_FLOOR_RETRAIN_ENABLED", None) is False


def test_retrain_skip_flag_reads_absent_false_true_env(monkeypatch):
    from src.app.core import config as app_config

    flag_cls = getattr(app_config, "_Core4FloorRetrainFlag", None)
    assert flag_cls is not None, "코어4 정기 재학습 스위치 설정 클래스가 없습니다"

    monkeypatch.delenv("ML_CORE4_FLOOR_RETRAIN_ENABLED", raising=False)
    assert flag_cls(_env_file=None).ML_CORE4_FLOOR_RETRAIN_ENABLED is False

    monkeypatch.setenv("ML_CORE4_FLOOR_RETRAIN_ENABLED", "false")
    assert flag_cls(_env_file=None).ML_CORE4_FLOOR_RETRAIN_ENABLED is False

    monkeypatch.setenv("ML_CORE4_FLOOR_RETRAIN_ENABLED", "true")
    assert flag_cls(_env_file=None).ML_CORE4_FLOOR_RETRAIN_ENABLED is True


async def test_default_retrain_task_skips_before_claim_engine_and_notify(monkeypatch):
    from src.app.core import config as app_config
    from src.tasks import scheduled_tasks

    assert getattr(app_config, "ML_CORE4_FLOOR_RETRAIN_ENABLED", None) is False
    # 서빙 스위치가 켜져 있어도 정기 재학습 스위치 기본값이 꺼져 있으면 작업 전체를 건너뜁니다.
    monkeypatch.setattr(app_config, "ML_CORE4_FLOOR_MODEL_ENABLED", True)
    records = _patch_schedule_recording(monkeypatch)
    calls = _patch_task_dependencies(monkeypatch)

    result = await scheduled_tasks.core4_floor_retrain_task({})

    assert result == {
        "status": "disabled",
        "reason": "ML_CORE4_FLOOR_RETRAIN_ENABLED=false",
    }
    assert calls == {
        "claim": 0,
        "conflict": 0,
        "guard": 0,
        "engine": 0,
        "notify": 0,
        "failure_notify": 0,
        "release": 0,
    }
    assert records == [("core4_floor_retrain", result, True)]


async def test_enabled_retrain_task_runs_engine_once(monkeypatch):
    from src.app.core import config as app_config
    from src.tasks import scheduled_tasks

    assert hasattr(app_config, "ML_CORE4_FLOOR_RETRAIN_ENABLED"), (
        "코어4 정기 재학습 스위치 설정이 없습니다"
    )
    monkeypatch.setattr(app_config, "ML_CORE4_FLOOR_MODEL_ENABLED", True)
    monkeypatch.setattr(app_config, "ML_CORE4_FLOOR_RETRAIN_ENABLED", True)
    records = _patch_schedule_recording(monkeypatch)
    calls = _patch_task_dependencies(monkeypatch, engine_result={"status": "fresh"})

    result = await scheduled_tasks.core4_floor_retrain_task({})

    assert result == {"status": "fresh"}
    assert calls == {
        "claim": 1,
        "conflict": 1,
        "guard": 1,
        "engine": 1,
        "notify": 1,
        "failure_notify": 0,
        "release": 1,
    }
    assert records == [("core4_floor_retrain", result, True)]


def test_retrain_skip_switch_documented_in_env_example_and_ops_docs():
    env_lines = [
        line.strip()
        for line in (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    ]
    assert "# ML_CORE4_FLOOR_RETRAIN_ENABLED=false" in env_lines
    assert "ML_CORE4_FLOOR_RETRAIN_ENABLED=false" not in env_lines

    env_doc = (PROJECT_ROOT / "docs" / "ops" / "environment_variables.md").read_text(
        encoding="utf-8"
    )
    assert "ML_CORE4_FLOOR_RETRAIN_ENABLED" in env_doc

    retrain_doc = (PROJECT_ROOT / "docs" / "ops" / "core4_floor_retrain_20261223.md").read_text(
        encoding="utf-8"
    )
    assert "ML_CORE4_FLOOR_RETRAIN_ENABLED" in retrain_doc
