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
  7. 병합 중(MERGE_HEAD 존재) staged 내용이 MERGE_HEAD 쪽과 같은 파일은
     범위 검사와 시험 무결성 검사에서 제외합니다. main 에서 들어온 변경은
     작업자가 손댄 것이 아니기 때문입니다. MERGE_HEAD 와 다르면 기존대로 검사합니다.
     MERGE_HEAD 가 main 이력(동일·조상 커밋) 밖이면 예외를 적용하지 않고,
     비교는 내용뿐 아니라 파일 모드까지 하며, 삭제는 병합 기준(merge-base)에
     있던 파일만 main 쪽 삭제로 인정합니다.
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
            encoding="utf-8",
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
            encoding="utf-8",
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
            encoding="utf-8",
            check=False,
        )
        if proc.returncode == 0:
            return [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    except (subprocess.SubprocessError, OSError):
        pass
    return []


def _run_git(repo: Path, args: list[str]) -> subprocess.CompletedProcess[str] | None:
    """git 명령을 shell 없이 고정 인자로 실행합니다. 실행 실패 시 None."""
    try:
        return subprocess.run(  # nosec B603 B607
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            check=False,
        )
    except (subprocess.SubprocessError, OSError):
        return None


def get_merge_head_path(repo: Path) -> Path | None:
    """병합 중이면 MERGE_HEAD 파일 경로를, 아니면 None 을 반환합니다."""
    proc = _run_git(repo, ["rev-parse", "--git-path", "MERGE_HEAD"])
    if proc is None or proc.returncode != 0:
        return None
    raw_path = proc.stdout.strip()
    if not raw_path:
        return None
    merge_head = Path(raw_path)
    if not merge_head.is_absolute():
        merge_head = repo / merge_head
    return merge_head if merge_head.is_file() else None


def _resolve_commit(repo: Path, revision: str) -> str | None:
    """revision 이 가리키는 커밋 SHA 를 반환합니다. 없으면 None."""
    proc = _run_git(repo, ["rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}"])
    if proc is None or proc.returncode != 0:
        return None
    sha = proc.stdout.strip()
    return sha or None


def get_verified_merge_heads(repo: Path) -> list[str]:
    """MERGE_HEAD 커밋이 모두 main 이력에 있을 때만 그 목록을 반환합니다.

    MERGE_HEAD 파일은 작업자가 임의 커밋 SHA 로 고쳐 쓸 수 있다. 출처를 검증하지
    않으면 작업자가 만든 커밋과 같은 내용을 스테이징해 범위 검사를 우회할 수
    있으므로, MERGE_HEAD 의 모든 커밋이 main 브랜치와 같거나 그 조상일 때만
    신뢰한다. 하나라도 main 이력 밖이면 빈 목록을 반환해 예외를 끈다.
    """
    merge_head = get_merge_head_path(repo)
    if merge_head is None:
        return []
    try:
        lines = merge_head.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    merge_shas: list[str] = []
    for line in lines:
        candidate = line.strip()
        if not candidate:
            continue
        resolved = _resolve_commit(repo, candidate)
        if resolved is None:
            return []
        merge_shas.append(resolved)
    if not merge_shas:
        return []
    main_sha = _resolve_commit(repo, "refs/heads/main")
    if main_sha is None:
        return []
    for sha in merge_shas:
        if sha == main_sha:
            continue
        proc = _run_git(repo, ["merge-base", "--is-ancestor", sha, main_sha])
        if proc is None or proc.returncode != 0:
            return []
    return merge_shas


def _index_paths_differing_from_commit(repo: Path, commit: str, paths: list[str]) -> set[str]:
    """인덱스와 commit 트리에서 내용·모드·존재가 다른 경로 집합 (비교 실패 시 전체)."""
    proc = _run_git(repo, ["diff-index", "--cached", "--name-only", "-z", commit, "--", *paths])
    if proc is None or proc.returncode != 0:
        return set(paths)
    return {path for path in proc.stdout.split("\0") if path}


def _index_entry_paths(repo: Path, paths: list[str]) -> set[str] | None:
    """인덱스에 항목이 있는 경로 집합. 비교 실패 시 None."""
    proc = _run_git(repo, ["ls-files", "--stage", "-z", "--", *paths])
    if proc is None or proc.returncode != 0:
        return None
    entries: set[str] = set()
    for record in proc.stdout.split("\0"):
        if "\t" in record:
            entries.add(record.split("\t", 1)[1])
    return entries


def _merge_base_paths(repo: Path, merge_heads: list[str], paths: list[str]) -> set[str]:
    """HEAD 와 병합 대상의 공통 조상(merge-base) 트리에 있는 경로 집합."""
    found: set[str] = set()
    for commit in merge_heads:
        proc = _run_git(repo, ["merge-base", "HEAD", commit])
        if proc is None or proc.returncode != 0:
            continue
        base = proc.stdout.strip()
        if not base:
            continue
        tree_proc = _run_git(repo, ["ls-tree", "-r", "--name-only", "-z", base, "--", *paths])
        if tree_proc is None or tree_proc.returncode != 0:
            continue
        found |= {path for path in tree_proc.stdout.split("\0") if path}
    return found


def get_merge_unchanged_files(repo: Path, staged_paths: list[str]) -> set[str]:
    """병합 중(MERGE_HEAD 존재) staged 상태가 MERGE_HEAD 쪽과 같은 파일 경로 집합.

    병합 커밋에는 main 에서 들어온 변경이 함께 스테이징된다. 이 파일들은 작업
    브랜치의 Capsule 쓰기 범위 밖이지만 작업자가 손댄 것이 아니므로 범위 검사와
    시험 무결성 검사에서 제외한다.
    - MERGE_HEAD 커밋이 main 이력에 있는지 먼저 검증한다(작업자 임의 커밋 차단).
    - 인덱스와 MERGE_HEAD 트리를 내용뿐 아니라 파일 모드까지 비교한다.
    - 삭제는 인덱스와 MERGE_HEAD 양쪽에 없고 병합 기준(merge-base)에 있던 파일만
      main 쪽 삭제로 인정한다. 작업 브랜치에만 있던 파일 삭제는 제외하지 않는다.
    """
    merge_heads = get_verified_merge_heads(repo)
    if not merge_heads or not staged_paths:
        return set()
    differing: set[str] = set()
    for commit in merge_heads:
        differing |= _index_paths_differing_from_commit(repo, commit, staged_paths)
    candidates = [path for path in staged_paths if path not in differing]
    if not candidates:
        return set()
    index_paths = _index_entry_paths(repo, candidates)
    if index_paths is None:
        return set()
    exempt = set(index_paths)
    deleted = [path for path in candidates if path not in index_paths]
    if deleted:
        exempt |= _merge_base_paths(repo, merge_heads, deleted)
    return exempt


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
            encoding="utf-8",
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
            encoding="utf-8",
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
            encoding="utf-8",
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
            encoding="utf-8",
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
    remaining_old: dict[tuple[str, str], int] = {}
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


def get_staged_diff(repo: Path, path: str) -> str:
    """staged 파일의 diff 내용을 반환합니다."""
    try:
        proc = subprocess.run(  # nosec B603 B607
            ["git", "-C", str(repo), "diff", "--cached", "--", path],
            capture_output=True,
            text=True,
            encoding="utf-8",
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
    - assert 줄 순감소 삭제 (강화/교체는 허용)
    - pytest.mark.skip/skipif/xfail 또는 본문 pytest.skip/xfail 추가
    - 본문까지 사라진 시험 함수 삭제 (본문 동일 이름 변경은 허용)
    tests_modifiable 에 선언된 파일은 통과시킵니다.
    """
    violations = []
    modifiable_set = {p.replace("\\", "/") for p in tests_modifiable}

    for entry in staged_files:
        if "\t" in entry:
            status, path = entry.split("\t", 1)
        else:
            status, path = "", entry
        if status == "A":
            continue
        if not is_test_file(path):
            continue
        if path in modifiable_set:
            continue

        diff = get_staged_diff(repo, path)
        if not diff:
            continue

        deleted_lines, added_lines = _split_diff_lines(diff)
        _append_integrity_violations(
            path,
            violations,
            deleted_lines,
            added_lines,
            _git_show(repo, "HEAD:", path),
            _git_show(repo, ":", path),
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

    staged_paths = [f.split("\t", 1)[-1] for f in staged_files]

    # 5. .orca/ gitignored 강제 추가 거부 (삭제는 허용)
    # 병합 예외 판정과 무관하게 스테이징 전체에 대해 먼저 검사한다.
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

    # 7. 병합 중 MERGE_HEAD 쪽과 같은 파일은 범위 검사에서 제외
    merge_unchanged = get_merge_unchanged_files(repo, staged_paths)
    if merge_unchanged:
        staged_files = [f for f in staged_files if f.split("\t", 1)[-1] not in merge_unchanged]
        staged_paths = [p for p in staged_paths if p not in merge_unchanged]
        if not staged_paths:
            if as_json:
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "active_capsule": str(capsule_file),
                            "staged_files": [],
                            "allowed_write_files": allowed_write,
                            "merge_exempt_files": sorted(merge_unchanged),
                            "message": "MERGE_HEAD 와 같은 파일만 staged 되어 있습니다.",
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 0

    # 3. 읽기 전용 Task (allowed_write_files 가 빈 목록)
    if not allowed_write:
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
                        "staged_files": staged_paths,
                        "allowed_write_files": [],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 1

    # 4. 쓰기 범위 초과 파일 검사
    # allowed_write_files 검사는 경로만 사용 (상태 무시)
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
                    "merge_exempt_files": sorted(merge_unchanged),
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
