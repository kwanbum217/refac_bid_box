#!/usr/bin/env python3
"""
scripts/test_integrity_check.py

기존 시험 보호 무결성 검사 (CI 용).
- --base <ref> 기준 커밋과의 diff 에서 기존 tests/ 파일의 변경을 검사합니다.
- assert 줄 삭제, pytest.mark.skip/skipif/xfail 추가, 시험 함수 삭제를 탐지합니다.
- Capsule 의 tests_modifiable: [경로] 에 선언된 파일은 허용합니다.
- pre-commit 훅(orca_scope_guard.py)과 같은 판정 로직을 공유합니다.

사용법:
    python3 scripts/test_integrity_check.py --base main
    python3 scripts/test_integrity_check.py --base main --json

환경 변수:
    CAPSULE_PATH: 검사할 Capsule 파일 경로 (미지정 시 git config orca.capsule 조회)

셸 편집으로 pre-commit 훅을 우회해도 CI 단계에서 이 스크립트가 잡습니다.
docs/ops/test_integrity.md 참고.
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
    )
except (ModuleNotFoundError, ImportError):
    _repo_root = Path(__file__).resolve().parent.parent
    if str(_repo_root) not in sys.path:
        sys.path.insert(0, str(_repo_root))
    from scripts.orca_contract import (
        load_capsule,
        parse_capsule_list,
        parse_capsule_scalar,
    )


# --- Test Integrity Patterns (orca_scope_guard.py 와 동일) ---

# assert 문 패턴
ASSERT_PATTERN = re.compile(r"^\s*assert\s+")

# pytest.mark.skip/skipif/xfail 패턴
PYTEST_MARK_SKIP_PATTERN = re.compile(r"@pytest\.mark\.(skip|skipif|xfail)\s*\([^)]*\)")
PYTEST_MARK_SKIP_DECORATOR_PATTERN = re.compile(r"^\s*@pytest\.mark\.(skip|skipif|xfail)\b")

# 시험 함수 패턴
TEST_FUNC_PATTERN = re.compile(r"^\s*(?:async\s+)?def\s+(test_\w+)")
CLASS_TEST_FUNC_PATTERN = re.compile(r"^\s+(?:async\s+)?def\s+(test_\w+)")


def get_git_config_capsule(repo: Path) -> str | None:
    """Git 설정에서 활성 Capsule 경로를 조회합니다."""
    try:
        proc = subprocess.run(  # nosec B603 B607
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


def get_capsule_tests_modifiable(capsule_path: str | Path | None, repo: Path) -> list[str]:
    """Capsule 에서 tests_modifiable 목록을 읽습니다."""
    if not capsule_path:
        capsule_path = get_git_config_capsule(repo)

    if not capsule_path:
        return []

    capsule_file = Path(capsule_path)
    if not capsule_file.is_absolute():
        capsule_file = (repo / capsule_file).resolve()

    if not capsule_file.is_file():
        return []

    try:
        capsule_text = load_capsule(capsule_file)
        schema = parse_capsule_scalar(capsule_text, "schema")
        if schema != "ORCA_TASK_CAPSULE_V2":
            return []
        return parse_capsule_list(capsule_text, "tests_modifiable")
    except Exception:
        return []


def get_diff_files(repo: Path, base_ref: str) -> list[str]:
    """base_ref 와 HEAD 사이의 변경된 파일 목록을 반환합니다."""
    try:
        proc = subprocess.run(  # nosec B603 B607
            ["git", "-C", str(repo), "diff", "--name-only", f"{base_ref}...HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            return [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    except (subprocess.SubprocessError, OSError):
        pass
    return []


def get_file_diff(repo: Path, base_ref: str, path: str) -> str:
    """특정 파일의 diff 내용을 반환합니다 (base_ref...HEAD)."""
    try:
        proc = subprocess.run(  # nosec B603 B607
            ["git", "-C", str(repo), "diff", f"{base_ref}...HEAD", "--", path],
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


def is_new_file(repo: Path, base_ref: str, path: str) -> bool:
    """base_ref 에 존재하지 않는 새 파일인지 확인합니다."""
    try:
        proc = subprocess.run(  # nosec B603 B607
            ["git", "-C", str(repo), "cat-file", "-e", f"{base_ref}:{path}"],
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode != 0
    except (subprocess.SubprocessError, OSError):
        return False


def check_test_integrity_violations(
    repo: Path,
    base_ref: str,
    changed_files: list[str],
    tests_modifiable: list[str],
) -> list[str]:
    """
    기존 tests/ 파일의 무결성 위반을 검사합니다 (base_ref...HEAD diff 기준).
    - assert 줄 삭제
    - pytest.mark.skip/skipif/xfail 추가
    - 시험 함수 삭제
    tests_modifiable 에 선언된 파일은 통과시킵니다.
    """
    violations = []
    modifiable_set = {p.replace("\\", "/") for p in tests_modifiable}

    for path in changed_files:
        # tests/ 아래 .py 파일만 검사
        if not is_test_file(path):
            continue

        # 새로 추가된 시험 파일은 기존 시험 보호 대상이 아니다
        if is_new_file(repo, base_ref, path):
            continue

        # tests_modifiable 에 선언된 파일은 건너뜀
        if path in modifiable_set:
            continue

        diff = get_file_diff(repo, base_ref, path)
        if not diff:
            continue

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
                break

        # 2. pytest.mark.skip/skipif/xfail 추가 검사
        for added in added_lines:
            if PYTEST_MARK_SKIP_PATTERN.search(added) or PYTEST_MARK_SKIP_DECORATOR_PATTERN.match(
                added
            ):
                violations.append(
                    f"{path}: pytest.mark.skip/skipif/xfail 추가 감지 - '{added.strip()}'"
                )
                break

        # 3. 시험 함수 삭제 검사
        deleted_test_funcs = []
        for deleted in deleted_lines:
            match = TEST_FUNC_PATTERN.match(deleted)
            if match:
                deleted_test_funcs.append(match.group(1))
            match = CLASS_TEST_FUNC_PATTERN.match(deleted)
            if match:
                deleted_test_funcs.append(match.group(1))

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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Test Integrity Check for CI")
    parser.add_argument("--base", required=True, help="비교 기준 Git ref (예: main, origin/main)")
    parser.add_argument("--capsule", help="Capsule YAML 경로 (미지정 시 git config orca.capsule)")
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Git 저장소 경로")
    parser.add_argument("--json", action="store_true", help="JSON 출력")

    args = parser.parse_args(argv)
    repo = args.repo.resolve()

    # Capsule 에서 tests_modifiable 읽기
    tests_modifiable = get_capsule_tests_modifiable(args.capsule, repo)

    # base...HEAD 변경 파일 조회
    changed_files = get_diff_files(repo, args.base)

    if not changed_files:
        if args.json:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "base_ref": args.base,
                        "changed_files": [],
                        "tests_modifiable": tests_modifiable,
                        "message": "변경된 파일이 없습니다.",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print("변경된 파일이 없습니다. 검사 통과.")
        return 0

    # 무결성 검사
    violations = check_test_integrity_violations(repo, args.base, changed_files, tests_modifiable)

    if violations:
        if args.json:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "base_ref": args.base,
                        "changed_files": changed_files,
                        "tests_modifiable": tests_modifiable,
                        "violations": violations,
                        "error": "test_integrity_violation",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(f"시험 무결성 위반 발견 ({len(violations)}건):")
            for v in violations:
                print(f"  - {v}")
            print("\nCapsule 에 tests_modifiable: [경로] 로 선언한 파일만 수정 가능합니다.")
            print("셸 편집으로 pre-commit 훅을 우회해도 CI 단계에서 이 검사가 잡습니다.")
            print("자세한 내용: docs/ops/test_integrity.md")
        return 1

    if args.json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "base_ref": args.base,
                    "changed_files": changed_files,
                    "tests_modifiable": tests_modifiable,
                    "message": "시험 무결성 검사 통과",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"시험 무결성 검사 통과 ({len(changed_files)}개 파일 검사됨)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
