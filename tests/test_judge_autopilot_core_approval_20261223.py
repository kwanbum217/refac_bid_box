from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_judge_autopilot_orca_sender_20261206 import _config, _prepare_build, _Recorder


def _prepared(tmp_path: Path, monkeypatch: Any, approved: str | None) -> tuple[Any, _Recorder, str]:
    from scripts.judge_autopilot import Autopilot

    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    root = tmp_path / "repo"
    root.mkdir()
    config = root / "config.json"
    config.write_text(json.dumps(_config(root)), encoding="utf-8")
    autopilot = Autopilot(
        config_path=config, repo_root=root, sleeper=lambda _: None, stop_before="gate"
    )
    _prepare_build(autopilot, monkeypatch)
    state = autopilot._read_state()
    assert state is not None
    run_id = str(state["run_id"])
    if approved is not None:
        autopilot.approved_core_run = run_id if approved == "current" else approved
    recorder = _Recorder()
    autopilot._runner = recorder
    return autopilot, recorder, run_id


def _task_create(recorder: _Recorder) -> list[str]:
    creates = [
        cmd for cmd in recorder.calls if any(item.endswith("orca_taskctl.py") for item in cmd)
    ]
    assert len(creates) == 1
    return creates[0]


def test_unapproved_run_never_passes_allow_core(tmp_path: Path, monkeypatch: Any) -> None:
    autopilot, recorder, _ = _prepared(tmp_path, monkeypatch, None)

    state = autopilot.run()

    assert state["status"] == "paused"
    assert "--allow-core" not in _task_create(recorder)
    assert "core_approval" not in state["context"]


def test_approved_run_passes_allow_core_and_records_it(tmp_path: Path, monkeypatch: Any) -> None:
    autopilot, recorder, run_id = _prepared(tmp_path, monkeypatch, "current")

    state = autopilot.run()

    assert state["status"] == "paused"
    assert _task_create(recorder).count("--allow-core") == 1
    assert state["context"]["core_approval"]["run_id"] == run_id


@pytest.mark.parametrize("approved", ["judge-other-run", ""])
def test_approval_for_another_run_is_rejected_before_any_command(
    tmp_path: Path, monkeypatch: Any, approved: str
) -> None:
    from scripts.judge_autopilot import AutopilotError

    autopilot, recorder, _ = _prepared(tmp_path, monkeypatch, approved)
    before = autopilot.paths["state"].read_bytes()

    with pytest.raises(AutopilotError, match="승인한 실행과 현재 실행이 다릅니다"):
        autopilot.run()

    assert recorder.calls == []
    assert autopilot.paths["state"].read_bytes() == before


def test_approval_does_not_carry_over_after_run_is_done(tmp_path: Path, monkeypatch: Any) -> None:
    from scripts.judge_autopilot import AutopilotError

    autopilot, recorder, _ = _prepared(tmp_path, monkeypatch, "current")
    state = autopilot._read_state()
    state["status"] = "done"
    autopilot._write_state(state)

    with pytest.raises(AutopilotError, match="승인한 실행과 현재 실행이 다릅니다"):
        autopilot.run()

    assert recorder.calls == []


def test_scheduled_run_rejects_core_approval(monkeypatch: Any, capsys: Any) -> None:
    import scripts.judge_autopilot as module

    def _fail(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("무인 실행이 시작되면 안 된다")

    monkeypatch.setattr(module, "Autopilot", _fail)
    monkeypatch.setattr(module, "run_if_due", _fail)

    assert module.main(["--if-due", "--approve-core-run", "judge-x"]) == 1
    assert "--approve-core-run" in capsys.readouterr().err
