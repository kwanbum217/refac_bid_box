from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

ANCHOR_HANDLE = "term_anchor_20261206"
ENV_HANDLE = "term_env_20261206"


def _config(root: Path) -> dict:
    return {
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
        "builder": {
            "agent": "pi",
            "model": "openrouter/minimax/minimax-m3.1-flash",
            "effort": "high",
            "max_candidates": 3,
        },
        "timeouts": {"command": 30, "builder": 60},
        "deploy": {
            "health_url": "http://127.0.0.1:8000/api/v1/health/ready",
            "restart_command": ["docker", "compose", "restart", "app", "worker"],
            "reindex_command": ["uv", "run", "python", "scripts/sync_search_index.py"],
        },
        "notification": {"webhook_env": "JUDGE_AUTOPILOT_WEBHOOK_URL"},
    }


def _autopilot(root: Path) -> Any:
    from scripts.judge_autopilot import Autopilot

    config_path = root / "config.json"
    config_path.write_text(json.dumps(_config(root)), encoding="utf-8")
    return Autopilot(
        config_path=config_path,
        repo_root=root,
        runner=None,
        sleeper=lambda _: None,
        stop_before="gate",
    )


def _selected_payload() -> list[dict]:
    return [
        {
            "normalized_phrase": "조달청 일반용역 적격심사 세부기준",
            "verdict": "qualification",
            "count": 2,
        }
    ]


def _completed(cmd: list[str], stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")


class _Recorder:
    """orca·git 호출을 기록하고 정해진 JSON 을 돌려주는 가짜 runner."""

    def __init__(self, *, env_handle_alive: bool = False, worker_start_fails: bool = False) -> None:
        self.calls: list[list[str]] = []
        self.env_handle_alive = env_handle_alive
        self.worker_start_fails = worker_start_fails

    def __call__(self, command: Any, **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        cmd = [str(item) for item in command]
        self.calls.append(cmd)
        if cmd[0] == "git":
            if cmd[1:3] == ["branch", "--show-current"]:
                return _completed(cmd, "main\n")
            if cmd[1:3] == ["status", "--porcelain"]:
                return _completed(cmd, "")
            if cmd[1:3] == ["rev-parse", "HEAD"]:
                return _completed(cmd, "a" * 40 + "\n")
            return _completed(cmd, "")
        if cmd[1:3] == ["terminal", "show"]:
            if self.env_handle_alive:
                return _completed(
                    cmd,
                    json.dumps(
                        {
                            "ok": True,
                            "result": {"terminal": {"handle": ENV_HANDLE, "orphaned": False}},
                        }
                    ),
                )
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="terminal not found")
        if cmd[1:3] == ["terminal", "create"]:
            return _completed(
                cmd,
                json.dumps(
                    {
                        "ok": True,
                        "result": {"terminal": {"handle": ANCHOR_HANDLE, "orphaned": False}},
                    }
                ),
            )
        if cmd[1:3] == ["terminal", "close"]:
            return _completed(cmd, json.dumps({"ok": True}))
        if cmd[1:3] == ["orchestration", "run-create"]:
            return _completed(
                cmd,
                json.dumps({"ok": True, "result": {"run": {"id": "run_autopilot_20261206"}}}),
            )
        if cmd[1] == "run" and any(str(item).endswith("orca_taskctl.py") for item in cmd):
            if "--capsule-dir" in cmd:
                capsule = (
                    Path(cmd[cmd.index("--capsule-dir") + 1])
                    / "task_builder_20261206"
                    / "capsule.yaml"
                )
                capsule.parent.mkdir(parents=True, exist_ok=True)
                capsule.write_text("schema: ORCA_TASK_CAPSULE_V2\n", encoding="utf-8")
            return _completed(
                cmd,
                json.dumps({"task_id": "task_builder_20261206", "capsule": "capsule.yaml"}),
            )
        if cmd[1:3] == ["orchestration", "worker-start"]:
            if self.worker_start_fails:
                return subprocess.CompletedProcess(
                    cmd, 1, stdout="", stderr="no_active_sender_terminal"
                )
            return _completed(
                cmd, json.dumps({"ok": True, "result": {"dispatch_id": "ctx_builder"}})
            )
        if cmd[1:3] == ["orchestration", "worker-show"]:
            return _completed(cmd, json.dumps({"ok": True, "result": {"status": "completed"}}))
        if cmd[1:3] == ["orchestration", "worker-list"]:
            return _completed(cmd, json.dumps({"ok": True, "result": {"dispatches": []}}))
        if cmd[1:3] == ["orchestration", "task-update"]:
            return _completed(cmd, json.dumps({"ok": True}))
        if cmd[1] == "run" and any(str(item).endswith("judge_vote_dispatch.py") for item in cmd):
            return _completed(cmd, json.dumps({"run_id": "run_autopilot_20261206", "results": []}))
        if cmd[1] == "run" and any(str(item).endswith("orca_prepare_worktree.py") for item in cmd):
            return _completed(cmd, "")
        raise AssertionError(f"예상하지 못한 명령입니다: {cmd}")

    def commands(self, *path: str) -> list[list[str]]:
        return [cmd for cmd in self.calls if cmd[1 : 1 + len(path)] == list(path)]


def _flag(cmd: list[str], name: str) -> str | None:
    if name not in cmd:
        return None
    return cmd[cmd.index(name) + 1]


def _prepare_build(autopilot: Any, monkeypatch: Any) -> None:
    from scripts.judge_autopilot import STAGES

    # run() 은 상태 파일의 context 를 다시 읽는다. 후보는 상태에 넣어 둔다.
    state = autopilot._new_state()
    state["context"] = {"selected_candidates": _selected_payload()}
    autopilot._write_state(state)
    for stage in STAGES:
        if stage == "build":
            continue
        monkeypatch.setattr(autopilot, f"_stage_{stage}", lambda: None)


def test_runner_creates_anchor_terminal_and_passes_sender_to_every_orca_call(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    root = tmp_path / "repo"
    root.mkdir(parents=True)
    autopilot = _autopilot(root)
    _prepare_build(autopilot, monkeypatch)
    recorder = _Recorder()
    autopilot._runner = recorder

    state = autopilot.run()

    assert state["status"] == "paused"
    created = recorder.commands("terminal", "create")
    assert len(created) == 1, "sender 가 없으면 앵커 터미널을 한 번 만든다"
    run_creates = recorder.commands("orchestration", "run-create")
    assert len(run_creates) == 1
    assert _flag(run_creates[0], "--from") == ANCHOR_HANDLE
    task_creates = [
        cmd for cmd in recorder.calls if any(str(item).endswith("orca_taskctl.py") for item in cmd)
    ]
    assert len(task_creates) == 1
    assert _flag(task_creates[0], "--from") == ANCHOR_HANDLE
    assert _flag(task_creates[0], "--run-id") == "run_autopilot_20261206"
    worker_starts = recorder.commands("orchestration", "worker-start")
    assert len(worker_starts) == 1
    assert _flag(worker_starts[0], "--from") == ANCHOR_HANDLE
    assert _flag(worker_starts[0], "--run") == "run_autopilot_20261206"
    closed = recorder.commands("terminal", "close")
    assert len(closed) == 1, "실행이 끝나면 직접 만든 앵커 터미널을 닫는다"
    assert _flag(closed[0], "--terminal") == ANCHOR_HANDLE
    assert autopilot.context["orca_sender"]["handle"] == ANCHOR_HANDLE
    assert autopilot.context["orca_run_id"] == "run_autopilot_20261206"


def test_anchor_terminal_closes_when_build_stage_fails(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    root = tmp_path / "repo"
    root.mkdir(parents=True)
    autopilot = _autopilot(root)
    _prepare_build(autopilot, monkeypatch)
    recorder = _Recorder(worker_start_fails=True)
    autopilot._runner = recorder

    state = autopilot.run()

    assert state["status"] == "failed"
    assert state["stages"]["build"]["status"] == "failed"
    closed = recorder.commands("terminal", "close")
    assert len(closed) == 1
    assert _flag(closed[0], "--terminal") == ANCHOR_HANDLE


def test_live_env_sender_is_reused_without_creating_or_closing_terminal(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", ENV_HANDLE)
    root = tmp_path / "repo"
    root.mkdir(parents=True)
    autopilot = _autopilot(root)
    _prepare_build(autopilot, monkeypatch)
    recorder = _Recorder(env_handle_alive=True)
    autopilot._runner = recorder

    state = autopilot.run()

    assert state["status"] == "paused"
    assert recorder.commands("terminal", "create") == []
    assert recorder.commands("terminal", "close") == []
    run_creates = recorder.commands("orchestration", "run-create")
    assert _flag(run_creates[0], "--from") == ENV_HANDLE
    task_creates = [
        cmd for cmd in recorder.calls if any(str(item).endswith("orca_taskctl.py") for item in cmd)
    ]
    assert _flag(task_creates[0], "--from") == ENV_HANDLE
    worker_starts = recorder.commands("orchestration", "worker-start")
    assert _flag(worker_starts[0], "--from") == ENV_HANDLE


def test_stale_env_sender_is_replaced_by_anchor_terminal(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_closed_20261206")
    root = tmp_path / "repo"
    root.mkdir(parents=True)
    autopilot = _autopilot(root)
    _prepare_build(autopilot, monkeypatch)
    recorder = _Recorder(env_handle_alive=False)
    autopilot._runner = recorder

    autopilot.run()

    assert len(recorder.commands("terminal", "create")) == 1
    run_creates = recorder.commands("orchestration", "run-create")
    assert _flag(run_creates[0], "--from") == ANCHOR_HANDLE
    closed = recorder.commands("terminal", "close")
    assert _flag(closed[0], "--terminal") == ANCHOR_HANDLE


def test_gold_vote_stage_passes_run_id_and_sender_to_dispatch(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    root = tmp_path / "repo"
    root.mkdir(parents=True)
    autopilot = _autopilot(root)
    autopilot.context["gold"] = {"batch_dir": str(root / "data/judge_autopilot/gold_batch")}
    recorder = _Recorder()
    autopilot._runner = recorder

    autopilot._stage_gold_vote()

    dispatches = [
        cmd
        for cmd in recorder.calls
        if any(str(item).endswith("judge_vote_dispatch.py") for item in cmd)
    ]
    assert len(dispatches) == 1
    assert _flag(dispatches[0], "--from") == ANCHOR_HANDLE
    assert _flag(dispatches[0], "--run-id") == "run_autopilot_20261206"


def test_sender_env_is_forwarded_to_child_processes(
    monkeypatch: Any,
) -> None:
    from scripts.judge_autopilot import sanitize_environment

    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", ENV_HANDLE)

    assert sanitize_environment()["ORCA_TERMINAL_HANDLE"] == ENV_HANDLE


def test_python_syntax_of_touched_scripts() -> None:
    root = Path(__file__).parents[1]
    for relative in ("scripts/judge_autopilot.py", "scripts/judge_vote_dispatch.py"):
        source = (root / relative).read_text(encoding="utf-8")
        compile(source, relative, "exec")
    assert sys.version_info >= (3, 11)
