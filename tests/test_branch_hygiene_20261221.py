"""병합된 작업 브랜치 위생 감사 도구 시험(2026-12-21).

합성 git 저장소와 로컬 bare 원격만 사용해 scripts/branch_hygiene_audit.py 가
origin/main 에 병합된 잔존 브랜치를 원격·로컬에서 찾아 종료 코드 1 로 보고하고,
--fix 가 병합 확인분만 지우며 미병합·활성 워크트리·기준 브랜치를 보존하는지,
로컬 브랜치를 ``git branch -d`` 로만 지우는지 확인합니다. 실제 GitHub 원격이나
주 저장소에는 접근하지 않습니다.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
AUDIT = REPO_ROOT / "scripts" / "branch_hygiene_audit.py"


def _run(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - 고정 인자 목록으로 시험용 명령만 실행합니다
        argv,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    proc = _run(["git", *args], cwd)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return proc


def _run_audit(repo: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return _run(
        [sys.executable, str(AUDIT), "--repo", str(repo), *extra],
        repo,
    )


def _refs(repo: Path, prefix: str) -> list[str]:
    proc = _git(repo, "for-each-ref", "--format=%(refname:short)", prefix)
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def _fixture(tmp_path: Path) -> dict[str, Any]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: 기준 커밋")

    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "--bare", str(remote))
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "-u", "origin", "main")

    _git(repo, "checkout", "-b", "feat/merged")
    (repo / "merged.txt").write_text("merged\n", encoding="utf-8")
    _git(repo, "add", "merged.txt")
    _git(repo, "commit", "-m", "feat: 병합 대상")
    _git(repo, "checkout", "main")
    _git(repo, "merge", "--ff-only", "feat/merged")
    _git(repo, "push", "origin", "main")
    _git(repo, "push", "origin", "feat/merged")

    _git(repo, "checkout", "-b", "feat/unmerged", "main")
    (repo / "unmerged.txt").write_text("unmerged\n", encoding="utf-8")
    _git(repo, "add", "unmerged.txt")
    _git(repo, "commit", "-m", "feat: 미병합")
    _git(repo, "push", "origin", "feat/unmerged")
    _git(repo, "checkout", "main")

    active_wt = tmp_path / "wt_active"
    _git(repo, "worktree", "add", "-b", "feat/active", str(active_wt), "main")
    _git(repo, "push", "origin", "feat/active")
    return {"repo": repo, "remote": remote, "active_wt": active_wt}


def test_audit_reports_merged_leftovers_and_exits_one(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    proc = _run_audit(fixture["repo"], "--json")
    assert proc.returncode == 1, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["merged_remote"] == ["feat/merged"]
    assert payload["merged_local"] == ["feat/merged"]
    assert payload["remaining"]["total"] == 2
    assert "feat/active" in payload["active_worktree_branches"]
    assert "feat/unmerged" not in payload["merged_local"]
    assert "feat/unmerged" not in payload["merged_remote"]
    assert "feat/active" not in payload["merged_local"]
    assert "feat/active" not in payload["merged_remote"]
    assert "feat/merged" in _refs(fixture["repo"], "refs/heads/")
    assert "feat/merged" in _refs(fixture["remote"], "refs/heads/")

    text_proc = _run_audit(fixture["repo"])
    assert text_proc.returncode == 1, text_proc.stderr
    assert "feat/merged" in text_proc.stdout


def test_fix_deletes_only_merged_branches(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path)
    proc = _run_audit(fixture["repo"], "--json", "--fix")
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["remaining"]["total"] == 0
    assert payload["deleted_local"] == ["feat/merged"]
    assert payload["deleted_remote"] == ["feat/merged"]

    local = _refs(fixture["repo"], "refs/heads/")
    remote = _refs(fixture["remote"], "refs/heads/")
    assert "feat/merged" not in local
    assert "feat/merged" not in remote
    assert "feat/unmerged" in local
    assert "feat/unmerged" in remote
    assert "feat/active" in local
    assert "feat/active" in remote
    assert "main" in local
    assert "main" in remote

    again = _run_audit(fixture["repo"], "--json")
    assert again.returncode == 0, again.stderr
    assert json.loads(again.stdout)["remaining"]["total"] == 0


def test_fix_never_force_deletes_local_branch(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: 기준 커밋")
    (repo / "second.txt").write_text("second\n", encoding="utf-8")
    _git(repo, "add", "second.txt")
    _git(repo, "commit", "-m", "feat: 기준선 앞선 커밋")

    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "--bare", str(remote))
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "-u", "origin", "main")
    _git(repo, "branch", "feat/localonly", "main")

    _git(repo, "checkout", "-b", "work", "main~1")
    (repo / "work.txt").write_text("work\n", encoding="utf-8")
    _git(repo, "add", "work.txt")
    _git(repo, "commit", "-m", "feat: 다른 갈래 작업")

    proc = _run_audit(repo, "--json", "--fix")
    assert proc.returncode == 1, proc.stderr
    payload = json.loads(proc.stdout)
    assert "feat/localonly" in payload["merged_local"]
    assert payload["deleted_local"] == []
    assert "feat/localonly" in _refs(repo, "refs/heads/")
    assert any(
        error["scope"] == "local" and error["branch"] == "feat/localonly"
        for error in payload["errors"]
    )


def test_docs_specify_remote_cleanup_and_audit_rules() -> None:
    branching = (REPO_ROOT / "docs" / "ops" / "git_branching_strategy.md").read_text(
        encoding="utf-8"
    )
    assert "branch_hygiene_audit.py" in branching
    assert "미병합 브랜치는 삭제 금지" in branching
    automation = (
        REPO_ROOT / "docs" / "ops" / "coordinator_automation_tools_20261216.md"
    ).read_text(encoding="utf-8")
    assert "branch_hygiene_audit.py" in automation
    assert "--keep-remote-branch" in automation
    assert "remote_branch_cleanup" in automation
