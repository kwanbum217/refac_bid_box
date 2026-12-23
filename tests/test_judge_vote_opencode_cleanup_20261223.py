"""투표가 켠 opencode 상주 서버만 투표 뒤에 꺼지는지 확인합니다."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest


class _Opencode:
    def __init__(self, state: str, *, status_code: int = 0, stop_code: int = 0) -> None:
        self.state = state
        self.status_code = status_code
        self.stop_code = stop_code
        self.calls: list[list[str]] = []

    def __call__(self, cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(cmd)
        assert cmd[:2] == ["opencode", "service"]
        if cmd[2] == "status":
            return subprocess.CompletedProcess(cmd, self.status_code, f"{self.state}\n", "")
        if self.stop_code == 0:
            self.state = "stopped"
        return subprocess.CompletedProcess(cmd, self.stop_code, "", "stop failed")

    @property
    def stops(self) -> int:
        return self.calls.count(["opencode", "service", "stop"])


def _voters(agent: str) -> list[Any]:
    from scripts.judge_vote_dispatch import VoterConfig

    return [VoterConfig(name="v", model="m", agent=agent, family="f")]


def _scope(runner: _Opencode, agent: str = "opencode") -> Any:
    from scripts.judge_vote_dispatch import opencode_service_scope

    return opencode_service_scope(_voters(agent), command_runner=runner, cwd=Path("."))


def test_service_started_by_vote_is_stopped() -> None:
    runner = _Opencode("stopped")
    with _scope(runner):
        runner.state = "running"
    assert runner.stops == 1


def test_service_is_stopped_even_when_vote_raises() -> None:
    runner = _Opencode("stopped")

    def _start_and_interrupt() -> None:
        runner.state = "running"
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt), _scope(runner):
        _start_and_interrupt()
    assert runner.stops == 1


def test_service_already_running_is_left_alone() -> None:
    runner = _Opencode("http://127.0.0.1:4096")
    with _scope(runner):
        pass
    assert runner.stops == 0


def test_unknown_state_is_left_alone() -> None:
    runner = _Opencode("stopped", status_code=127)
    with _scope(runner):
        runner.state = "running"
    assert runner.stops == 0


def test_unknown_state_after_vote_is_left_alone() -> None:
    runner = _Opencode("stopped")

    def _start_and_break_status() -> None:
        runner.state = "running"
        runner.status_code = 127

    with _scope(runner):
        _start_and_break_status()
    assert runner.stops == 0


def test_other_agents_do_not_touch_opencode() -> None:
    runner = _Opencode("stopped")
    with _scope(runner, agent="pi"):
        pass
    assert runner.calls == []


def test_stop_failure_is_reported_without_failing_vote(capsys: Any) -> None:
    runner = _Opencode("stopped", stop_code=1)
    with _scope(runner):
        runner.state = "running"
    assert "opencode 서버 종료 실패" in capsys.readouterr().err


def test_main_wraps_votes_in_service_scope(tmp_path: Path, monkeypatch: Any) -> None:
    import scripts.judge_vote_dispatch as module
    from tests.test_judge_vote_dispatch_20261205 import _write_config, _write_request

    batch = tmp_path / "batch"
    batch.mkdir()
    _write_request(batch)
    config = _write_config(
        tmp_path / "voters.json",
        [
            {
                "name": "opencode-x",
                "model": "opencode/x-free",
                "agent": "opencode",
                "family": "x",
                "enabled": True,
            }
        ],
    )
    runner = _Opencode("stopped")

    def _vote(**_kwargs: Any) -> list[Any]:
        runner.state = "running"
        return []

    monkeypatch.setattr(module, "dispatch_batch", _vote)
    module.main(
        [str(batch), "--config", str(config), "--run-id", "run_x", "--from", "term_x"],
        command_runner=runner,
        cwd=tmp_path,
    )
    assert runner.stops == 1


def test_operational_opencode_voters_worker_start_matches_config(tmp_path: Path) -> None:
    from scripts.judge_vote_dispatch import dispatch_batch, load_voter_config
    from tests.test_judge_vote_dispatch_20261205 import _write_request

    root = Path(__file__).resolve().parents[1]
    source_config = root / "config" / "judge_voters.json"
    voters, _ = load_voter_config(source_config)
    opencode_voters = [voter for voter in voters if voter.agent == "opencode"]
    assert opencode_voters
    assert len({voter.model for voter in opencode_voters}) == len(opencode_voters)
    assert all(voter.effort is None for voter in opencode_voters)

    cwd = tmp_path / "repo"
    batch_dir = cwd / "data" / "judge" / "batch"
    batch_dir.mkdir(parents=True)
    _write_request(batch_dir)
    config_path = cwd / "config" / "judge_voters.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(source_config.read_text(encoding="utf-8"), encoding="utf-8")
    calls: list[list[str]] = []

    def _voter_for_task(task_id: str) -> Any:
        return next(
            voter for voter in voters if task_id.startswith(f"task_judge_vote_{voter.name}_")
        )

    def runner(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if cmd[1:3] == ["orchestration", "worker-start"]:
            voter = _voter_for_task(cmd[cmd.index("--task") + 1])
            votes = [
                {
                    "model": voter.name,
                    "family": voter.family,
                    "code": "qualification",
                    "candidate_index": 1,
                    "quote": "납품 기한은 계약 체결 후 30일 이내",
                    "created_at": "2026-12-05T00:00:00+00:00",
                    "request_key": "method_reclass:R25BK0001",
                }
            ]
            (batch_dir / f"votes_{voter.name}.json").write_text(
                json.dumps(votes, ensure_ascii=False),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"dispatch_id": f"ctx_{voter.name}"}), stderr=""
            )
        if cmd[1:3] == ["orchestration", "check"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"messages": [{"type": "worker_done"}]}), stderr=""
            )
        if any(str(part).endswith("orca_taskctl.py") for part in cmd):
            task_id = cmd[cmd.index("--task-id") + 1]
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"task_id": task_id}), stderr=""
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

    results = dispatch_batch(
        batch_dir=batch_dir,
        config_path=config_path,
        run_id="run_vote_opencode",
        cwd=cwd,
        command_runner=runner,
    )

    assert all(result.status == "completed" for result in results)
    starts = [cmd for cmd in calls if cmd[1:3] == ["orchestration", "worker-start"]]
    for voter in opencode_voters:
        matches = [
            cmd
            for cmd in starts
            if cmd[cmd.index("--task") + 1].startswith(f"task_judge_vote_{voter.name}_")
        ]
        assert len(matches) == 1
        start = matches[0]
        assert start[start.index("--agent") + 1] == voter.agent
        assert start[start.index("--model") + 1] == voter.model
        assert "--effort" not in start
