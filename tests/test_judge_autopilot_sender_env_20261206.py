from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

ANCHOR_HANDLE = "term_anchor_env_20261206"


def _write_config(root: Path) -> Path:
    config = {
        "domain": "method_reclass",
        "paths": {
            "state": "data/judge_autopilot/state.json",
            "lock": "data/judge_autopilot/autopilot.lock",
            "work_dir": "data/judge_autopilot/work",
            "candidates": "data/judge_autopilot/rule_candidates.json",
            "attempted": "data/judge_autopilot/attempted.json",
            "gold_batch": "data/judge_autopilot/gold_batch",
            "gold_store": "data/judge_gold",
            "judge_results": "data/judge_autopilot/rule_judge_results.json",
            "gold_results": "data/judge_autopilot/gold_results.json",
            "expect": "data/judge_autopilot/expect.json",
        },
        "builder": {"agent": "pi", "model": "m", "effort": "high", "max_candidates": 3},
        "timeouts": {"command": 30, "builder": 60},
        "deploy": {
            "health_url": "http://127.0.0.1:8000/api/v1/health/ready",
            "restart_command": ["docker", "compose", "restart", "app", "worker"],
            "reindex_command": ["uv", "run", "python", "scripts/sync_search_index.py"],
        },
        "notification": {"webhook_env": "JUDGE_AUTOPILOT_WEBHOOK_URL"},
    }
    path = root / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def test_child_process_env_carries_anchor_sender(tmp_path: Path, monkeypatch: Any) -> None:
    from scripts.judge_autopilot import Autopilot

    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    envs: list[dict[str, str]] = []

    def runner(cmd: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        envs.append(dict(kwargs.get("env") or {}))
        return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

    autopilot = Autopilot(
        config_path=_write_config(tmp_path),
        repo_root=tmp_path,
        runner=runner,
        sleeper=lambda _: None,
    )
    autopilot.context["orca_sender"] = {"handle": ANCHOR_HANDLE, "created": True}

    autopilot._run(["uv", "run", "python", "scripts/judge_vote_dispatch.py"], check=False)

    assert envs[-1].get("ORCA_TERMINAL_HANDLE") == ANCHOR_HANDLE


def test_child_process_env_has_no_sender_before_it_is_resolved(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from scripts.judge_autopilot import Autopilot

    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    envs: list[dict[str, str]] = []

    def runner(cmd: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        envs.append(dict(kwargs.get("env") or {}))
        return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

    autopilot = Autopilot(
        config_path=_write_config(tmp_path),
        repo_root=tmp_path,
        runner=runner,
        sleeper=lambda _: None,
    )

    autopilot._run(["git", "status"], check=False)

    assert "ORCA_TERMINAL_HANDLE" not in envs[-1]


def _vote_fixture(root: Path) -> tuple[Path, Path]:
    from tests.test_judge_vote_dispatch_20261205 import _write_config as write_voters
    from tests.test_judge_vote_dispatch_20261205 import _write_request

    batch_dir = root / "data" / "judge" / "batch"
    batch_dir.mkdir(parents=True)
    _write_request(batch_dir)
    config_path = write_voters(root / "config" / "judge_voters.json")
    return batch_dir, config_path


def test_vote_task_update_passes_sender(tmp_path: Path) -> None:
    from scripts.judge_vote_dispatch import dispatch_batch

    batch_dir, config_path = _vote_fixture(tmp_path)
    calls: list[list[str]] = []

    def runner(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(list(cmd))
        if cmd[1:3] == ["orchestration", "task-update"]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="stop")
        return subprocess.CompletedProcess(
            cmd, 0, stdout=json.dumps({"task_id": "task_vote"}), stderr=""
        )

    dispatch_batch(
        batch_dir=batch_dir,
        config_path=config_path,
        run_id="run_env",
        cwd=tmp_path,
        command_runner=runner,
        sender=ANCHOR_HANDLE,
    )

    updates = [cmd for cmd in calls if cmd[1:3] == ["orchestration", "task-update"]]
    assert updates
    for command in updates:
        assert command[command.index("--from") + 1] == ANCHOR_HANDLE


def test_vote_main_exports_sender_to_environment(tmp_path: Path, monkeypatch: Any) -> None:
    from scripts import judge_vote_dispatch

    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    batch_dir, config_path = _vote_fixture(tmp_path)
    seen: list[str | None] = []

    def fake_dispatch_batch(**_kwargs: Any) -> list[Any]:
        seen.append(os.environ.get("ORCA_TERMINAL_HANDLE"))
        return []

    monkeypatch.setattr(judge_vote_dispatch, "dispatch_batch", fake_dispatch_batch)

    judge_vote_dispatch.main(
        [
            str(batch_dir),
            "--config",
            str(config_path),
            "--run-id",
            "run_env",
            "--from",
            ANCHOR_HANDLE,
        ],
        cwd=tmp_path,
    )

    assert seen == [ANCHOR_HANDLE]


def test_vote_wait_checks_sender_mailbox_not_worker_terminal(tmp_path: Path) -> None:
    from scripts.judge_vote_dispatch import dispatch_batch

    batch_dir, config_path = _vote_fixture(tmp_path)
    calls: list[list[str]] = []

    def runner(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(list(cmd))
        if cmd[1:3] == ["orchestration", "worker-start"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"dispatch_id": "ctx_vote"}), stderr=""
            )
        if cmd[1:3] == ["orchestration", "check"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="timed out", stderr="")
        return subprocess.CompletedProcess(
            cmd, 0, stdout=json.dumps({"task_id": "task_vote"}), stderr=""
        )

    dispatch_batch(
        batch_dir=batch_dir,
        config_path=config_path,
        run_id="run_env",
        cwd=tmp_path,
        command_runner=runner,
        sender=ANCHOR_HANDLE,
    )

    checks = [cmd for cmd in calls if cmd[1:3] == ["orchestration", "check"]]
    assert checks
    for command in checks:
        assert command[command.index("--terminal") + 1] == ANCHOR_HANDLE
        assert command[command.index("--run") + 1] == "run_env"


def test_opencode_free_voter_has_no_effort() -> None:
    from scripts.judge_vote_dispatch import load_voter_config

    root = Path(__file__).parents[1]
    voters, _timeout = load_voter_config(root / "config" / "judge_voters.json")
    free_voters = [v for v in voters if v.agent == "opencode" and v.model.endswith("-free")]
    assert free_voters
    assert all(v.effort is None for v in free_voters)
