"""판정 자동 실행기 후보 HEAD 변경 재개 시험(2026-12-08).

게이트·섀도·병합 단계를 완료한 뒤 후보 HEAD 가 바뀐 상태로 재개할 때, 실행기가
낡은 평가·증거를 재사용하지 않고 게이트·섀도를 다시 실행하거나 병합을 거부하는지
확인한다. 실제 git 저장소를 tmp_path 에 만들고 운영 저장소·운영 데이터에는 닿지
않는다.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

BRANCH = "judge/autopilot/test"
EVIDENCE_RELATIVE = "artifacts/judge_promotion/method_reclass_r2.json"


def _config(root: Path) -> dict[str, Any]:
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
    return Autopilot(config_path=config_path, repo_root=root, sleeper=lambda _: None)


def _git(path: Path, *args: str) -> str:
    result = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=path,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _build_candidate(root: Path) -> dict[str, Any]:
    """main 과 후보 브랜치·후보 워크트리, 승격 증거 커밋을 실제 git 으로 만든다."""
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "builder@example.com")
    _git(root, "config", "user.name", "builder")
    rules = root / "src/app/services/method_reclass_rules.py"
    rules.parent.mkdir(parents=True, exist_ok=True)
    rules.write_text('RULE_VERSION = "r1"\n', encoding="utf-8")
    (root / ".gitignore").write_text(
        ".cache/\ndata/judge_autopilot/\ncandidate/\n", encoding="utf-8"
    )
    _git(root, "add", ".")
    _git(root, "commit", "-m", "chore: 기존 규칙")
    base_commit = _git(root, "rev-parse", "HEAD")
    _git(root, "branch", BRANCH)
    worktree = root / "candidate"
    _git(root, "worktree", "add", str(worktree), BRANCH)
    candidate_rules = worktree / "src/app/services/method_reclass_rules.py"
    candidate_rules.write_text('RULE_VERSION = "r2"\n', encoding="utf-8")
    _git(worktree, "add", ".")
    _git(worktree, "commit", "-m", "feat: 규칙 개선")
    evaluated_commit = _git(worktree, "rev-parse", "HEAD")
    evidence_file = worktree / EVIDENCE_RELATIVE
    evidence_file.parent.mkdir(parents=True, exist_ok=True)
    evidence_file.write_text(
        json.dumps(
            {
                "schema": "JUDGE_PROMOTION_EVIDENCE_V1",
                "domain": "method_reclass",
                "rule_version": "r2",
                "commit": evaluated_commit,
                "result": "promoted",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    evidence_sha = hashlib.sha256(evidence_file.read_bytes()).hexdigest()
    _git(worktree, "add", ".")
    _git(worktree, "commit", "-m", "chore: 판정 승격 증거를 기록한다")
    evidence_commit = _git(worktree, "rev-parse", "HEAD")
    return {
        "root": root,
        "worktree": worktree,
        "base_commit": base_commit,
        "evaluated_commit": evaluated_commit,
        "evidence_commit": evidence_commit,
        "evidence_sha": evidence_sha,
    }


def _gate_result(info: dict[str, Any]) -> dict[str, Any]:
    return {
        "passed": True,
        "candidate_commit": info["evidence_commit"],
        "evaluated_commit": info["evaluated_commit"],
        "evidence_commit": info["evidence_commit"],
        "evidence_path": EVIDENCE_RELATIVE,
        "evidence_sha256": info["evidence_sha"],
        "rule_version": "r2",
    }


def _completed_state(
    autopilot: Any, info: dict[str, Any], *, shadow: bool, merge: bool
) -> dict[str, Any]:
    state = autopilot._new_state()
    state["status"] = "running"
    state["context"] = {
        "builder": {
            "branch": BRANCH,
            "worktree": str(info["worktree"]),
            "expect_path": str(autopilot.repo_root / "expect.json"),
        }
    }
    for stage in ("collect", "gold_prepare", "gold_vote", "gold_collect", "candidates"):
        state["stages"][stage] = {"status": "completed", "result": {}}
    state["stages"]["build"] = {
        "status": "completed",
        "result": {"candidate_commit": info["evaluated_commit"]},
    }
    state["stages"]["gate"] = {"status": "completed", "result": _gate_result(info)}
    state["stages"]["shadow"] = (
        {"status": "completed", "result": {"candidate_commit": info["evidence_commit"]}}
        if shadow
        else {"status": "pending"}
    )
    state["stages"]["merge"] = (
        {"status": "completed", "result": {"branch": BRANCH, "commit": "merge0001"}}
        if merge
        else {"status": "pending"}
    )
    state["stages"]["deploy"] = {"status": "pending"}
    autopilot._write_state(state)
    return state


def _add_builder_commit(info: dict[str, Any]) -> str:
    rules = info["worktree"] / "src/app/services/method_reclass_rules.py"
    rules.write_text('RULE_VERSION = "r3"\n', encoding="utf-8")
    _git(info["worktree"], "commit", "-am", "feat: 빌더 재작업")
    return _git(info["worktree"], "rev-parse", "HEAD")


def _external_rebase(info: dict[str, Any]) -> str:
    docs = info["root"] / "docs/ops/note.md"
    docs.parent.mkdir(parents=True, exist_ok=True)
    docs.write_text("main 이동\n", encoding="utf-8")
    _git(info["root"], "add", "docs/ops/note.md")
    _git(info["root"], "commit", "-m", "docs: main 이동")
    _git(info["worktree"], "rebase", "main")
    return _git(info["worktree"], "rev-parse", "HEAD")


def _force_move_branch(info: dict[str, Any]) -> str:
    _git(info["worktree"], "reset", "--hard", info["base_commit"])
    return _git(info["worktree"], "rev-parse", "HEAD")


_HEAD_MOVERS = pytest.mark.parametrize(
    "mover",
    [_add_builder_commit, _external_rebase],
    ids=["builder_commit", "external_rebase"],
)


@_HEAD_MOVERS
def test_gate_resume_reruns_after_candidate_head_change(tmp_path: Path, mover: Any) -> None:
    info = _build_candidate(tmp_path)
    autopilot = _autopilot(tmp_path)
    state = _completed_state(autopilot, info, shadow=True, merge=False)
    autopilot.context = dict(state["context"])

    moved = mover(info)
    assert moved != info["evidence_commit"]

    # 완료 표식이 남아 있어도 지금 HEAD 와 게이트 커밋이 다르면 재실행 대상이다.
    assert autopilot._verify_completed_stage("gate", state, state["stages"]["gate"]) is False

    called: list[str] = []
    fresh_gate = {
        "candidate_commit": moved,
        "evaluated_commit": moved,
        "evidence_commit": moved,
        "evidence_path": EVIDENCE_RELATIVE,
        "evidence_sha256": "fresh-sha",
        "rule_version": "r2",
    }

    def stage_gate() -> None:
        called.append("gate")
        autopilot.context["gate"] = fresh_gate

    def stage_shadow() -> None:
        called.append("shadow")
        autopilot.context["shadow"] = {"candidate_commit": moved}

    def stage_merge() -> None:
        called.append("merge")
        autopilot.context["merge"] = {"branch": BRANCH, "commit": "merge0001"}

    def stage_deploy() -> None:
        called.append("deploy")
        autopilot.context["deploy"] = {}

    autopilot._stage_gate = stage_gate  # type: ignore[method-assign]
    autopilot._stage_shadow = stage_shadow  # type: ignore[method-assign]
    autopilot._stage_merge = stage_merge  # type: ignore[method-assign]
    autopilot._stage_deploy = stage_deploy  # type: ignore[method-assign]
    autopilot._notify = lambda **kwargs: None  # type: ignore[method-assign]

    result = autopilot.run()

    assert result["status"] == "done"
    # 빌더 추가 커밋과 외부 리베이스 모두 게이트와 섀도를 낡은 커밋으로 건너뛰지 않는다.
    assert called == ["gate", "shadow", "merge", "deploy"]
    assert result["stages"]["gate"]["result"]["candidate_commit"] == moved
    assert result["stages"]["gate"]["result"]["evidence_sha256"] == "fresh-sha"
    assert result["stages"]["shadow"]["result"]["candidate_commit"] == moved
    assert info["evidence_sha"] != result["stages"]["gate"]["result"]["evidence_sha256"]


@pytest.mark.parametrize(
    "mover",
    [_add_builder_commit, _external_rebase, _force_move_branch],
    ids=["builder_commit", "external_rebase", "force_move_branch"],
)
def test_merge_resume_rejects_moved_candidate_head(tmp_path: Path, mover: Any) -> None:
    from scripts.judge_autopilot import AutopilotError

    info = _build_candidate(tmp_path)
    autopilot = _autopilot(tmp_path)
    state = _completed_state(autopilot, info, shadow=True, merge=True)
    autopilot.context = dict(state["context"])

    moved = mover(info)
    assert moved != info["evidence_commit"]

    with pytest.raises(AutopilotError, match="후보 커밋이 변경되었습니다"):
        autopilot._verify_completed_stage("merge", state, state["stages"]["merge"])


def test_merge_resume_detects_force_moved_branch_ref(tmp_path: Path) -> None:
    info = _build_candidate(tmp_path)
    autopilot = _autopilot(tmp_path)
    state = _completed_state(autopilot, info, shadow=True, merge=True)
    autopilot.context = dict(state["context"])
    # 워크트리 HEAD 는 증거 커밋에 그대로 두고 브랜치 참조만 과거 커밋으로 강제 이동한다.
    _git(info["worktree"], "checkout", "--detach", info["evidence_commit"])
    _git(tmp_path, "update-ref", f"refs/heads/{BRANCH}", info["base_commit"])
    assert _git(info["worktree"], "rev-parse", "HEAD") == info["evidence_commit"]
    assert _git(tmp_path, "rev-parse", f"refs/heads/{BRANCH}") == info["base_commit"]
    autopilot._notify = lambda **kwargs: None  # type: ignore[method-assign]
    called: list[str] = []

    def stage_deploy() -> None:
        called.append("deploy")

    autopilot._stage_deploy = stage_deploy  # type: ignore[method-assign]

    result = autopilot.run()

    assert result["status"] == "failed"
    assert result["current_stage"] == "merge"
    assert "후보 워크트리 HEAD와 후보 브랜치가 다릅니다" in result["stages"]["merge"]["reason"]
    assert called == []


def test_merge_resume_rejects_changed_gate_evidence(tmp_path: Path) -> None:
    from scripts.judge_autopilot import AutopilotError

    info = _build_candidate(tmp_path)
    autopilot = _autopilot(tmp_path)
    state = _completed_state(autopilot, info, shadow=True, merge=True)
    autopilot.context = dict(state["context"])
    evidence_file = info["worktree"] / EVIDENCE_RELATIVE
    evidence_file.write_text(evidence_file.read_text("utf-8") + "\n", encoding="utf-8")

    with pytest.raises(
        AutopilotError, match="게이트 증거가 후보 커밋에 없거나 내용이 바뀌었습니다"
    ):
        autopilot._verify_completed_stage("merge", state, state["stages"]["merge"])


def test_shadow_resume_rejects_missing_recorded_commit(tmp_path: Path) -> None:
    info = _build_candidate(tmp_path)
    autopilot = _autopilot(tmp_path)
    state = _completed_state(autopilot, info, shadow=True, merge=False)
    autopilot.context = dict(state["context"])
    state["stages"]["gate"]["result"] = {}
    state["stages"]["shadow"]["result"] = {"candidate_commit": info["evidence_commit"]}

    assert autopilot._verify_completed_stage("shadow", state, state["stages"]["shadow"]) is False


def test_shadow_resume_rejects_moved_candidate_head(tmp_path: Path) -> None:
    info = _build_candidate(tmp_path)
    autopilot = _autopilot(tmp_path)
    state = _completed_state(autopilot, info, shadow=True, merge=False)
    autopilot.context = dict(state["context"])
    moved = _add_builder_commit(info)
    assert moved != info["evidence_commit"]

    assert autopilot._verify_completed_stage("shadow", state, state["stages"]["shadow"]) is False


def test_merge_resume_rejects_incomplete_verification_record(tmp_path: Path) -> None:
    from scripts.judge_autopilot import AutopilotError

    info = _build_candidate(tmp_path)
    autopilot = _autopilot(tmp_path)
    state = _completed_state(autopilot, info, shadow=True, merge=True)
    autopilot.context = dict(state["context"])
    state["stages"]["gate"]["result"] = {}
    state["stages"]["shadow"]["result"] = {"candidate_commit": info["evidence_commit"]}

    with pytest.raises(AutopilotError, match="병합 검증 정보가 불완전합니다"):
        autopilot._verify_completed_stage("merge", state, state["stages"]["merge"])


def test_completed_stage_outside_verify_list_is_not_trusted(tmp_path: Path) -> None:
    info = _build_candidate(tmp_path)
    autopilot = _autopilot(tmp_path)
    state = _completed_state(autopilot, info, shadow=True, merge=True)
    autopilot.context = dict(state["context"])

    assert autopilot._verify_completed_stage("collect", state, {"status": "completed"}) is False


def test_align_candidate_with_main_rebases_rewritten_commits(tmp_path: Path) -> None:
    info = _build_candidate(tmp_path)
    autopilot = _autopilot(tmp_path)
    docs = tmp_path / "docs/ops/note.md"
    docs.parent.mkdir(parents=True, exist_ok=True)
    docs.write_text("main 이동\n", encoding="utf-8")
    _git(tmp_path, "add", "docs/ops/note.md")
    _git(tmp_path, "commit", "-m", "docs: main 이동")
    new_main = _git(tmp_path, "rev-parse", "main")

    autopilot._align_candidate_with_main(info["worktree"])

    rebased_head = _git(info["worktree"], "rev-parse", "HEAD")
    assert rebased_head != info["evidence_commit"]
    # merge-base --is-ancestor 가 0 으로 끝나야 main 위로 올라간 것이다.
    _git(info["worktree"], "merge-base", "--is-ancestor", new_main, rebased_head)


def test_merge_stage_rejects_force_moved_branch_ref(tmp_path: Path) -> None:
    from scripts.judge_autopilot import AutopilotError

    info = _build_candidate(tmp_path)
    autopilot = _autopilot(tmp_path)
    autopilot.context["builder"] = {
        "branch": BRANCH,
        "worktree": str(info["worktree"]),
        "expect_path": str(tmp_path / "expect.json"),
    }
    # 설정 파일은 실행기 생성 뒤 작업 트리에 남으므로 병합 전 깨끗한 상태를 위해 지운다.
    (tmp_path / "config.json").unlink()
    hook = tmp_path / ".git/hooks/prepare-commit-msg"
    hook.write_text("#!/bin/sh\npre-commit\n", encoding="utf-8")
    hook.chmod(0o755)
    _git(info["worktree"], "checkout", "--detach", info["evidence_commit"])
    _git(tmp_path, "update-ref", f"refs/heads/{BRANCH}", info["base_commit"])

    with pytest.raises(AutopilotError, match="후보 워크트리 HEAD와 병합 대상 브랜치가 다릅니다"):
        autopilot._stage_merge()
