from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any


def _fake_run(autopilot: Any, worktree: Path, failed_dispatch: str) -> list[list[str]]:
    commands: list[list[str]] = []

    def run(command: Any, **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        argv = list(command)
        commands.append(argv)
        if argv[:3] == ["git", "worktree", "add"]:
            worktree.mkdir(parents=True, exist_ok=True)
        elif argv[:4] == ["git", "worktree", "remove", "--force"]:
            for child in sorted(worktree.rglob("*"), reverse=True):
                child.unlink() if child.is_file() else child.rmdir()
            worktree.rmdir()
        elif argv[1:3] == ["orchestration", "worker-show"]:
            dispatch = argv[argv.index("--dispatch") + 1]
            state = "failed" if dispatch == failed_dispatch else "succeeded"
            return subprocess.CompletedProcess(argv, 0, f'{{"result":{{"state":"{state}"}}}}', "")
        elif argv[1:3] == ["terminal", "show"] or argv[1:3] == ["terminal", "create"]:
            return subprocess.CompletedProcess(
                argv, 0, '{"ok":true,"result":{"terminal":{"handle":"term_retry"}}}', ""
            )
        elif len(argv) > 2 and argv[2] == "run-create":
            return subprocess.CompletedProcess(argv, 0, '{"run_id":"run-retry"}', "")
        elif any(str(item).endswith("orca_taskctl.py") for item in argv):
            capsule = Path(argv[argv.index("--capsule-dir") + 1]) / "task-new" / "capsule.yaml"
            capsule.parent.mkdir(parents=True, exist_ok=True)
            capsule.write_text("schema: ORCA_TASK_CAPSULE_V2\n", encoding="utf-8")
            return subprocess.CompletedProcess(argv, 0, '{"task_id":"task-new"}', "")
        elif len(argv) > 2 and argv[2] == "worker-start":
            return subprocess.CompletedProcess(argv, 0, '{"dispatch_id":"dispatch-new"}', "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    autopilot._run = run
    return commands


def test_failed_builder_dispatch_is_discarded_and_redispatched(tmp_path: Path, monkeypatch) -> None:
    from tests.test_judge_autopilot_20261205 import _autopilot

    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    autopilot = _autopilot(tmp_path)
    state = autopilot._new_state()
    autopilot._write_state(state)
    run_id = state["run_id"]
    worktree = autopilot.paths["work_dir"] / "worktrees" / run_id
    worktree.mkdir(parents=True)
    autopilot.context["selected_candidates"] = [{"normalized_phrase": "후보", "count": 2}]
    autopilot.context["run_id"] = run_id
    autopilot.context["builder"] = {
        "task_id": "task-old",
        "dispatch_id": "dispatch-old",
        "orchestration_run_id": "run-old",
        "branch": f"judge/autopilot/{run_id}",
        "worktree": str(worktree),
    }
    autopilot._git_output = lambda *args, **kwargs: (
        "main"
        if args[:2] == ("branch", "--show-current") and "cwd" not in kwargs
        else (f"judge/autopilot/{run_id}" if args[:2] == ("branch", "--show-current") else "")
    )
    commands = _fake_run(autopilot, worktree, "dispatch-old")

    autopilot._stage_build()

    released = [c for c in commands if c[1:3] == ["orchestration", "worker-release"]]
    assert released
    assert released[0][released[0].index("--dispatch") + 1] == "dispatch-old"
    assert any(c[:4] == ["git", "worktree", "remove", "--force"] for c in commands)
    assert any(c[:3] == ["git", "branch", "-D"] for c in commands)
    assert any(c[:3] == ["git", "worktree", "add"] for c in commands)
    assert autopilot.context["builder"]["dispatch_id"] == "dispatch-new"


def test_live_builder_dispatch_is_not_discarded(tmp_path: Path, monkeypatch) -> None:
    from tests.test_judge_autopilot_20261205 import _autopilot

    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    autopilot = _autopilot(tmp_path)
    state = autopilot._new_state()
    autopilot._write_state(state)
    run_id = state["run_id"]
    worktree = autopilot.paths["work_dir"] / "worktrees" / run_id
    worktree.mkdir(parents=True)
    autopilot.context["selected_candidates"] = [{"normalized_phrase": "후보", "count": 2}]
    autopilot.context["run_id"] = run_id
    autopilot.context["builder"] = {
        "task_id": "task-old",
        "dispatch_id": "dispatch-old",
        "orchestration_run_id": "run-old",
    }
    autopilot._git_output = lambda *args, **kwargs: (
        "main"
        if args[:2] == ("branch", "--show-current") and "cwd" not in kwargs
        else (f"judge/autopilot/{run_id}" if args[:2] == ("branch", "--show-current") else "")
    )
    commands = _fake_run(autopilot, worktree, "dispatch-none")

    autopilot._stage_build()

    assert not any(c[1:3] == ["orchestration", "worker-release"] for c in commands)
    assert not any(c[:4] == ["git", "worktree", "remove", "--force"] for c in commands)
    assert autopilot.context["builder"]["dispatch_id"] == "dispatch-old"


def test_builder_intent_forbids_committing_expect_file(tmp_path: Path) -> None:
    from scripts.judge_autopilot import Autopilot

    autopilot = Autopilot.__new__(Autopilot)
    autopilot.repo_root = tmp_path
    text = Autopilot._builder_intent(autopilot, [{"normalized_phrase": "x"}], tmp_path / "e.json")

    assert "커밋하지 않는다" in text
    assert "git add -f 금지" in text
