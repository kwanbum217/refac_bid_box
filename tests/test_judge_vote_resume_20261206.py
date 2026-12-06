from __future__ import annotations

import json
import subprocess
from pathlib import Path


def _valid_vote(model: str, family: str) -> list[dict]:
    return [
        {
            "model": model,
            "family": family,
            "request_key": "method_reclass:R25BK0001",
            "code": "qualification",
            "candidate_index": 1,
            "quote": "납품 기한은 계약 체결 후 30일 이내",
            "created_at": "2026-12-06T00:00:00+00:00",
        }
    ]


def test_valid_existing_votes_are_reused_without_dispatch(tmp_path: Path) -> None:
    from scripts.judge_vote_dispatch import dispatch_batch
    from tests.test_judge_vote_dispatch_20261205 import _write_config, _write_request

    batch_dir = tmp_path / "data" / "judge" / "batch"
    batch_dir.mkdir(parents=True)
    _write_request(batch_dir)
    config_path = _write_config(tmp_path / "config" / "judge_voters.json")
    existing = batch_dir / "votes_claude-sonnet-4-6.json"
    existing.write_text(
        json.dumps(_valid_vote("claude-sonnet-4-6", "anthropic"), ensure_ascii=False),
        encoding="utf-8",
    )
    calls: list[list[str]] = []

    def runner(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="stop")

    results = dispatch_batch(
        batch_dir=batch_dir,
        config_path=config_path,
        run_id="run_resume",
        cwd=tmp_path,
        command_runner=runner,
        sender="term_resume",
    )

    by_model = {result.model: result for result in results}
    assert by_model["claude-sonnet-4-6"].status == "completed"
    assert by_model["claude-sonnet-4-6"].votes_path is not None
    assert existing.is_file()
    assert by_model["gemini-3.8-flash-high"].status == "failed"
    started = [cmd for cmd in calls if any("orca_taskctl.py" in item for item in cmd)]
    assert len(started) == 1


def test_invalid_existing_votes_are_redispatched(tmp_path: Path) -> None:
    from scripts.judge_vote_dispatch import dispatch_batch
    from tests.test_judge_vote_dispatch_20261205 import _write_config, _write_request

    batch_dir = tmp_path / "data" / "judge" / "batch"
    batch_dir.mkdir(parents=True)
    _write_request(batch_dir)
    config_path = _write_config(tmp_path / "config" / "judge_voters.json")
    wrapped = {"model": "claude-sonnet-4-6", "family": "anthropic", "votes": []}
    (batch_dir / "votes_claude-sonnet-4-6.json").write_text(json.dumps(wrapped), encoding="utf-8")
    calls: list[list[str]] = []

    def runner(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="stop")

    dispatch_batch(
        batch_dir=batch_dir,
        config_path=config_path,
        run_id="run_resume",
        cwd=tmp_path,
        command_runner=runner,
        sender="term_resume",
    )

    started = [cmd for cmd in calls if any("orca_taskctl.py" in item for item in cmd)]
    assert len(started) == 2


def test_worker_objective_pins_vote_model_name_and_array_shape() -> None:
    from scripts.judge_vote_dispatch import VoterConfig, build_worker_intent

    voter = VoterConfig(name="codex-luna", model="gpt-6-luna", agent="codex", family="openai")
    objective = build_worker_intent(voter, request_rel="r.json", votes_rel="v.json")["objective"]

    assert "정확히 'codex-luna'" in objective
    assert "정확히 'openai'" in objective
    assert "JSON 배열" in objective


def _candidate_autopilot(tmp_path: Path, candidates: list[dict], cases: list[dict]):
    from tests.test_judge_autopilot_20261205 import _autopilot

    autopilot = _autopilot(tmp_path)
    for key, payload in (("candidates", candidates), ("gold_results", {"cases": cases})):
        path = autopilot.paths[key]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return autopilot


def test_candidates_require_gold_backing(tmp_path: Path) -> None:
    autopilot = _candidate_autopilot(
        tmp_path,
        [
            {
                "normalized_phrase": "골드 없는 후보",
                "conclusion": "qualification",
                "count": 9,
                "notice_keys": ["n-unknown"],
            },
            {
                "normalized_phrase": "골드와 반대 후보",
                "conclusion": "qualification",
                "count": 5,
                "notice_keys": ["n-1"],
            },
            {
                "normalized_phrase": "골드 일부만 있는 후보",
                "conclusion": "qualification",
                "count": 4,
                "notice_keys": ["n-2", "n-unknown"],
            },
            {
                "normalized_phrase": "골드가 뒷받침하는 후보",
                "conclusion": "qualification",
                "count": 2,
                "notice_keys": ["n-2", "n-3"],
            },
        ],
        [
            {"key": "n-1", "expected": "not_qualification", "actual": "undetermined"},
            {"key": "n-2", "expected": "qualification", "actual": "undetermined"},
            {"key": "n-3", "expected": "qualification", "actual": "undetermined"},
        ],
    )

    autopilot._stage_candidates()

    selected = autopilot.context["selected_candidates"]
    assert [item["normalized_phrase"] for item in selected] == ["골드가 뒷받침하는 후보"]
    assert autopilot.context["candidate_filter"] == {"total": 4, "gold_backed": 1, "unbacked": 3}


def test_no_gold_backed_candidate_is_no_work(tmp_path: Path) -> None:
    import pytest

    from scripts.judge_autopilot import NoWorkError

    autopilot = _candidate_autopilot(
        tmp_path,
        [
            {
                "normalized_phrase": "골드 없는 후보",
                "conclusion": "qualification",
                "count": 2,
                "notice_keys": ["n-unknown"],
            }
        ],
        [{"key": "n-1", "expected": "qualification", "actual": "undetermined"}],
    )

    with pytest.raises(NoWorkError, match="골드"):
        autopilot._stage_candidates()
