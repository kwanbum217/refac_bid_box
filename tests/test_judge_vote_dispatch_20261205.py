from __future__ import annotations

import json
import subprocess
from pathlib import Path


def _request_payload() -> dict:
    return {
        "schema": "JUDGE_CONSENSUS_REQUEST_V1",
        "version": "1.0.0",
        "response_format": {
            "model": "<model name>",
            "family": "<model family>",
            "code": "<allowed code>",
            "candidate_index": "<1..N>",
            "quote": "<exact excerpt from selected candidate>",
            "created_at": "<ISO 8601 timestamp>",
            "request_key": "<request key>",
        },
        "requests": [
            {
                "domain": "method_reclass",
                "key": "R25BK0001",
                "request_key": "method_reclass:R25BK0001",
                "rule_version": "r14-20261204",
                "rule_verdict": "undetermined",
                "allowed_codes": ["qualification", "not_qualification", "undetermined"],
                "candidates": [
                    {
                        "index": 1,
                        "text": "납품 기한은 계약 체결 후 30일 이내로 한다.",
                        "location": {"file_name": "공고.pdf", "paragraph": 4},
                        "rule_ids": ["R14-1"],
                        "score": 90,
                    }
                ],
            }
        ],
    }


def _write_request(batch_dir: Path) -> Path:
    request_path = batch_dir / "request.json"
    request_path.write_text(json.dumps(_request_payload(), ensure_ascii=False), encoding="utf-8")
    return request_path


def _write_config(path: Path, models: list[dict] | None = None) -> Path:
    payload = {
        "schema": "JUDGE_VOTERS_V1",
        "models": models
        or [
            {
                "name": "claude-sonnet-4-6",
                "model": "claude-sonnet-4-6",
                "agent": "claude",
                "family": "anthropic",
                "enabled": True,
            },
            {
                "name": "gemini-3.8-flash-high",
                "model": "gemini-3.8-flash-high",
                "agent": "antigravity",
                "family": "google",
                "enabled": True,
            },
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def test_load_voter_config_rejects_unsafe_model_name(tmp_path: Path) -> None:
    import pytest

    from scripts.judge_vote_dispatch import load_voter_config

    config_path = _write_config(
        tmp_path / "config.json",
        [{"model": "../escape", "agent": "claude", "family": "anthropic"}],
    )

    with pytest.raises(ValueError, match="model"):
        load_voter_config(config_path)


def test_default_voter_config_uses_pi_nemotron() -> None:
    from scripts.judge_vote_dispatch import load_voter_config

    voters, _ = load_voter_config(Path("config/judge_voters.json"))
    pi_nemotron = next(voter for voter in voters if voter.name == "pi-nemotron")

    assert pi_nemotron.family == "nvidia"
    assert pi_nemotron.agent == "pi"
    assert pi_nemotron.model == "openrouter/nvidia/nemotron-3-ultra-550b-a55b:free"
    assert pi_nemotron.effort == "xhigh"
    assert not any("minimax" in voter.name or "minimax" in voter.model for voter in voters)


def test_validate_consensus_request_checks_required_fields(tmp_path: Path) -> None:
    import pytest

    from scripts.judge_vote_dispatch import validate_consensus_request

    request_path = tmp_path / "request.json"
    request_path.write_text(
        json.dumps(
            {
                "schema": "JUDGE_CONSENSUS_REQUEST_V1",
                "response_format": {
                    "model": "<model>",
                    "family": "<family>",
                    "code": "<code>",
                    "candidate_index": "<index>",
                    "quote": "<quote>",
                    "created_at": "<timestamp>",
                    "request_key": "<request key>",
                },
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="requests"):
        validate_consensus_request(request_path)


def test_validate_consensus_request_requires_request_key(tmp_path: Path) -> None:
    import pytest

    from scripts.judge_vote_dispatch import validate_consensus_request

    payload = _request_payload()
    del payload["requests"][0]["request_key"]
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(ValueError, match="request_key"):
        validate_consensus_request(request_path)


def test_worker_intent_limits_write_scope_to_vote_file(tmp_path: Path) -> None:
    from scripts.judge_vote_dispatch import VoterConfig, build_worker_intent

    voter = VoterConfig(
        name="gemini-3.8-flash-high",
        model="gemini-3.8-flash-high",
        agent="antigravity",
        family="google",
    )
    intent = build_worker_intent(
        voter,
        request_rel="data/judge/batch/request.json",
        votes_rel="data/judge/batch/votes_gemini-3.8-flash-high.json",
    )

    assert intent["scope"] == ["data/judge/batch/votes_gemini-3.8-flash-high.json"]
    assert intent["required_write_files"] == intent["scope"]
    assert "data/judge/batch/request.json" in intent["read_scope"]
    assert "gemini-3.8-flash-high" in intent["objective"]
    assert "google" in intent["objective"]
    assert "request_key" in intent["objective"]
    assert "8자 이상" in intent["objective"]


def test_dispatch_batch_starts_one_worker_per_model_and_releases_each(tmp_path: Path) -> None:
    from scripts.judge_vote_dispatch import dispatch_batch

    cwd = tmp_path / "repo"
    batch_dir = cwd / "data" / "judge" / "batch"
    batch_dir.mkdir(parents=True)
    _write_request(batch_dir)
    config_path = _write_config(cwd / "config" / "judge_voters.json")
    calls: list[list[str]] = []
    task_counter = 0

    def runner(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        nonlocal task_counter
        calls.append(cmd)
        if cmd[1:3] == ["orchestration", "worker-start"]:
            model = cmd[cmd.index("--model") + 1]
            task_counter += 1
            family = "anthropic" if model == "claude-sonnet-4-6" else "google"
            votes_path = batch_dir / f"votes_{model}.json"
            votes_path.write_text(
                json.dumps(
                    [
                        {
                            "model": model,
                            "family": family,
                            "code": "qualification",
                            "candidate_index": 1,
                            "quote": "납품 기한은 계약 체결 후 30일 이내",
                            "created_at": "2026-12-05T00:00:00+00:00",
                            "request_key": "method_reclass:R25BK0001",
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"dispatch_id": f"ctx_{task_counter}"}), stderr=""
            )
        if cmd[1:3] == ["orchestration", "check"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"messages": [{"type": "worker_done"}]}), stderr=""
            )
        if cmd[1:3] == ["orchestration", "worker-release"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")
        return subprocess.CompletedProcess(
            cmd, 0, stdout=json.dumps({"task_id": f"task_{task_counter}"}), stderr=""
        )

    results = dispatch_batch(
        batch_dir=batch_dir,
        config_path=config_path,
        run_id="run_vote_test",
        cwd=cwd,
        command_runner=runner,
    )

    assert [result.status for result in results] == ["completed", "completed"]
    starts = [cmd for cmd in calls if cmd[1:3] == ["orchestration", "worker-start"]]
    releases = [cmd for cmd in calls if cmd[1:3] == ["orchestration", "worker-release"]]
    ready_updates = [cmd for cmd in calls if cmd[1:3] == ["orchestration", "task-update"]]
    assert len(starts) == 2
    assert len(releases) == 2
    assert len(ready_updates) == 2
    assert all(cmd[cmd.index("--status") + 1] == "ready" for cmd in ready_updates)
    assert {cmd[cmd.index("--model") + 1] for cmd in starts} == {
        "claude-sonnet-4-6",
        "gemini-3.8-flash-high",
    }
    assert all(cmd[cmd.index("--worktree") + 1] == "current" for cmd in starts)
    assert all((batch_dir / f"votes_{result.model}.json").is_file() for result in results)


def test_dispatch_uses_name_for_vote_file_and_provider_model_for_worker(tmp_path: Path) -> None:
    from scripts.judge_vote_dispatch import dispatch_batch

    cwd = tmp_path / "repo"
    batch_dir = cwd / "data" / "judge" / "batch"
    batch_dir.mkdir(parents=True)
    _write_request(batch_dir)
    provider_model = "openrouter/nvidia/nemotron-3-ultra-550b-a55b:free"
    config_path = _write_config(
        cwd / "config" / "judge_voters.json",
        [
            {
                "name": "pi-nemotron",
                "model": provider_model,
                "agent": "pi",
                "family": "nvidia",
                "effort": "xhigh",
                "enabled": True,
            }
        ],
    )
    calls: list[list[str]] = []

    def runner(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        calls.append(cmd)
        if cmd[1:3] == ["orchestration", "worker-start"]:
            (batch_dir / "votes_pi-nemotron.json").write_text(
                json.dumps(
                    [
                        {
                            "model": "pi-nemotron",
                            "family": "nvidia",
                            "code": "qualification",
                            "candidate_index": 1,
                            "quote": "납품 기한은 계약 체결 후 30일 이내",
                            "created_at": "2026-12-05T00:00:00+00:00",
                            "request_key": "method_reclass:R25BK0001",
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"dispatch_id": "ctx_pi"}), stderr=""
            )
        if cmd[1:3] == ["orchestration", "check"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"messages": [{"type": "worker_done"}]}), stderr=""
            )
        return subprocess.CompletedProcess(
            cmd, 0, stdout=json.dumps({"task_id": "task_pi"}), stderr=""
        )

    results = dispatch_batch(
        batch_dir=batch_dir,
        config_path=config_path,
        run_id="run_vote_test",
        cwd=cwd,
        command_runner=runner,
    )

    assert [result.status for result in results] == ["completed"]
    start = next(cmd for cmd in calls if cmd[1:3] == ["orchestration", "worker-start"])
    assert start[start.index("--model") + 1] == provider_model
    assert start[start.index("--effort") + 1] == "xhigh"
    assert (batch_dir / "votes_pi-nemotron.json").is_file()


def test_dispatch_batch_times_out_stops_and_releases_worker(tmp_path: Path) -> None:
    from scripts.judge_vote_dispatch import dispatch_batch

    cwd = tmp_path / "repo"
    batch_dir = cwd / "data" / "judge" / "batch"
    batch_dir.mkdir(parents=True)
    _write_request(batch_dir)
    config_path = _write_config(
        cwd / "config" / "judge_voters.json",
        [{"model": "claude-sonnet-4-6", "agent": "claude", "family": "anthropic"}],
    )
    calls: list[list[str]] = []

    def runner(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        calls.append(cmd)
        if cmd[1:3] == ["orchestration", "worker-start"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"dispatch_id": "ctx_timeout"}), stderr=""
            )
        if cmd[1:3] == ["orchestration", "check"]:
            return subprocess.CompletedProcess(cmd, 1, stdout="timeout", stderr="timed out")
        return subprocess.CompletedProcess(
            cmd, 0, stdout=json.dumps({"task_id": "task_timeout"}), stderr=""
        )

    results = dispatch_batch(
        batch_dir=batch_dir,
        config_path=config_path,
        run_id="run_vote_test",
        cwd=cwd,
        command_runner=runner,
    )

    assert [result.status for result in results] == ["timed_out"]
    assert any(cmd[1:3] == ["orchestration", "worker-stop"] for cmd in calls)
    assert any(cmd[1:3] == ["orchestration", "worker-release"] for cmd in calls)


def test_dispatch_batch_rejects_batch_outside_worktree(tmp_path: Path) -> None:
    import pytest

    from scripts.judge_vote_dispatch import dispatch_batch

    cwd = tmp_path / "repo"
    cwd.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    _write_request(outside)
    config_path = _write_config(cwd / "config" / "judge_voters.json")

    with pytest.raises(ValueError, match="worktree"):
        dispatch_batch(
            batch_dir=outside,
            config_path=config_path,
            run_id="run_vote_test",
            cwd=cwd,
            command_runner=lambda *args, **kwargs: subprocess.CompletedProcess([], 0, "{}", ""),
        )
