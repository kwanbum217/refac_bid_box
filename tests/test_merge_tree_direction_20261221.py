"""병합 결과 임시 워크트리가 실제 병합과 같은 방향(base 위에 브랜치)인지 고정합니다.

2026-12-21 임시 워크트리가 브랜치 끝을 체크아웃하고 main 을 병합해, HEAD 가
브랜치 끝을 가리켰습니다. 트리는 같지만 main 쪽 CURRENT_STATE 의 source_commit 이
HEAD 이력에 없어 규칙 검증기가 "커밋을 찾을 수 없음" 으로 실패했고, main 보다
뒤처진 모든 브랜치의 병합이 막혔습니다.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(  # noqa: S603 - 시험용 고정 git 인자
        ["git", "-C", str(cwd), *args],  # noqa: S607
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return proc.stdout.strip()


def _repo_with_lagging_branch(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "w@example.com")
    _git(repo, "config", "user.name", "w")
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    _git(repo, "checkout", "-b", "feature")
    (repo / "f.txt").write_text("f\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feature")
    _git(repo, "checkout", "main")
    (repo / "m.txt").write_text("m\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "main moves")
    return repo, _git(repo, "rev-parse", "main"), _git(repo, "rev-parse", "feature")


def test_merge_result_worktree_head_is_base_and_merge_head_is_branch(tmp_path: Path) -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import orca_merge_chain as chain
    finally:
        sys.path.pop(0)

    repo, main_sha, feature_sha = _repo_with_lagging_branch(tmp_path)
    target = chain._prepare_merge_result_worktree(repo, "main", "feature")
    try:
        assert _git(target, "rev-parse", "HEAD") == main_sha
        assert _git(target, "rev-parse", "MERGE_HEAD") == feature_sha
        assert (target / "f.txt").exists()
        assert (target / "m.txt").exists()
        _git(target, "merge-base", "--is-ancestor", main_sha, "HEAD")
    finally:
        chain._remove_temp_merge_worktree(repo, target)
    assert not target.exists()


def test_merge_result_worktree_applies_state_source_commit_refresh(tmp_path: Path) -> None:
    """실제 병합 커밋처럼 CURRENT_STATE source_commit 갱신까지 반영한 트리여야 합니다.

    병합 단계는 병합 커밋 안에서 source_commit 을 병합 전 base HEAD 로 바꿉니다.
    임시 워크트리가 이를 빠뜨리면 전량 시험 증거의 트리가 병합 커밋 트리와 달라
    prepare-commit-msg 훅이 병합을 거부합니다(2026-12-21).
    """
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import orca_merge_chain as chain
    finally:
        sys.path.pop(0)

    repo, main_sha, _feature_sha = _repo_with_lagging_branch(tmp_path)
    state = repo / "docs" / "context" / "CURRENT_STATE.md"
    state.parent.mkdir(parents=True)
    state.write_text("> source_commit: 0000000\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "state")
    main_sha = _git(repo, "rev-parse", "main")

    target = chain._prepare_merge_result_worktree(repo, "main", "feature")
    try:
        text = (target / "docs" / "context" / "CURRENT_STATE.md").read_text(encoding="utf-8")
        assert main_sha[:8] in text
        expected_tree = _git(target, "write-tree")
    finally:
        chain._remove_temp_merge_worktree(repo, target)

    chain.merge_branch(repo, "feature", "merge: feature")
    assert _git(repo, "rev-parse", "HEAD^{tree}") == expected_tree
