#!/usr/bin/env python3
"""
scripts/orca_scope_guard.py

Git pre-commit 스코프 가드.
워크트리의 Git 설정(orca.capsule)에 기록된 활성 Task Capsule 을 읽고,
staged 상태의 파일들이 allowed_write_files 범위 내에 있는지 fail-closed 로 검사합니다.

규칙:
  1. Capsule 설정이 없는 일반 개발 커밋은 검사를 통과합니다 (기존 동작 유지).
  2. Capsule 경로가 설정되었으나 파일이 없거나 파싱 불가하면 fail-closed 로 커밋을 거부합니다.
  3. allowed_write_files 가 비어 있는 읽기 전용 Task 는 모든 tracked staged 변경을 거부합니다.
  4. allowed_write_files 범위를 벗어난 파일이 staged 되어 있으면 커밋을 거부합니다.
  5. .orca/ 아래 git check-ignore 무시 대상 파일의 강제 추가(git add -f)를 거부합니다.
     이미 추적 중인 파일의 삭제(git rm --cached)는 허용합니다.
  6. 기존 tests/ 파일의 assert 줄 삭제, pytest.mark.skip·skipif·xfail 추가,
     시험 함수 삭제를 거부합니다. Capsule tests_modifiable: [경로] 선언 파일만 통과합니다.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess  # nosec B404 - git 명령 실행용으로만 subprocess 를 가져옵니다
import sys
from pathlib import Path

try:
    from scripts.orca_contract import (
        load_capsule,
        parse_capsule_list,
        parse_capsule_scalar,
        write_scope_excess,
    )
except (ModuleNotFoundError, ImportError):
    _repo_root = Path(__file__).resolve().parent.parent
    if str(_repo_root) not in sys.path:
        sys.path.insert(0, str(_repo_root))
    from scripts.orca_contract import (
        load_capsule,
        parse_capsule_list,
        parse_capsule_scalar,
        write_scope_excess,
    )


def get_git_config_capsule(repo: Path) -> str | None:
    """Git 설정에서 활성 Capsule 경로를 조회합니다."""
    try:
        proc = subprocess.run(  # nosec B603 B607 - git config 를 shell 없이 고정 인자로 실행합니다
            ["git", "-C", str(repo), "config", "--get", "orca.capsule"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except (subprocess.SubprocessError, OSError):
        pass
    return None


def get_staged_files(repo: Path) -> list[str]:
    """Git staged 파일 목록을 반환합니다 (상태 포함: A=추가, M=수정, D=삭제, R=이름변경)."""
    try:
        proc = subprocess.run(  # nosec B603 B607 - git diff 를 shell 없이 고정 인자로 실행합니다
            ["git", "-C", str(repo), "diff", "--cached", "--name-status"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            result = []
            for line in proc.stdout.splitlines():
                line = line.strip()
                if not line:
                    continue
                parts = line.split("\t", 1)
                if len(parts) == 2:
                    status, path = parts
                    result.append(f"{status}\t{path}")
                else:
                    result.append(line)
            return result
    except (subprocess.SubprocessError, OSError):
        pass
    return []


def get_staged_file_paths(repo: Path) -> list[str]:
    """Git staged 파일 경로만 반환합니다 (상태 제외)."""
    try:
        proc = subprocess.run(  # nosec B603 B607
            ["git", "-C", str(repo), "diff", "--cached", "--name-only"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            return [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    except (subprocess.SubprocessError, OSError):
        pass
    return []


def is_git_ignored(repo: Path, path: str) -> bool:
    """파일이 .gitignore 규칙에 의해 무시되는지 git check-ignore 로 확인합니다.

    --no-index 를 쓰는 이유: 강제 추가(git add -f)된 파일은 이미 인덱스에 있어
    기본 check-ignore 가 무시 대상으로 보지 않기 때문입니다.
    """
    try:
        proc = subprocess.run(  # nosec B603 B607
            ["git", "-C", str(repo), "check-ignore", "--no-index", "-q", "--", path],
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode == 0
    except (subprocess.SubprocessError, OSError):
        return False


def is_tracked_file(repo: Path, path: str) -> bool:
    """파일이 이미 Git 인덱스에 있는지 확인합니다 (staged 포함)."""
    try:
        proc = subprocess.run(  # nosec B603 B607
            ["git", "-C", str(repo), "ls-files", "--error-unmatch", path],
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode == 0
    except (subprocess.SubprocessError, OSError):
        return False


def is_committed_file(repo: Path, path: str) -> bool:
    """파일이 HEAD 커밋에 이미 커밋되어 있는지 확인합니다."""
    try:
        proc = subprocess.run(  # nosec B603 B607
            ["git", "-C", str(repo), "ls-tree", "-r", "HEAD", "--name-only", path],
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode == 0 and path in proc.stdout
    except (subprocess.SubprocessError, OSError):
        return False


def check_orca_ignored_additions(repo: Path, staged_files: list[str]) -> list[str]:
    """
    .orca/ 아래 git check-ignore 무시 대상 파일의 강제 추가을 검사합니다.
    이미 커밋된 파일(HEAD에 존재)의 삭제/수정은 허용합니다.
    """
    violations = []
    for entry in staged_files:
        # 상태와 경로 분리
        if "\t" in entry:
            status, path = entry.split("\t", 1)
        else:
            # name-only 형식인 경우
            path = entry
            status = "?"

        # .orca/ 경로가 아니면 건너뜀
        if not path.startswith(".orca/"):
            continue

        # 삭제(D)는 허용 (이미 커밋된 파일 제거)
        if status == "D":
            continue

        # 이미 커밋된 파일의 수정/이름변경은 허용
        if is_committed_file(repo, path):
            continue

        # 새로 추가되는 파일(A, ?? 등)이 gitignore 대상인지 확인
        if is_git_ignored(repo, path):
            violations.append(f"{path} (gitignored .orca/ 파일 강제 추가 시도)")

    return violations


# --- Test Integrity Protection ---

# assert 문 패턴 (단순화: assert 로 시작하는 줄)
ASSERT_PATTERN = re.compile(r"^\s*assert\s+")

# pytest.mark.skip/skipif/xfail 패턴
PYTEST_MARK_SKIP_PATTERN = re.compile(r"@pytest\.mark\.(skip|skipif|xfail)\s*\([^)]*\)")
PYTEST_MARK_SKIP_DECORATOR_PATTERN = re.compile(r"^\s*@pytest\.mark\.(skip|skipif|xfail)\b")

# 시험 함수 패턴 (def test_* 또는 async def test_*)
TEST_FUNC_PATTERN = re.compile(r"^\s*(?:async\s+)?def\s+(test_\w+)")

# 클래스 내 메서드도 포함 (class Test* 내의 def test_*)
CLASS_TEST_FUNC_PATTERN = re.compile(r"^\s+(?:async\s+)?def\s+(test_\w+)")


def get_staged_diff(repo: Path, path: str) -> str:
    """staged 파일의 diff 내용을 반환합니다."""
    try:
        proc = subprocess.run(  # nosec B603 B607
            ["git", "-C", str(repo), "diff", "--cached", "--", path],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout
    except (subprocess.SubprocessError, OSError):
        pass
    return ""


def is_test_file(path: str) -> bool:
    """파일이 tests/ 아래의 시험 파일인지 확인합니다."""
    return path.startswith("tests/") and path.endswith(".py")


def check_test_integrity_violations(
    repo: Path,
    staged_files: list[str],
    tests_modifiable: list[str],
) -> list[str]:
    """
    기존 tests/ 파일의 무결성 위반을 검사합니다.
    - assert 줄 삭제
    - pytest.mark.skip/skipif/xfail 추가
    - 시험 함수 삭제
    tests_modifiable 에 선언된 파일은 통과시킵니다.
    """
    violations = []

    # tests_modifiable 정규화 (경로 구분자 통일)
    modifiable_set = {p.replace("\\", "/") for p in tests_modifiable}

    for entry in staged_files:
        if "\t" in entry:
            status, path = entry.split("\t", 1)
        else:
            status, path = "", entry

        # 새로 추가된 시험 파일은 기존 시험 보호 대상이 아니다
        if status == "A":
            continue

        # tests/ 아래 .py 파일만 검사
        if not is_test_file(path):
            continue

        # tests_modifiable 에 선언된 파일은 건너뜀
        if path in modifiable_set:
            continue

        diff = get_staged_diff(repo, path)
        if not diff:
            continue

        # diff 파싱: 삭제된 줄(-)과 추가된 줄(+) 분석
        deleted_lines = []
        added_lines = []

        for line in diff.splitlines():
            if line.startswith("---") or line.startswith("+++") or line.startswith("@@"):
                continue
            if line.startswith("-"):
                deleted_lines.append(line[1:])
            elif line.startswith("+"):
                added_lines.append(line[1:])

        # 1. assert 줄 삭제 검사
        for deleted in deleted_lines:
            if ASSERT_PATTERN.match(deleted):
                violations.append(f"{path}: assert 줄 삭제 감지 - '{deleted.strip()}'")
                break  # 파일당 하나만 보고

        # 2. pytest.mark.skip/skipif/xfail 추가 검사
        for added in added_lines:
            if PYTEST_MARK_SKIP_PATTERN.search(added) or PYTEST_MARK_SKIP_DECORATOR_PATTERN.match(
                added
            ):
                violations.append(
                    f"{path}: pytest.mark.skip/skipif/xfail 추가 감지 - '{added.strip()}'"
                )
                break

        # 3. 시험 함수 삭제 검사 (삭제된 줄에서 test_ 함수 정의가 사라진 경우)
        # diff 에서 함수 정의 줄이 삭제되었는지 확인
        deleted_test_funcs = []
        for deleted in deleted_lines:
            match = TEST_FUNC_PATTERN.match(deleted)
            if match:
                deleted_test_funcs.append(match.group(1))
            match = CLASS_TEST_FUNC_PATTERN.match(deleted)
            if match:
                deleted_test_funcs.append(match.group(1))

        # 추가된 줄에도 같은 함수 이름이 없으면 진짜 삭제로 간주
        added_test_funcs = set()
        for added in added_lines:
            match = TEST_FUNC_PATTERN.match(added)
            if match:
                added_test_funcs.add(match.group(1))
            match = CLASS_TEST_FUNC_PATTERN.match(added)
            if match:
                added_test_funcs.add(match.group(1))

        for func_name in deleted_test_funcs:
            if func_name not in added_test_funcs:
                violations.append(f"{path}: 시험 함수 '{func_name}' 삭제 감지")
                break

    return violations


def check_scope(
    repo: Path,
    explicit_capsule: str | Path | None = None,
    as_json: bool = False,
) -> int:
    """staged 파일들의 스코프 허용 여부를 검증합니다."""
    repo = repo.resolve()
    capsule_path_str = str(explicit_capsule) if explicit_capsule else get_git_config_capsule(repo)

    # 1. Capsule 설정이 없는 일반 커밋은 검사 통과
    if not capsule_path_str:
        if as_json:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "active_capsule": None,
                        "message": "Capsule 설정이 없어 일반 커밋으로 허용합니다.",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 0

    capsule_file = Path(capsule_path_str)
    if not capsule_file.is_absolute():
        capsule_file = (repo / capsule_file).resolve()

    # 2. Capsule 경로가 지정되었으나 파일이 없거나 파싱 불가 시 fail-closed
    if not capsule_file.is_file():
        err_msg = f"설정된 Capsule 파일을 찾을 수 없습니다: {capsule_path_str} ({capsule_file})"
        sys.stderr.write(f"오류 [orca_scope_guard]: {err_msg}\n")
        if as_json:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "origin": "capsule_spec_error",
                        "error": "capsule_file_not_found",
                        "reason": err_msg,
                        "capsule_path": capsule_path_str,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 1

    try:
        capsule_text = load_capsule(capsule_file)
        schema = parse_capsule_scalar(capsule_text, "schema")
        if schema != "ORCA_TASK_CAPSULE_V2":
            raise ValueError(f"유효한 Capsule 스키마가 아닙니다 (schema={schema})")
        allowed_write = parse_capsule_list(capsule_text, "allowed_write_files")
        tests_modifiable = parse_capsule_list(capsule_text, "tests_modifiable")
    except Exception as exc:
        err_msg = f"Capsule 파일 로드 또는 파싱 실패: {exc}"
        sys.stderr.write(f"오류 [orca_scope_guard]: {err_msg}\n")
        if as_json:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "origin": "capsule_spec_error",
                        "error": "capsule_parse_failed",
                        "reason": err_msg,
                        "capsule_path": str(capsule_file),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 1

    staged_files = get_staged_files(repo)
    if not staged_files:
        if as_json:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "active_capsule": str(capsule_file),
                        "staged_files": [],
                        "message": "staged 파일이 없습니다.",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 0

    # 3. 읽기 전용 Task (allowed_write_files 가 빈 목록)
    if not allowed_write:
        staged_paths = [f.split("\t", 1)[-1] for f in staged_files]
        err_msg = (
            "읽기 전용 Task(allowed_write_files 가 비어 있음)에서는 변경사항을 커밋할 수 없습니다.\n"
            f"  staged 파일 ({len(staged_files)}개): {', '.join(staged_paths)}"
        )
        sys.stderr.write(f"오류 [orca_scope_guard]: {err_msg}\n")
        if as_json:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "origin": "worker_scope_violation",
                        "error": "readonly_task_commit_forbidden",
                        "reason": err_msg,
                        "staged_files": [f.split("\t", 1)[-1] for f in staged_files],
                        "allowed_write_files": [],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 1

    # 4. 쓰기 범위 초과 파일 검사
    # allowed_write_files 검사는 경로만 사용 (상태 무시)
    staged_paths = [f.split("\t", 1)[-1] for f in staged_files]
    excess = write_scope_excess(staged_paths, allowed_write)
    if excess:
        err_msg = (
            f"허용된 쓰기 범위(allowed_write_files) 밖의 파일이 staged 되었습니다.\n"
            f"  위반 파일 ({len(excess)}개): {', '.join(excess)}\n"
            f"  허용된 범위: {', '.join(allowed_write)}"
        )
        sys.stderr.write(f"오류 [orca_scope_guard]: {err_msg}\n")
        if as_json:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "origin": "worker_scope_violation",
                        "error": "staged_files_out_of_scope",
                        "reason": err_msg,
                        "violations": excess,
                        "staged_files": staged_paths,
                        "allowed_write_files": allowed_write,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 1

    # 5. .orca/ gitignored 강제 추가 거부 (삭제는 허용)
    orca_ignored_violations = check_orca_ignored_additions(repo, staged_files)
    if orca_ignored_violations:
        err_msg = (
            f".orca/ 아래 gitignore 대상 파일의 강제 추가가 감지되었습니다.\n"
            f"  위반 파일 ({len(orca_ignored_violations)}개): {', '.join(orca_ignored_violations)}\n"
            f"  이미 추적 중인 파일의 삭제(git rm --cached)는 허용됩니다."
        )
        sys.stderr.write(f"오류 [orca_scope_guard]: {err_msg}\n")
        if as_json:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "origin": "worker_scope_violation",
                        "error": "orca_ignored_addition_forbidden",
                        "reason": err_msg,
                        "violations": orca_ignored_violations,
                        "staged_files": staged_paths,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 1

    # 6. 기존 시험 무결성 보호
    test_integrity_violations = check_test_integrity_violations(
        repo, staged_files, tests_modifiable
    )
    if test_integrity_violations:
        err_msg = (
            f"기존 시험 파일 무결성 위반이 감지되었습니다.\n"
            f"  위반 사항 ({len(test_integrity_violations)}개):\n"
            f"  " + "\n  ".join(test_integrity_violations) + "\n"
            "  Capsule 에 tests_modifiable: [경로] 로 선언한 파일만 수정 가능합니다."
        )
        sys.stderr.write(f"오류 [orca_scope_guard]: {err_msg}\n")
        if as_json:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "origin": "worker_scope_violation",
                        "error": "test_integrity_violation",
                        "reason": err_msg,
                        "violations": test_integrity_violations,
                        "staged_files": staged_paths,
                        "tests_modifiable": tests_modifiable,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 1

    if as_json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "active_capsule": str(capsule_file),
                    "staged_files": staged_paths,
                    "allowed_write_files": allowed_write,
                    "tests_modifiable": tests_modifiable,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Orca Worktree Scope Guard")
    parser.add_argument(
        "--capsule", help="활성 Capsule YAML 경로 (미지정 시 git config orca.capsule 조회)"
    )
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Git 저장소/워크트리 경로")
    parser.add_argument("--json", action="store_true", help="JSON 출력")

    args = parser.parse_args(argv)
    return check_scope(
        repo=args.repo,
        explicit_capsule=args.capsule,
        as_json=args.json,
    )


if __name__ == "__main__":
    raise SystemExit(main())
