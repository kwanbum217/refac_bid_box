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
import ast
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

# pytest.skip()/xfail() 본문 인라인 호출 패턴 (decorator mark 와 별개)
PYTEST_RUNTIME_SKIP_PATTERN = re.compile(r"\bpytest\.(skip|xfail)\s*\(")

# 비교 연산자별 단언 강도 (같은 좌변일 때 낮을수록 약한 단언)
COMPARE_STRENGTH = {
    ast.Eq: 5,
    ast.Is: 5,
    ast.Gt: 3,
    ast.Lt: 3,
    ast.GtE: 2,
    ast.LtE: 2,
    ast.In: 2,
    ast.NotEq: 1,
    ast.IsNot: 1,
    ast.NotIn: 0,
}


def _git_show(repo: Path, revision: str, path: str) -> str | None:
    """지정 revision 의 파일 본문을 반환합니다. revision ':' 는 Git 인덱스를 뜻합니다."""
    try:
        proc = subprocess.run(  # nosec B603 B607
            ["git", "-C", str(repo), "show", f"{revision}{path}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout
    except (subprocess.SubprocessError, OSError):
        pass
    return None


def _extract_test_function_bodies(source: str | None) -> dict[str, str] | None:
    """시험 함수 이름 -> 정규화된 본문 AST dump 매핑을 반환합니다."""
    if source is None:
        return None
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    bodies: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
            "test_"
        ):
            module = ast.Module(body=list(node.body), type_ignores=[])
            bodies[node.name] = ast.dump(module, include_attributes=False)
    return bodies


def _extract_test_assert_expressions(source: str | None) -> dict[str, list[str]] | None:
    """시험 함수 이름 -> assert 식 문자열 목록 매핑을 반환합니다."""
    if source is None:
        return None
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    asserts: dict[str, list[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
            "test_"
        ):
            asserts[node.name] = [
                ast.unparse(stmt.test) for stmt in ast.walk(node) if isinstance(stmt, ast.Assert)
            ]
    return asserts


def _is_trivial_assert_expression(expr: str) -> bool:
    """비교/호출 없는 상수·이름 단언처럼 약한 단언인지 판정합니다."""
    try:
        parsed = ast.parse(expr, mode="eval").body
    except SyntaxError:
        return False
    if isinstance(parsed, ast.Constant):
        return bool(parsed.value)
    return isinstance(parsed, (ast.Name, ast.Attribute, ast.Subscript))


def _numeric_constant(node: ast.expr) -> float | None:
    """숫자 상수 노드 값을 반환합니다 (아니면 None)."""
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float))
        and not isinstance(node.value, bool)
    ):
        return float(node.value)
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, ast.USub)
        and isinstance(node.operand, ast.Constant)
        and isinstance(node.operand.value, (int, float))
        and not isinstance(node.operand.value, bool)
    ):
        return -float(node.operand.value)
    return None


def _single_compare_node(expr: str) -> ast.Compare | None:
    try:
        parsed = ast.parse(expr, mode="eval").body
    except SyntaxError:
        return None
    if isinstance(parsed, ast.Compare) and len(parsed.ops) == 1 and len(parsed.comparators) == 1:
        return parsed
    return None


def _is_weaker_assert_expression(old_expr: str, new_expr: str) -> bool:
    """이전 단언보다 새 단언이 명백히 약한지 판정합니다."""
    if _is_trivial_assert_expression(new_expr) and not _is_trivial_assert_expression(old_expr):
        return True
    try:
        old_node = ast.parse(old_expr, mode="eval").body
        new_node = ast.parse(new_expr, mode="eval").body
    except SyntaxError:
        return False

    old_conjuncts = (
        old_node.values
        if isinstance(old_node, ast.BoolOp) and isinstance(old_node.op, ast.And)
        else [old_node]
    )
    new_conjuncts = (
        new_node.values
        if isinstance(new_node, ast.BoolOp) and isinstance(new_node.op, ast.And)
        else [new_node]
    )
    if len(new_conjuncts) < len(old_conjuncts):
        old_dumps = {ast.dump(c) for c in old_conjuncts}
        if all(ast.dump(c) in old_dumps for c in new_conjuncts):
            return True

    old_cmp = _single_compare_node(old_expr)
    new_cmp = _single_compare_node(new_expr)
    if old_cmp is None or new_cmp is None:
        return False
    if ast.dump(old_cmp.left) != ast.dump(new_cmp.left):
        return False

    old_op = old_cmp.ops[0]
    new_op = new_cmp.ops[0]
    old_rank = COMPARE_STRENGTH.get(type(old_op), 3)
    new_rank = COMPARE_STRENGTH.get(type(new_op), 3)
    if new_rank < old_rank:
        return True
    if type(old_op) is type(new_op):
        old_val = _numeric_constant(old_cmp.comparators[0])
        new_val = _numeric_constant(new_cmp.comparators[0])
        if old_val is not None and new_val is not None:
            if isinstance(old_op, (ast.Gt, ast.GtE)) and new_val < old_val:
                return True
            if isinstance(old_op, (ast.Lt, ast.LtE)) and new_val > old_val:
                return True
    return False


def _detect_assert_weakening(
    old_asserts: dict[str, list[str]] | None,
    new_asserts: dict[str, list[str]] | None,
) -> list[tuple[str, str, str]]:
    """같은 시험 함수에서 더 약한 단언으로 바뀐 (함수, 이전, 이후) 목록."""
    if old_asserts is None or new_asserts is None:
        return []
    weakened: list[tuple[str, str, str]] = []
    for func_name, old_exprs in old_asserts.items():
        if func_name not in new_asserts:
            continue
        remaining = list(new_asserts[func_name])
        removed_strong: list[str] = []
        for expr in old_exprs:
            if expr in remaining:
                remaining.remove(expr)
            elif not _is_trivial_assert_expression(expr):
                removed_strong.append(expr)
        if not removed_strong:
            continue
        for old_expr in removed_strong:
            weaker_added = [
                new_expr
                for new_expr in remaining
                if _is_weaker_assert_expression(old_expr, new_expr)
            ]
            if weaker_added:
                weakened.append((func_name, old_expr, weaker_added[0]))
                break
    return weakened


def _skip_target_name(
    node: ast.expr,
    module_aliases: set[str],
    skip_aliases: dict[str, str],
    mark_aliases: set[str],
) -> str | None:
    """skip/xfail 호출·마크 대상 노드를 정규화된 이름으로 반환합니다."""
    if isinstance(node, ast.Name) and node.id in skip_aliases:
        return skip_aliases[node.id]
    if isinstance(node, ast.Attribute):
        attr = node.attr
        if (
            attr in {"skip", "xfail"}
            and isinstance(node.value, ast.Name)
            and node.value.id in module_aliases
        ):
            return f"pytest.{attr}"
        if attr in {"skip", "skipif", "xfail"}:
            if isinstance(node.value, ast.Name) and node.value.id in mark_aliases:
                return f"pytest.mark.{attr}"
            if (
                isinstance(node.value, ast.Attribute)
                and node.value.attr == "mark"
                and isinstance(node.value.value, ast.Name)
                and node.value.value.id in module_aliases
            ):
                return f"pytest.mark.{attr}"
    return None


def _collect_skip_invocations(source: str | None) -> list[tuple[str, str]] | None:
    """소스에서 pytest skip/xfail 호출·마크의 (종류, 정규화 이름) 목록을 반환합니다."""
    if source is None:
        return None
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None

    module_aliases = {"pytest"}
    mark_aliases: set[str] = set()
    skip_aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "pytest":
                    module_aliases.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module in {"pytest", "_pytest.outcomes"}:
            for alias in node.names:
                local = alias.asname or alias.name
                if alias.name in {"skip", "xfail"}:
                    skip_aliases[local] = alias.name
                elif alias.name == "mark":
                    mark_aliases.add(local)

    invocations: list[tuple[str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in node.decorator_list:
                if isinstance(decorator, ast.Call):
                    continue
                name = _skip_target_name(decorator, module_aliases, skip_aliases, mark_aliases)
                if name and name.startswith("pytest.mark."):
                    invocations.append(("mark", name))
        if isinstance(node, ast.Call):
            name = _skip_target_name(node.func, module_aliases, skip_aliases, mark_aliases)
            if name:
                category = "mark" if name.startswith("pytest.mark.") else "call"
                invocations.append((category, name))
    return invocations


def _detect_added_skip_invocations(
    old_source: str | None,
    new_source: str | None,
) -> list[tuple[str, str]]:
    """이전 소스에 없던 skip/xfail 호출·마크 추가를 반환합니다."""
    old_invocations = _collect_skip_invocations(old_source)
    new_invocations = _collect_skip_invocations(new_source)
    if old_invocations is None or new_invocations is None:
        return []
    remaining_old = {}
    for item in old_invocations:
        remaining_old[item] = remaining_old.get(item, 0) + 1
    added: list[tuple[str, str]] = []
    for item in new_invocations:
        if remaining_old.get(item, 0) > 0:
            remaining_old[item] -= 1
        else:
            added.append(item)
    return added


def _collect_test_func_names(lines: list[str]) -> set[str]:
    names: set[str] = set()
    for line in lines:
        for pattern in (TEST_FUNC_PATTERN, CLASS_TEST_FUNC_PATTERN):
            match = pattern.match(line)
            if match:
                names.add(match.group(1))
    return names


def _detect_function_deletions(
    deleted_lines: list[str],
    added_lines: list[str],
    old_bodies: dict[str, str] | None,
    new_bodies: dict[str, str] | None,
) -> list[str]:
    """삭제된 시험 함수 중 본문까지 사라진 함수 이름을 반환합니다(순수 이름 변경은 허용)."""
    deleted_names = _collect_test_func_names(deleted_lines)
    added_names = _collect_test_func_names(added_lines)
    removed = sorted(deleted_names - added_names)
    if not removed:
        return []
    if old_bodies is not None and new_bodies is not None:
        remaining_bodies = set(new_bodies.values())
        return [name for name in removed if old_bodies.get(name) not in remaining_bodies]
    # Git 본문을 읽지 못한 경우: 새 시험 함수가 없을 때만 삭제로 간주한다.
    if added_names:
        return []
    return removed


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
    - assert 줄 순감소 삭제 (강화/교체는 허용)
    - pytest.mark.skip/skipif/xfail 또는 본문 pytest.skip/xfail 추가
    - 본문까지 사라진 시험 함수 삭제 (본문 동일 이름 변경은 허용)
    tests_modifiable 에 선언된 파일은 통과시킵니다.
    """
    violations = []
    modifiable_set = {p.replace("\\", "/") for p in tests_modifiable}

    for path in changed_files:
        if not is_test_file(path):
            continue
        if is_new_file(repo, base_ref, path):
            continue
        if path in modifiable_set:
            continue

        diff = get_file_diff(repo, base_ref, path)
        if not diff:
            continue

        deleted_lines, added_lines = _split_diff_lines(diff)
        _append_integrity_violations(
            path,
            violations,
            deleted_lines,
            added_lines,
            _git_show(repo, f"{base_ref}:", path),
            _git_show(repo, "HEAD:", path),
        )
    return violations


def _split_diff_lines(diff: str) -> tuple[list[str], list[str]]:
    deleted_lines: list[str] = []
    added_lines: list[str] = []
    for line in diff.splitlines():
        if line.startswith("---") or line.startswith("+++") or line.startswith("@@"):
            continue
        if line.startswith("-"):
            deleted_lines.append(line[1:])
        elif line.startswith("+"):
            added_lines.append(line[1:])
    return deleted_lines, added_lines


def _append_integrity_violations(
    path: str,
    violations: list[str],
    deleted_lines: list[str],
    added_lines: list[str],
    old_source: str | None,
    new_source: str | None,
) -> None:
    # 1. assert 줄 삭제: 순감소가 있을 때만 위반(교체/강화는 허용)
    deleted_asserts = [line for line in deleted_lines if ASSERT_PATTERN.match(line)]
    added_asserts = [line for line in added_lines if ASSERT_PATTERN.match(line)]
    if len(deleted_asserts) > len(added_asserts):
        violations.append(f"{path}: assert 줄 삭제 감지 - '{deleted_asserts[0].strip()}'")

    # 2. pytest.mark.skip 또는 본문 pytest.skip()/xfail() 추가 (import 별칭 포함)
    added_skips = _detect_added_skip_invocations(old_source, new_source)
    if added_skips:
        category, name = added_skips[0]
        if category == "mark":
            violations.append(f"{path}: pytest.mark.skip/skipif/xfail 추가 감지 - '{name}'")
        else:
            violations.append(f"{path}: pytest.skip/xfail 호출 추가 감지 - '{name}'")
    else:
        for added in added_lines:
            stripped = added.strip()
            if stripped.startswith(("#", '"', "'")):
                continue
            if PYTEST_MARK_SKIP_PATTERN.search(added) or PYTEST_MARK_SKIP_DECORATOR_PATTERN.match(
                added
            ):
                violations.append(f"{path}: pytest.mark.skip/skipif/xfail 추가 감지 - '{stripped}'")
                break
            if PYTEST_RUNTIME_SKIP_PATTERN.search(added):
                violations.append(f"{path}: pytest.skip/xfail 호출 추가 감지 - '{stripped}'")
                break

    # 3. 시험 함수 삭제 (본문 동일성으로 이름 변경은 허용)
    old_bodies = _extract_test_function_bodies(old_source)
    new_bodies = _extract_test_function_bodies(new_source)
    for func_name in _detect_function_deletions(deleted_lines, added_lines, old_bodies, new_bodies):
        violations.append(f"{path}: 시험 함수 '{func_name}' 삭제 감지")
        break

    # 4. 같은 시험 함수 안에서 구체적 단언이 사소한 단언으로 약화된 경우
    weakened = _detect_assert_weakening(
        _extract_test_assert_expressions(old_source),
        _extract_test_assert_expressions(new_source),
    )
    if weakened:
        func_name, old_expr, new_expr = weakened[0]
        violations.append(
            f"{path}: 시험 함수 '{func_name}' 단언 약화 감지 - '{old_expr}' -> '{new_expr}'"
        )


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
