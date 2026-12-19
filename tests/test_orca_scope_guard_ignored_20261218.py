#!/usr/bin/env python3
"""
tests/test_orca_scope_guard_ignored_20261218.py

orca_scope_guard.py 테스트:
- .orca/ 아래 gitignored 파일 강제 추가 거부
- 이미 추적 중인 .orca/ 파일 삭제 허용
- 기존 시험 파일 무결성 보호 (assert 삭제, skip 마크 추가, 함수 삭제 거부)
- tests_modifiable 선언 파일 허용
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

GIT_EXECUTABLE = shutil.which("git") or "git"

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _scope_guard_module():
    """기준 코드에는 새 심볼이 없으므로 import 를 시험 실행 시점까지 미룬다."""
    from scripts import orca_scope_guard

    return orca_scope_guard


def check_orca_ignored_additions(*args, **kwargs):
    return _scope_guard_module().check_orca_ignored_additions(*args, **kwargs)


def check_scope(*args, **kwargs):
    return _scope_guard_module().check_scope(*args, **kwargs)


def check_test_integrity_violations(*args, **kwargs):
    return _scope_guard_module().check_test_integrity_violations(*args, **kwargs)


def is_git_ignored(*args, **kwargs):
    return _scope_guard_module().is_git_ignored(*args, **kwargs)


def is_test_file(*args, **kwargs):
    return _scope_guard_module().is_test_file(*args, **kwargs)


def is_tracked_file(*args, **kwargs):
    return _scope_guard_module().is_tracked_file(*args, **kwargs)


def run_git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    """Git 명령 실행 헬퍼."""
    return subprocess.run(  # noqa: S603
        [GIT_EXECUTABLE, "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def init_test_repo(tmp_path: Path) -> Path:
    """테스트용 Git 저장소 초기화."""
    repo = tmp_path / "test_repo"
    repo.mkdir()
    run_git(repo, "init")
    run_git(repo, "config", "user.email", "test@example.com")
    run_git(repo, "config", "user.name", "Test User")
    return repo


def create_capsule(
    repo: Path, allowed_write: list[str], tests_modifiable: list[str] | None = None
) -> Path:
    """테스트용 Capsule 파일 생성."""
    capsule_dir = repo / ".orca" / "capsules" / "task_test"
    capsule_dir.mkdir(parents=True)
    capsule_path = capsule_dir / "capsule.yaml"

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


class TestGitIgnoredHelpers:
    """git check-ignore / ls-files 헬퍼 테스트."""

    def test_is_git_ignored_returns_true_for_gitignored(self, tmp_path):
        repo = init_test_repo(tmp_path)
        # .gitignore 에 .orca/evidence/ 추가
        (repo / ".gitignore").write_text(".orca/evidence/\n", encoding="utf-8")
        run_git(repo, "add", ".gitignore")
        run_git(repo, "commit", "-m", "init")

        # 무시 대상 경로 (.orca/evidence/ 하위만)
        assert is_git_ignored(repo, ".orca/evidence/report.json") is True
        assert is_git_ignored(repo, ".orca/evidence/subdir/file.json") is True

        # 무시 대상이 아닌 경로 (.orca/reports/ 는 패턴에 없음)
        assert is_git_ignored(repo, ".orca/reports/summary.json") is False
        assert is_git_ignored(repo, "src/main.py") is False

    def test_is_tracked_file_returns_true_for_tracked(self, tmp_path):
        repo = init_test_repo(tmp_path)
        (repo / "src" / "main.py").parent.mkdir(parents=True)
        (repo / "src" / "main.py").write_text("print('hello')", encoding="utf-8")
        run_git(repo, "add", "src/main.py")
        run_git(repo, "commit", "-m", "add main")

        assert is_tracked_file(repo, "src/main.py") is True
        assert is_tracked_file(repo, "src/untracked.py") is False


class TestOrcaIgnoredAdditions:
    """check_orca_ignored_additions 테스트."""

    def test_rejects_gitignored_orca_addition(self, tmp_path):
        """gitignored .orca/ 파일 추가는 거부."""
        repo = init_test_repo(tmp_path)
        (repo / ".gitignore").write_text(".orca/evidence/\n", encoding="utf-8")
        run_git(repo, "add", ".gitignore")
        run_git(repo, "commit", "-m", "init")

        # .orca/evidence/new.json 은 gitignored 상태에서 강제 추가 시도
        staged = ["A\t.orca/evidence/new.json"]
        violations = check_orca_ignored_additions(repo, staged)
        assert len(violations) == 1
        assert ".orca/evidence/new.json" in violations[0]
        assert "강제 추가" in violations[0]

    def test_allows_tracked_orca_deletion(self, tmp_path):
        """이미 추적 중인 .orca/ 파일 삭제는 허용."""
        repo = init_test_repo(tmp_path)
        (repo / ".orca" / "evidence").mkdir(parents=True)
        (repo / ".orca" / "evidence" / "old.json").write_text("{}", encoding="utf-8")
        run_git(repo, "add", ".orca/evidence/old.json")
        run_git(repo, "commit", "-m", "add evidence")

        # 추적 중인 파일 삭제
        staged = ["D\t.orca/evidence/old.json"]
        violations = check_orca_ignored_additions(repo, staged)
        assert violations == []

    def test_allows_tracked_orca_modification(self, tmp_path):
        """이미 추적 중인 .orca/ 파일 수정은 허용."""
        repo = init_test_repo(tmp_path)
        (repo / ".orca" / "capsules").mkdir(parents=True)
        (repo / ".orca" / "capsules" / "task_1" / "capsule.yaml").parent.mkdir(parents=True)
        (repo / ".orca" / "capsules" / "task_1" / "capsule.yaml").write_text(
            "schema: ORCA_TASK_CAPSULE_V2\n", encoding="utf-8"
        )
        run_git(repo, "add", ".orca/capsules/task_1/capsule.yaml")
        run_git(repo, "commit", "-m", "add capsule")

        # 추적 중인 파일 수정
        staged = ["M\t.orca/capsules/task_1/capsule.yaml"]
        violations = check_orca_ignored_additions(repo, staged)
        assert violations == []

    def test_allows_non_orca_paths(self, tmp_path):
        """.orca/ 밖의 경로는 검사 대상이 아님."""
        repo = init_test_repo(tmp_path)
        (repo / ".gitignore").write_text("ignored/\n", encoding="utf-8")
        run_git(repo, "add", ".gitignore")
        run_git(repo, "commit", "-m", "init")

        staged = ["A\tignored/file.txt"]
        violations = check_orca_ignored_additions(repo, staged)
        assert violations == []


class TestTestIntegrityViolations:
    """check_test_integrity_violations 테스트."""

    def _setup_repo_with_test(self, tmp_path, test_content: str) -> tuple[Path, Path]:
        """테스트 파일이 커밋된 저장소 준비."""
        repo = init_test_repo(tmp_path)
        test_file = repo / "tests" / "test_example.py"
        test_file.parent.mkdir(parents=True)
        test_file.write_text(test_content, encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")
        run_git(repo, "commit", "-m", "add test")
        return repo, test_file

    def test_rejects_assert_deletion(self, tmp_path):
        """assert 줄 삭제 거부."""
        original = """def test_something():
    result = 1 + 1
    assert result == 2
"""
        repo, test_file = self._setup_repo_with_test(tmp_path, original)

        # assert 줄 삭제
        modified = """def test_something():
    result = 1 + 1
"""
        test_file.write_text(modified, encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")

        staged = ["M\ttests/test_example.py"]
        violations = check_test_integrity_violations(repo, staged, [])
        assert len(violations) == 1
        assert "assert 줄 삭제" in violations[0]

    def test_rejects_pytest_mark_skip_addition(self, tmp_path):
        """pytest.mark.skip 추가 거부."""
        original = """def test_something():
    assert True
"""
        repo, test_file = self._setup_repo_with_test(tmp_path, original)

        # skip 마크 추가
        modified = """@pytest.mark.skip(reason="임시")
def test_something():
    assert True
"""
        test_file.write_text(modified, encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")

        staged = ["M\ttests/test_example.py"]
        violations = check_test_integrity_violations(repo, staged, [])
        assert len(violations) == 1
        assert "pytest.mark.skip" in violations[0]

    def test_rejects_pytest_mark_skipif_addition(self, tmp_path):
        """pytest.mark.skipif 추가 거부."""
        original = """def test_something():
    assert True
"""
        repo, test_file = self._setup_repo_with_test(tmp_path, original)

        modified = """@pytest.mark.skipif(True, reason="조건")
def test_something():
    assert True
"""
        test_file.write_text(modified, encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")

        staged = ["M\ttests/test_example.py"]
        violations = check_test_integrity_violations(repo, staged, [])
        assert len(violations) == 1
        assert "pytest.mark.skip" in violations[0]

    def test_rejects_pytest_mark_xfail_addition(self, tmp_path):
        """pytest.mark.xfail 추가 거부."""
        original = """def test_something():
    assert True
"""
        repo, test_file = self._setup_repo_with_test(tmp_path, original)

        modified = """@pytest.mark.xfail(reason="알려진 버그")
def test_something():
    assert True
"""
        test_file.write_text(modified, encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")

        staged = ["M\ttests/test_example.py"]
        violations = check_test_integrity_violations(repo, staged, [])
        assert len(violations) == 1
        assert "pytest.mark.skip" in violations[0]

    def test_rejects_test_function_deletion(self, tmp_path):
        """시험 함수 삭제 거부 (assert 삭제도 함께 감지됨)."""
        original = """def test_case_a():
    assert True

def test_case_b():
    assert False
"""
        repo, test_file = self._setup_repo_with_test(tmp_path, original)

        # test_case_b 삭제
        modified = """def test_case_a():
    assert True
"""
        test_file.write_text(modified, encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")

        staged = ["M\ttests/test_example.py"]
        violations = check_test_integrity_violations(repo, staged, [])
        # assert 삭제 + 함수 삭제 = 2건 감지
        assert len(violations) == 2
        assert any("assert 줄 삭제" in v for v in violations)
        assert any("시험 함수" in v and "test_case_b" in v for v in violations)

    def test_allows_test_function_rename(self, tmp_path):
        """본문이 동일한 시험 함수 이름 변경은 삭제로 오탐하지 않는다."""
        original = """def test_old_name():
    assert True
"""
        repo, test_file = self._setup_repo_with_test(tmp_path, original)

        modified = """def test_new_name():
    assert True
"""
        test_file.write_text(modified, encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")

        staged = ["M\ttests/test_example.py"]
        violations = check_test_integrity_violations(repo, staged, [])
        assert violations == []

    def test_allows_assert_strengthening(self, tmp_path):
        """단언 교체/강화는 삭제로 오탐하지 않는다."""
        original = """def test_something():
    result = 2
    assert result == 2
"""
        repo, test_file = self._setup_repo_with_test(tmp_path, original)

        modified = """def test_something():
    result = 2
    assert result == 2 and result > 0
    assert isinstance(result, int)
"""
        test_file.write_text(modified, encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")

        staged = ["M\ttests/test_example.py"]
        violations = check_test_integrity_violations(repo, staged, [])
        assert violations == []

    def test_rejects_assert_weakening_same_line_count(self, tmp_path):
        """assert 줄 수를 유지한 의미상 단언 약화 거부."""
        original = """def test_something():
    result = 3
    assert result == 3
"""
        repo, test_file = self._setup_repo_with_test(tmp_path, original)

        modified = """def test_something():
    result = 3
    assert True
"""
        test_file.write_text(modified, encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")

        staged = ["M\ttests/test_example.py"]
        violations = check_test_integrity_violations(repo, staged, [])
        assert any("단언 약화" in v for v in violations)

    def test_rejects_assert_comparison_weakening_same_line_count(self, tmp_path):
        """비자명한 비교식으로 약화(== -> >)한 경우도 거부한다."""
        original = """def test_something():
    result = 3
    assert result == 3
"""
        repo, test_file = self._setup_repo_with_test(tmp_path, original)

        modified = """def test_something():
    result = 3
    assert result > 0
"""
        test_file.write_text(modified, encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")

        staged = ["M\ttests/test_example.py"]
        violations = check_test_integrity_violations(repo, staged, [])
        assert any("단언 약화" in v for v in violations)

    def test_allows_comparison_strengthening(self, tmp_path):
        """비교식을 더 강한 비교식으로 바꾸는 것은 허용한다."""
        original = """def test_something():
    result = 3
    assert result > 0
"""
        repo, test_file = self._setup_repo_with_test(tmp_path, original)

        modified = """def test_something():
    result = 3
    assert result == 3
"""
        test_file.write_text(modified, encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")

        staged = ["M\ttests/test_example.py"]
        violations = check_test_integrity_violations(repo, staged, [])
        assert violations == []

    def test_rejects_imported_skip_alias_call_inside_body(self, tmp_path):
        """from pytest import skip as 별칭 후 별칭 호출도 거부한다."""
        original = """def test_something():
    assert True
"""
        repo, test_file = self._setup_repo_with_test(tmp_path, original)

        skip_call = "skip_test(" + '"임시 건너뜀")'
        modified = f"""from pytest import skip as skip_test

def test_something():
    {skip_call}
    assert True
"""
        test_file.write_text(modified, encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")

        staged = ["M\ttests/test_example.py"]
        violations = check_test_integrity_violations(repo, staged, [])
        assert any("skip" in v for v in violations)

    def test_rejects_pytest_skip_call_inside_body(self, tmp_path):
        """시험 함수 본문의 pytest.skip() 호출 추가를 거부한다."""
        original = """def test_something():
    assert True
"""
        repo, test_file = self._setup_repo_with_test(tmp_path, original)

        skip_call = "pytest." + 'skip("임시 건너뜀")'
        modified = f"""def test_something():
    {skip_call}
    assert True
"""
        test_file.write_text(modified, encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")

        staged = ["M\ttests/test_example.py"]
        violations = check_test_integrity_violations(repo, staged, [])
        assert len(violations) == 1
        assert "pytest.skip" in violations[0]

    def test_allows_tests_modifiable_declared(self, tmp_path):
        """tests_modifiable 에 선언된 파일은 허용."""
        original = """def test_something():
    assert True
"""
        repo, test_file = self._setup_repo_with_test(tmp_path, original)

        # assert 삭제
        modified = """def test_something():
    pass
"""
        test_file.write_text(modified, encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")

        staged = ["M\ttests/test_example.py"]
        violations = check_test_integrity_violations(repo, staged, ["tests/test_example.py"])
        assert violations == []

    def test_ignores_non_test_files(self, tmp_path):
        """tests/ 밖 파일은 검사 안 함."""
        repo = init_test_repo(tmp_path)
        src_file = repo / "src" / "main.py"
        src_file.parent.mkdir(parents=True)
        src_file.write_text("assert False\n", encoding="utf-8")
        run_git(repo, "add", "src/main.py")
        run_git(repo, "commit", "-m", "add src")

        src_file.write_text("pass\n", encoding="utf-8")
        run_git(repo, "add", "src/main.py")

        staged = ["M\tsrc/main.py"]
        violations = check_test_integrity_violations(repo, staged, [])
        assert violations == []

    def test_is_test_file_helper(self):
        """is_test_file 헬퍼 테스트."""
        assert is_test_file("tests/test_example.py") is True
        assert is_test_file("tests/unit/test_mod.py") is True
        assert is_test_file("tests/helper.py") is True
        assert is_test_file("src/test_example.py") is False
        assert is_test_file("tests/test_example.txt") is False


class TestCheckScopeIntegration:
    """check_scope 전체 통합 테스트."""

    def test_rejects_orca_ignored_addition_via_check_scope(self, tmp_path):
        """통합: .orca/ gitignored 추가 거부."""
        repo = init_test_repo(tmp_path)
        (repo / ".gitignore").write_text(".orca/evidence/\n", encoding="utf-8")
        run_git(repo, "add", ".gitignore")
        run_git(repo, "commit", "-m", "init")

        create_capsule(repo, allowed_write=[".orca/evidence/new.json"])

        # git add -f 시뮬레이션: staged 에 강제 추가
        (repo / ".orca" / "evidence").mkdir(parents=True)
        (repo / ".orca" / "evidence" / "new.json").write_text("{}", encoding="utf-8")
        run_git(repo, "add", "-f", ".orca/evidence/new.json")

        result = check_scope(repo, as_json=True)
        assert result == 1

    def test_allows_tracked_orca_deletion_via_check_scope(self, tmp_path):
        """통합: 추적 중인 .orca/ 파일 삭제 허용."""
        repo = init_test_repo(tmp_path)
        (repo / ".orca" / "evidence").mkdir(parents=True)
        (repo / ".orca" / "evidence" / "old.json").write_text("{}", encoding="utf-8")
        run_git(repo, "add", ".orca/evidence/old.json")
        run_git(repo, "commit", "-m", "add evidence")

        create_capsule(repo, allowed_write=[".orca/evidence/old.json"])

        # 삭제
        run_git(repo, "rm", "--cached", ".orca/evidence/old.json")

        result = check_scope(repo, as_json=True)
        assert result == 0

    def test_rejects_assert_deletion_via_check_scope(self, tmp_path):
        """통합: assert 삭제 거부."""
        repo = init_test_repo(tmp_path)
        test_file = repo / "tests" / "test_example.py"
        test_file.parent.mkdir(parents=True)
        test_file.write_text("def test_x():\n    assert True\n", encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")
        run_git(repo, "commit", "-m", "add test")

        create_capsule(repo, allowed_write=["tests/test_example.py"])

        test_file.write_text("def test_x():\n    pass\n", encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")

        result = check_scope(repo, as_json=True)
        assert result == 1

    def test_allows_tests_modifiable_via_check_scope(self, tmp_path):
        """통합: tests_modifiable 선언 시 허용."""
        repo = init_test_repo(tmp_path)
        test_file = repo / "tests" / "test_example.py"
        test_file.parent.mkdir(parents=True)
        test_file.write_text("def test_x():\n    assert True\n", encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")
        run_git(repo, "commit", "-m", "add test")

        create_capsule(
            repo,
            allowed_write=["tests/test_example.py"],
            tests_modifiable=["tests/test_example.py"],
        )

        test_file.write_text("def test_x():\n    pass\n", encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")

        result = check_scope(repo, as_json=True)
        assert result == 0


class TestCLI:
    """CLI 진입점 테스트."""

    def test_cli_with_json_output(self, tmp_path):
        """JSON 출력 모드 테스트."""
        repo = init_test_repo(tmp_path)
        (repo / ".gitignore").write_text(".orca/evidence/\n", encoding="utf-8")
        run_git(repo, "add", ".gitignore")
        run_git(repo, "commit", "-m", "init")

        create_capsule(repo, allowed_write=[".orca/evidence/new.json"])

        (repo / ".orca" / "evidence").mkdir(parents=True)
        (repo / ".orca" / "evidence" / "new.json").write_text("{}", encoding="utf-8")
        run_git(repo, "add", "-f", ".orca/evidence/new.json")

        # CLI 실행
        proc = subprocess.run(  # noqa: S603
            [sys.executable, "scripts/orca_scope_guard.py", "--repo", str(repo), "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert proc.returncode == 1
        data = json.loads(proc.stdout)
        assert data["ok"] is False
        assert data["error"] == "orca_ignored_addition_forbidden"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
