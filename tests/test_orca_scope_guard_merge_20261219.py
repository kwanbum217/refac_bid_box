#!/usr/bin/env python3
"""
tests/test_orca_scope_guard_merge_20261219.py

orca_scope_guard.py 병합 커밋 스코프 검사 시험:
- 병합 중(MERGE_HEAD 존재) MERGE_HEAD 쪽과 내용이 같은 파일은 범위 검사에서 제외
- 병합 중 MERGE_HEAD 와 다른 내용으로 손댄 파일은 기존대로 거부
- 병합이 아닌 일반 커밋의 범위 밖 파일 거부 동작 유지
- MERGE_HEAD 와 같은 시험 파일은 시험 무결성 검사에서도 제외
- MERGE_HEAD 쪽에서 삭제된 파일(양쪽 부재)도 제외
- MERGE_HEAD 가 main 이력 밖의 작업자 커밋이면 제외하지 않음
- 내용이 같아도 파일 모드가 MERGE_HEAD 와 다르면 제외하지 않음
- 작업 브랜치에만 있던 파일의 삭제는 병합 중에도 제외하지 않음
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

GIT_BIN = "/usr/bin/git" if os.name != "nt" else "git"


def _check_scope(*args, **kwargs):
    from scripts import orca_scope_guard

    return orca_scope_guard.check_scope(*args, **kwargs)


def run_git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603
        [GIT_BIN, "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "test_repo"
    repo.mkdir()
    assert run_git(repo, "init", "-b", "main").returncode == 0
    run_git(repo, "config", "user.email", "test@example.com")
    run_git(repo, "config", "user.name", "Test User")
    return repo


def write_file(repo: Path, rel_path: str, content: str) -> Path:
    target = repo / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def commit_all_named(repo: Path, message: str, *paths: str) -> None:
    run_git(repo, "add", *paths)
    proc = run_git(repo, "commit", "-m", message)
    assert proc.returncode == 0, proc.stderr


def create_capsule(
    repo: Path, allowed_write: list[str], tests_modifiable: list[str] | None = None
) -> Path:
    capsule_path = repo / ".orca" / "capsules" / "task_test" / "capsule.yaml"
    capsule_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "schema: ORCA_TASK_CAPSULE_V2",
        'version: "2.1.0"',
        'task_id: "task_test"',
        'role: "builder"',
        "allowed_write_files:",
    ]
    for path in allowed_write:
        lines.append(f'  - "{path}"')
    if tests_modifiable:
        lines.append("tests_modifiable:")
        for path in tests_modifiable:
            lines.append(f'  - "{path}"')
    capsule_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    run_git(repo, "config", "orca.capsule", str(capsule_path.relative_to(repo)))
    return capsule_path


def setup_branch_with_main_advance(
    tmp_path: Path,
    *,
    merge: bool,
    allowed_write: list[str] | None = None,
    base_test_content: str | None = None,
    main_test_content: str | None = None,
    main_delete_path: str | None = None,
    branch_extra_path: str | None = None,
    main_gitignored_orca_path: str | None = None,
) -> Path:
    """main 과 feature 브랜치를 만들고 main 에 변경을 추가합니다.

    merge=True 이면 feature 브랜치에서 `git merge --no-commit --no-ff main` 을
    실행해 MERGE_HEAD 가 존재하는 병합 중 상태로 돌려줍니다.
    """
    repo = init_repo(tmp_path)
    write_file(repo, "src/app.py", "v0\n")
    write_file(repo, "feature.py", "base\n")
    paths = ["src/app.py", "feature.py"]
    if base_test_content is not None:
        write_file(repo, "tests/test_mod.py", base_test_content)
        paths.append("tests/test_mod.py")
    if main_delete_path is not None:
        write_file(repo, main_delete_path, "legacy\n")
        paths.append(main_delete_path)
    if main_gitignored_orca_path is not None:
        write_file(repo, ".gitignore", ".orca/evidence/\n")
        paths.append(".gitignore")
    commit_all_named(repo, "base", *paths)

    assert run_git(repo, "checkout", "-b", "feature").returncode == 0
    write_file(repo, "feature.py", "feature work\n")
    feature_paths = ["feature.py"]
    if branch_extra_path is not None:
        write_file(repo, branch_extra_path, "feature only\n")
        feature_paths.append(branch_extra_path)
    commit_all_named(repo, "feature work", *feature_paths)

    create_capsule(repo, allowed_write=allowed_write or ["feature.py"])

    assert run_git(repo, "checkout", "main").returncode == 0
    write_file(repo, "src/app.py", "main change\n")
    main_paths = ["src/app.py"]
    if main_test_content is not None:
        write_file(repo, "tests/test_mod.py", main_test_content)
        main_paths.append("tests/test_mod.py")
    if main_delete_path is not None:
        run_git(repo, "rm", main_delete_path)
        main_paths.append(main_delete_path)
    if main_gitignored_orca_path is not None:
        write_file(repo, main_gitignored_orca_path, '{"forced": true}\n')
        run_git(repo, "add", "-f", main_gitignored_orca_path)
        main_paths.append(main_gitignored_orca_path)
    commit_all_named(repo, "main change", *main_paths)

    assert run_git(repo, "checkout", "feature").returncode == 0
    if merge:
        proc = run_git(repo, "merge", "--no-commit", "--no-ff", "main")
        assert proc.returncode == 0, proc.stderr
        assert run_git(repo, "rev-parse", "--verify", "--quiet", "MERGE_HEAD").returncode == 0
    return repo


def test_merge_allows_main_origin_file_outside_scope(tmp_path):
    """(1) 병합 중 main 유래 무수정 파일만 staged 이면 범위 검사를 통과한다."""
    repo = setup_branch_with_main_advance(tmp_path, merge=True)

    result = _check_scope(repo, as_json=True)

    assert result == 0


def test_merge_rejects_modified_main_origin_file(tmp_path):
    """(2) 병합 중 MERGE_HEAD 와 다른 내용으로 손댄 파일은 거부한다."""
    repo = setup_branch_with_main_advance(tmp_path, merge=True)
    write_file(repo, "src/app.py", "worker tamper\n")
    run_git(repo, "add", "src/app.py")

    result = _check_scope(repo, as_json=True)

    assert result == 1


def test_normal_commit_rejects_out_of_scope_file(tmp_path):
    """(3) 병합이 아닌 일반 커밋에서 범위 밖 파일은 기존대로 거부한다."""
    repo = setup_branch_with_main_advance(tmp_path, merge=False)
    write_file(repo, "src/app.py", "worker edit\n")
    run_git(repo, "add", "src/app.py")

    result = _check_scope(repo, as_json=True)

    assert result == 1


def test_merge_allows_main_origin_test_change(tmp_path):
    """(4) MERGE_HEAD 와 같은 시험 파일은 시험 무결성 검사도 건너뛴다."""
    branch_test = "def test_a():\n    assert True\n\ndef test_b():\n    assert True\n"
    main_test = "def test_a():\n    assert True\n"
    repo = setup_branch_with_main_advance(
        tmp_path,
        merge=True,
        allowed_write=["feature.py", "tests/test_mod.py"],
        base_test_content=branch_test,
        main_test_content=main_test,
    )

    result = _check_scope(repo, as_json=True)

    assert result == 0


def test_merge_rejects_modified_test_file(tmp_path):
    """병합 중 시험 파일을 MERGE_HEAD 와 다르게 약화하면 거부한다."""
    branch_test = "def test_a():\n    assert True\n"
    main_test = "def test_a():\n    assert 1 == 1\n"
    repo = setup_branch_with_main_advance(
        tmp_path,
        merge=True,
        allowed_write=["feature.py", "tests/test_mod.py"],
        base_test_content=branch_test,
        main_test_content=main_test,
    )
    # main 의 변경을 버리고 약화된 skip 을 추가한 경우
    write_file(
        repo, "tests/test_mod.py", "@pytest.mark.skip(reason='x')\ndef test_a():\n    assert True\n"
    )
    run_git(repo, "add", "tests/test_mod.py")

    result = _check_scope(repo, as_json=True)

    assert result == 1


def test_merge_allows_main_origin_deletion_outside_scope(tmp_path):
    """MERGE_HEAD 쪽에서 삭제된 파일(인덱스와 MERGE_HEAD 양쪽 부재)도 통과한다."""
    repo = setup_branch_with_main_advance(
        tmp_path,
        merge=True,
        main_delete_path="docs/legacy.txt",
    )

    result = _check_scope(repo, as_json=True)

    assert result == 0


def test_merge_rejects_arbitrary_merge_head_outside_main_history(tmp_path):
    """MERGE_HEAD 가 main 이력 밖의 작업자 커밋이면 범위 검사 예외를 끈다."""
    repo = init_repo(tmp_path)
    write_file(repo, "src/app.py", "v0\n")
    write_file(repo, "feature.py", "base\n")
    commit_all_named(repo, "base", "src/app.py", "feature.py")

    assert run_git(repo, "checkout", "-b", "payload").returncode == 0
    write_file(repo, "src/app.py", "worker payload\n")
    commit_all_named(repo, "payload", "src/app.py")
    payload_sha = run_git(repo, "rev-parse", "HEAD").stdout.strip()

    assert run_git(repo, "checkout", "-b", "feature", "main").returncode == 0
    write_file(repo, "feature.py", "feature work\n")
    commit_all_named(repo, "feature work", "feature.py")
    create_capsule(repo, allowed_write=["feature.py"])

    assert run_git(repo, "checkout", "main").returncode == 0
    write_file(repo, "src/app.py", "main change\n")
    commit_all_named(repo, "main change", "src/app.py")

    assert run_git(repo, "checkout", "feature").returncode == 0
    write_file(repo, "src/app.py", "worker payload\n")
    run_git(repo, "add", "src/app.py")
    write_file(repo, ".git/MERGE_HEAD", payload_sha + "\n")

    result = _check_scope(repo, as_json=True)

    assert result == 1


def test_merge_rejects_mode_change_of_main_origin_file(tmp_path):
    """내용이 같아도 인덱스 파일 모드가 MERGE_HEAD 와 다르면 거부한다."""
    repo = setup_branch_with_main_advance(tmp_path, merge=True)
    run_git(repo, "update-index", "--chmod=+x", "src/app.py")

    result = _check_scope(repo, as_json=True)

    assert result == 1


def test_merge_rejects_gitignored_orca_addition_when_only_merge_exempt(tmp_path):
    """전부 merge-exempt 여도 신규 gitignored .orca 강제 추가는 거부한다."""
    repo = setup_branch_with_main_advance(
        tmp_path,
        merge=True,
        main_gitignored_orca_path=".orca/evidence/new.json",
    )
    from scripts import orca_scope_guard

    assert orca_scope_guard.get_merge_unchanged_files(
        repo, [".orca/evidence/new.json", "src/app.py"]
    ) == {".orca/evidence/new.json", "src/app.py"}

    result = _check_scope(repo, as_json=True)

    assert result == 1


def test_merge_rejects_deletion_of_branch_only_file(tmp_path):
    """병합 기준에 없던 작업 브랜치 전용 파일 삭제는 예외로 보지 않는다."""
    repo = setup_branch_with_main_advance(
        tmp_path,
        merge=True,
        branch_extra_path="docs/feature_only.md",
    )
    run_git(repo, "rm", "--cached", "docs/feature_only.md")

    result = _check_scope(repo, as_json=True)

    assert result == 1


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
