from __future__ import annotations

import subprocess
from pathlib import Path


def _setup(tmp_path: Path, *, merged: bool):
    from tests.test_judge_autopilot_20261205 import _autopilot

    autopilot = _autopilot(tmp_path)
    worktree = autopilot.paths["work_dir"] / "worktrees" / "judge-x"
    worktree.mkdir(parents=True)
    (worktree / ".env").write_text("X=1\n", encoding="utf-8")
    autopilot.context["builder"] = {"worktree": str(worktree), "branch": "judge/autopilot/judge-x"}
    seen: list[list[str]] = []

    def run(command, **_kwargs):
        argv = [str(item) for item in command]
        seen.append(argv)
        if argv[:3] == ["git", "merge-base", "--is-ancestor"]:
            return subprocess.CompletedProcess(argv, 0 if merged else 1, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    autopilot._run = run
    return autopilot, worktree, seen


def test_merged_candidate_worktree_and_branch_are_removed(tmp_path: Path) -> None:
    autopilot, worktree, seen = _setup(tmp_path, merged=True)

    autopilot._cleanup_candidate()

    # 첫 무인 병합(2d4ae1c2) 뒤 후보 워크트리가 남아 있었다. 주기마다 쌓이지 않게 지운다.
    assert not worktree.exists()
    assert ["git", "worktree", "prune"] in seen
    assert ["git", "branch", "-d", "judge/autopilot/judge-x"] in seen
    assert not any("--force" in argv or "-D" in argv for argv in seen)


def test_unmerged_candidate_is_kept_for_investigation(tmp_path: Path) -> None:
    autopilot, worktree, seen = _setup(tmp_path, merged=False)

    autopilot._cleanup_candidate()

    assert worktree.exists()
    assert not any(argv[:2] == ["git", "branch"] for argv in seen)
