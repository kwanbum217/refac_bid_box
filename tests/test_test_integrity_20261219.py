#!/usr/bin/env python3
"""
tests/test_test_integrity_20261219.py

test_integrity_check.py 테스트:
- --base ref 기준 diff 에서 기존 시험 파일 무결성 위반 탐지
- assert 줄 삭제, pytest.mark.skip/skipif/xfail 추가, 시험 함수 삭제 거부
- tests_modifiable 선언 파일 허용
- CLI JSON 출력 검증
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


def _integrity_module():
    """기준 코드에는 새 스크립트가 없으므로 import 를 시험 실행 시점까지 미룬다."""
    from scripts import test_integrity_check

    return test_integrity_check


def check_test_integrity_violations(*args, **kwargs):
    return _integrity_module().check_test_integrity_violations(*args, **kwargs)


def get_capsule_tests_modifiable(*args, **kwargs):
    return _integrity_module().get_capsule_tests_modifiable(*args, **kwargs)


def get_diff_files(*args, **kwargs):
    return _integrity_module().get_diff_files(*args, **kwargs)


def get_file_diff(*args, **kwargs):
    return _integrity_module().get_file_diff(*args, **kwargs)


def is_test_file(*args, **kwargs):
    return _integrity_module().is_test_file(*args, **kwargs)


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


def create_capsule(repo: Path, tests_modifiable: list[str] | None = None) -> Path:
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
        '  - "tests/test_example.py"',
    ]
    if tests_modifiable:
        lines.append("tests_modifiable:")
        for path in tests_modifiable:
            lines.append(f'  - "{path}"')

    capsule_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    run_git(repo, "config", "orca.capsule", str(capsule_path.relative_to(repo)))
    return capsule_path


class TestHelpers:
    """헬퍼 함수 테스트."""

    def test_is_test_file(self):
        assert is_test_file("tests/test_example.py") is True
        assert is_test_file("tests/unit/test_mod.py") is True
        assert is_test_file("tests/helper.py") is True
        assert is_test_file("src/test_example.py") is False
        assert is_test_file("tests/test_example.txt") is False

    def test_get_capsule_tests_modifiable(self, tmp_path):
        repo = init_test_repo(tmp_path)
        create_capsule(repo, tests_modifiable=["tests/test_a.py", "tests/test_b.py"])

        modifiable = get_capsule_tests_modifiable(None, repo)
        assert set(modifiable) == {"tests/test_a.py", "tests/test_b.py"}

    def test_get_capsule_tests_modifiable_no_capsule(self, tmp_path):
        repo = init_test_repo(tmp_path)
        modifiable = get_capsule_tests_modifiable(None, repo)
        assert modifiable == []


class TestDiffHelpers:
    """Diff 관련 헬퍼 테스트."""

    def test_get_diff_files(self, tmp_path):
        repo = init_test_repo(tmp_path)
        (repo / "file1.txt").write_text("a", encoding="utf-8")
        run_git(repo, "add", "file1.txt")
        run_git(repo, "commit", "-m", "init")

        (repo / "file2.txt").write_text("b", encoding="utf-8")
        run_git(repo, "add", "file2.txt")
        run_git(repo, "commit", "-m", "add file2")

        files = get_diff_files(repo, "HEAD~1")
        assert "file2.txt" in files

    def test_get_file_diff(self, tmp_path):
        repo = init_test_repo(tmp_path)
        test_file = repo / "tests" / "test_example.py"
        test_file.parent.mkdir(parents=True)
        test_file.write_text("def test_x():\n    assert True\n", encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")
        run_git(repo, "commit", "-m", "add test")

        test_file.write_text("def test_x():\n    pass\n", encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")
        run_git(repo, "commit", "-m", "modify test")

        diff = get_file_diff(repo, "HEAD~1", "tests/test_example.py")
        assert "-    assert True" in diff
        assert "+    pass" in diff


class TestCheckTestIntegrityViolations:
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

    def test_detects_assert_deletion(self, tmp_path):
        """assert 줄 삭제 탐지."""
        original = """def test_something():
    result = 1 + 1
    assert result == 2
"""
        repo, test_file = self._setup_repo_with_test(tmp_path, original)

        modified = """def test_something():
    result = 1 + 1
"""
        test_file.write_text(modified, encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")
        run_git(repo, "commit", "-m", "modify test")

        changed = get_diff_files(repo, "HEAD~1")
        violations = check_test_integrity_violations(repo, "HEAD~1", changed, [])
        assert len(violations) == 1
        assert "assert 줄 삭제" in violations[0]

    def test_detects_pytest_mark_skip_addition(self, tmp_path):
        """pytest.mark.skip 추가 탐지."""
        original = """def test_something():
    assert True
"""
        repo, test_file = self._setup_repo_with_test(tmp_path, original)

        modified = """@pytest.mark.skip(reason="임시")
def test_something():
    assert True
"""
        test_file.write_text(modified, encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")
        run_git(repo, "commit", "-m", "add skip")

        changed = get_diff_files(repo, "HEAD~1")
        violations = check_test_integrity_violations(repo, "HEAD~1", changed, [])
        assert len(violations) == 1
        assert "pytest.mark.skip" in violations[0]

    def test_detects_pytest_mark_skipif_addition(self, tmp_path):
        """pytest.mark.skipif 추가 탐지."""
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
        run_git(repo, "commit", "-m", "add skipif")

        changed = get_diff_files(repo, "HEAD~1")
        violations = check_test_integrity_violations(repo, "HEAD~1", changed, [])
        assert len(violations) == 1
        assert "pytest.mark.skip" in violations[0]

    def test_detects_pytest_mark_xfail_addition(self, tmp_path):
        """pytest.mark.xfail 추가 탐지."""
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
        run_git(repo, "commit", "-m", "add xfail")

        changed = get_diff_files(repo, "HEAD~1")
        violations = check_test_integrity_violations(repo, "HEAD~1", changed, [])
        assert len(violations) == 1
        assert "pytest.mark.skip" in violations[0]

    def test_detects_test_function_deletion(self, tmp_path):
        """시험 함수 삭제 탐지 (assert 삭제도 함께 감지됨)."""
        original = """def test_case_a():
    assert True

def test_case_b():
    assert False
"""
        repo, test_file = self._setup_repo_with_test(tmp_path, original)

        modified = """def test_case_a():
    assert True
"""
        test_file.write_text(modified, encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")
        run_git(repo, "commit", "-m", "delete test_case_b")

        changed = get_diff_files(repo, "HEAD~1")
        violations = check_test_integrity_violations(repo, "HEAD~1", changed, [])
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
        run_git(repo, "commit", "-m", "rename test")

        changed = get_diff_files(repo, "HEAD~1")
        violations = check_test_integrity_violations(repo, "HEAD~1", changed, [])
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
        run_git(repo, "commit", "-m", "strengthen assert")

        changed = get_diff_files(repo, "HEAD~1")
        violations = check_test_integrity_violations(repo, "HEAD~1", changed, [])
        assert violations == []

    def test_detects_assert_weakening_same_line_count(self, tmp_path):
        """assert 줄 수를 유지한 의미상 단언 약화 탐지."""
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
        run_git(repo, "commit", "-m", "weaken assert")

        changed = get_diff_files(repo, "HEAD~1")
        violations = check_test_integrity_violations(repo, "HEAD~1", changed, [])
        assert any("단언 약화" in v for v in violations)

    def test_detects_assert_comparison_weakening_same_line_count(self, tmp_path):
        """비자명한 비교식으로 약화(== -> >)한 경우도 탐지한다."""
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
        run_git(repo, "commit", "-m", "weaken comparison")

        changed = get_diff_files(repo, "HEAD~1")
        violations = check_test_integrity_violations(repo, "HEAD~1", changed, [])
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
        run_git(repo, "commit", "-m", "strengthen comparison")

        changed = get_diff_files(repo, "HEAD~1")
        violations = check_test_integrity_violations(repo, "HEAD~1", changed, [])
        assert violations == []

    def test_detects_imported_skip_alias_call_inside_body(self, tmp_path):
        """from pytest import skip as 별칭 후 별칭 호출도 탐지한다."""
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
        run_git(repo, "commit", "-m", "add imported skip call")

        changed = get_diff_files(repo, "HEAD~1")
        violations = check_test_integrity_violations(repo, "HEAD~1", changed, [])
        assert any("skip" in v for v in violations)

    def test_detects_imported_xfail_call_inside_body(self, tmp_path):
        """from pytest import xfail 후 비수식 호출도 탐지한다."""
        original = """def test_something():
    assert True
"""
        repo, test_file = self._setup_repo_with_test(tmp_path, original)

        xfail_call = "xfail(" + '"알려진 버그")'
        modified = f"""from pytest import xfail

def test_something():
    {xfail_call}
    assert True
"""
        test_file.write_text(modified, encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")
        run_git(repo, "commit", "-m", "add imported xfail call")

        changed = get_diff_files(repo, "HEAD~1")
        violations = check_test_integrity_violations(repo, "HEAD~1", changed, [])
        assert any("skip" in v for v in violations)

    def test_detects_pytest_skip_call_inside_body(self, tmp_path):
        """시험 함수 본문의 pytest.skip() 호출 추가를 탐지한다."""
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
        run_git(repo, "commit", "-m", "add runtime skip")

        changed = get_diff_files(repo, "HEAD~1")
        violations = check_test_integrity_violations(repo, "HEAD~1", changed, [])
        assert len(violations) == 1
        assert "pytest.skip" in violations[0]

    def test_allows_tests_modifiable_declared(self, tmp_path):
        """tests_modifiable 선언 시 허용."""
        original = """def test_something():
    assert True
"""
        repo, test_file = self._setup_repo_with_test(tmp_path, original)

        modified = """def test_something():
    pass
"""
        test_file.write_text(modified, encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")
        run_git(repo, "commit", "-m", "modify test")

        changed = get_diff_files(repo, "HEAD~1")
        violations = check_test_integrity_violations(
            repo, "HEAD~1", changed, ["tests/test_example.py"]
        )
        assert violations == []

    def test_ignores_non_test_files(self, tmp_path):
        """tests/ 밖 파일 무시."""
        repo = init_test_repo(tmp_path)
        src_file = repo / "src" / "main.py"
        src_file.parent.mkdir(parents=True)
        src_file.write_text("assert False\n", encoding="utf-8")
        run_git(repo, "add", "src/main.py")
        run_git(repo, "commit", "-m", "add src")

        src_file.write_text("pass\n", encoding="utf-8")
        run_git(repo, "add", "src/main.py")
        run_git(repo, "commit", "-m", "modify src")

        changed = get_diff_files(repo, "HEAD~1")
        violations = check_test_integrity_violations(repo, "HEAD~1", changed, [])
        assert violations == []


class TestCLI:
    """CLI 진입점 테스트."""

    def test_cli_passes_when_clean(self, tmp_path):
        """위반 없을 때 통과."""
        repo = init_test_repo(tmp_path)
        create_capsule(repo)

        test_file = repo / "tests" / "test_example.py"
        test_file.parent.mkdir(parents=True)
        test_file.write_text("def test_x():\n    assert True\n", encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")
        run_git(repo, "commit", "-m", "add test")

        # 수정 없이 새 파일 추가
        (repo / "src" / "new.py").parent.mkdir(parents=True)
        (repo / "src" / "new.py").write_text("print('hi')", encoding="utf-8")
        run_git(repo, "add", "src/new.py")
        run_git(repo, "commit", "-m", "add src")

        proc = subprocess.run(  # noqa: S603
            [
                sys.executable,
                "scripts/test_integrity_check.py",
                "--base",
                "HEAD~1",
                "--repo",
                str(repo),
                "--json",
            ],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0
        data = json.loads(proc.stdout)
        assert data["ok"] is True

    def test_cli_fails_on_assert_deletion(self, tmp_path):
        """assert 삭제 시 실패."""
        repo = init_test_repo(tmp_path)
        create_capsule(repo)

        test_file = repo / "tests" / "test_example.py"
        test_file.parent.mkdir(parents=True)
        test_file.write_text("def test_x():\n    assert True\n", encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")
        run_git(repo, "commit", "-m", "add test")

        test_file.write_text("def test_x():\n    pass\n", encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")
        run_git(repo, "commit", "-m", "remove assert")

        proc = subprocess.run(  # noqa: S603
            [
                sys.executable,
                "scripts/test_integrity_check.py",
                "--base",
                "HEAD~1",
                "--repo",
                str(repo),
                "--json",
            ],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 1
        data = json.loads(proc.stdout)
        assert data["ok"] is False
        assert data["error"] == "test_integrity_violation"
        assert any("assert 줄 삭제" in v for v in data["violations"])

    def test_cli_fails_on_skip_addition(self, tmp_path):
        """skip 마크 추가 시 실패."""
        repo = init_test_repo(tmp_path)
        create_capsule(repo)

        test_file = repo / "tests" / "test_example.py"
        test_file.parent.mkdir(parents=True)
        test_file.write_text("def test_x():\n    assert True\n", encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")
        run_git(repo, "commit", "-m", "add test")

        test_file.write_text(
            "@pytest.mark.skip(reason='temp')\ndef test_x():\n    assert True\n", encoding="utf-8"
        )
        run_git(repo, "add", "tests/test_example.py")
        run_git(repo, "commit", "-m", "add skip")

        proc = subprocess.run(  # noqa: S603
            [
                sys.executable,
                "scripts/test_integrity_check.py",
                "--base",
                "HEAD~1",
                "--repo",
                str(repo),
                "--json",
            ],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 1
        data = json.loads(proc.stdout)
        assert data["ok"] is False
        assert any("pytest.mark.skip" in v for v in data["violations"])

    def test_cli_passes_with_tests_modifiable(self, tmp_path):
        """tests_modifiable 선언 시 통과."""
        repo = init_test_repo(tmp_path)
        create_capsule(repo, tests_modifiable=["tests/test_example.py"])

        test_file = repo / "tests" / "test_example.py"
        test_file.parent.mkdir(parents=True)
        test_file.write_text("def test_x():\n    assert True\n", encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")
        run_git(repo, "commit", "-m", "add test")

        test_file.write_text("def test_x():\n    pass\n", encoding="utf-8")
        run_git(repo, "add", "tests/test_example.py")
        run_git(repo, "commit", "-m", "remove assert")

        proc = subprocess.run(  # noqa: S603
            [
                sys.executable,
                "scripts/test_integrity_check.py",
                "--base",
                "HEAD~1",
                "--repo",
                str(repo),
                "--json",
            ],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0
        data = json.loads(proc.stdout)
        assert data["ok"] is True

    def test_cli_no_changes(self, tmp_path):
        """변경사항 없을 때 통과."""
        repo = init_test_repo(tmp_path)
        create_capsule(repo)
        (repo / "README.md").write_text("# Test", encoding="utf-8")
        run_git(repo, "add", "README.md")
        run_git(repo, "commit", "-m", "init")

        proc = subprocess.run(  # noqa: S603
            [
                sys.executable,
                "scripts/test_integrity_check.py",
                "--base",
                "HEAD",
                "--repo",
                str(repo),
                "--json",
            ],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0
        data = json.loads(proc.stdout)
        assert data["ok"] is True
        assert data["changed_files"] == []


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
