"""AI 워커 조율 도구 시험을 로컬 병합 전 전량 시험에서 분리하는 범위 판정.

분류는 config/orca_test_scope.json 의 명시 목록만 사용한다. 목록이 없거나
손상되면 아무 시험도 제외하지 않는다(fail-closed, 전량 시험).
"""

from __future__ import annotations

import datetime
import fnmatch
import json
import re
import shlex
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CONFIG_RELATIVE_PATH = "config/orca_test_scope.json"
DAILY_FULL_SUITE_MAX_AGE_SECONDS = 24 * 60 * 60

ORCHESTRATION_TOOL_PATTERNS = (
    "scripts/orca_*.py",
    "scripts/premerge_*.py",
)
ALWAYS_FULL_PATHS = (
    CONFIG_RELATIVE_PATH,
    "pyproject.toml",
    "tests/conftest.py",
)
ALWAYS_FULL_PREFIXES = (
    ".orca/",
    ".agents/",
)
_TREE_SHA_RE = re.compile(r"[0-9a-fA-F]{40,64}")


@dataclass(frozen=True)
class ScopeDecision:
    """이번 병합에서 조율 도구 시험을 빼고 실행할지 판정 결과."""

    reduced: bool
    excluded_tests: tuple[str, ...]
    reason: str
    sensitive_changes: tuple[str, ...] = ()


def _normal_path(path: str) -> str:
    normalized = str(path).strip().replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def config_path(repo: Path | None = None) -> Path:
    base = Path(repo) if repo is not None else Path.cwd()
    return base / CONFIG_RELATIVE_PATH


def normalize_excluded_test(path: str) -> str:
    """제외 목록 항목을 tests/ 아래 상대 경로로 정규화합니다."""
    normalized = _normal_path(path)
    if not normalized or normalized.startswith("/") or ".." in normalized.split("/"):
        return ""
    if not normalized.startswith("tests/") or not normalized.endswith(".py"):
        return ""
    return normalized


def load_excluded_tests(repo: Path | None = None) -> tuple[str, ...]:
    """추적되는 설정 파일의 명시 목록을 읽습니다. 실패하면 빈 목록(전량 시험)입니다."""
    path = config_path(repo)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ()
    if not isinstance(data, dict):
        return ()
    raw_items = data.get("excluded_tests")
    if not isinstance(raw_items, list):
        return ()
    normalized: list[str] = []
    for raw in raw_items:
        if not isinstance(raw, str):
            continue
        item = normalize_excluded_test(raw)
        if item and item not in normalized:
            normalized.append(item)
    return tuple(sorted(normalized))


def is_sensitive_path(path: str, excluded_tests: Sequence[str]) -> bool:
    """조율 도구, 그 시험, 분류 목록, 정책·설정 변경 여부를 판정합니다."""
    normalized = _normal_path(path)
    if not normalized:
        return False
    if normalized in ALWAYS_FULL_PATHS:
        return True
    if any(normalized.startswith(prefix) for prefix in ALWAYS_FULL_PREFIXES):
        return True
    if normalized in set(excluded_tests):
        return True
    return any(fnmatch.fnmatch(normalized, pattern) for pattern in ORCHESTRATION_TOOL_PATTERNS)


def find_sensitive_changes(
    changed_files: Sequence[str] | None, excluded_tests: Sequence[str]
) -> tuple[str, ...]:
    if changed_files is None:
        return ()
    return tuple(
        sorted(
            {
                _normal_path(path)
                for path in changed_files
                if is_sensitive_path(path, excluded_tests)
            }
        )
    )


def build_reduced_command(base_command: Sequence[str], excluded_tests: Sequence[str]) -> list[str]:
    """전체 시험 기본 명령에 정의된 조율 도구 시험 --ignore 를 덧붙입니다."""
    normalized = sorted(set(excluded_tests))
    return [*base_command, *(f"--ignore={path}" for path in normalized)]


def _flat_command_key(tokens: Sequence[str]) -> str:
    try:
        flat = shlex.split(" ".join(tokens))
    except ValueError:
        return ""
    return " ".join(flat)


def reduced_command_matches(
    command: str,
    base_command: Sequence[str],
    excluded_tests: Sequence[str],
) -> tuple[bool, str]:
    """명령이 기본 전량 명령에서 정확히 정의된 조율 도구 시험만 뺀 형태인지 봅니다."""
    if not command or not command.strip():
        return False, "축소 시험 명령이 비어 있습니다."
    try:
        tokens = shlex.split(command)
    except ValueError as exc:
        return False, f"축소 시험 명령 구문 분석 실패: {exc}"
    ignore_values: list[str] = []
    remaining: list[str] = []
    for token in tokens:
        if token.startswith("--ignore="):
            value = normalize_excluded_test(token.split("=", 1)[1])
            if not value:
                return False, f"허용되지 않는 축소 시험 제외 인자입니다: {token}"
            ignore_values.append(value)
        else:
            remaining.append(token)
    expected = sorted(set(excluded_tests))
    if not expected:
        return False, "분류 목록에 제외할 조율 도구 시험이 없습니다."
    if len(ignore_values) != len(set(ignore_values)):
        return False, "축소 시험 제외 파일이 중복되었습니다."
    if sorted(set(ignore_values)) != expected:
        return False, "축소 시험 제외 목록이 분류 목록과 일치하지 않습니다."
    if _flat_command_key(remaining) != _flat_command_key(list(base_command)):
        return False, "축소 시험 명령이 전체 시험 기본 명령과 다릅니다."
    return True, ""


def decide_scope(
    *,
    changed_files: Sequence[str] | None,
    daily_full_pass: bool,
    excluded_tests: Sequence[str],
) -> ScopeDecision:
    """변경 파일·일일 전량 통과 기록·분류 목록으로 축소 실행 여부를 정합니다."""
    expected = tuple(sorted(set(excluded_tests)))
    if not expected:
        return ScopeDecision(
            reduced=False,
            excluded_tests=expected,
            reason="제외할 조율 도구 시험 분류 목록이 없거나 비어 있습니다.",
        )
    if changed_files is None:
        return ScopeDecision(
            reduced=False,
            excluded_tests=expected,
            reason="병합 결과의 변경 파일을 확인할 수 없어 전량 시험을 실행합니다.",
        )
    sensitive = find_sensitive_changes(changed_files, expected)
    if sensitive:
        preview = ", ".join(sensitive[:5])
        remaining = f" 외 {len(sensitive) - 5}건" if len(sensitive) > 5 else ""
        return ScopeDecision(
            reduced=False,
            excluded_tests=expected,
            reason=(
                f"조율 도구 관련 파일이 바뀐 병합입니다 ({len(sensitive)}건: {preview}{remaining})."
            ),
            sensitive_changes=sensitive,
        )
    if not daily_full_pass:
        return ScopeDecision(
            reduced=False,
            excluded_tests=expected,
            reason=(
                "최근 24시간 안에 조율 도구 시험까지 포함한 main 전량 통과 기록이 없어 "
                "전량 시험을 실행합니다."
            ),
        )
    return ScopeDecision(
        reduced=True,
        excluded_tests=expected,
        reason=("조율 도구 관련 파일 변경이 없고 최근 24시간 안에 main 전량 통과 기록이 있습니다."),
    )


def format_scope_message(decision: ScopeDecision) -> str:
    """축소 실행 시 제외한 시험 수와 사유를 포함한 안내 문구를 만듭니다."""
    if decision.reduced:
        return (
            "[premerge-gate] 조율 도구 시험 "
            f"{len(decision.excluded_tests)}개를 제외하고 실행합니다 "
            f"(사유: {decision.reason})"
        )
    return (
        "[premerge-gate] 조율 도구 시험을 포함한 전량 시험을 실행합니다 "
        f"(제외 0개, 사유: {decision.reason})"
    )


def changed_files_between_trees(
    runner: Callable[[Sequence[str]], Any],
    base_tree: str,
    head_tree: str,
) -> list[str] | None:
    """두 트리 사이에 바뀐 파일 목록을 돌려줍니다. 확인 실패는 None 입니다."""
    if not _TREE_SHA_RE.fullmatch(str(base_tree or "").strip()):
        return None
    if not _TREE_SHA_RE.fullmatch(str(head_tree or "").strip()):
        return None
    try:
        proc = runner(["git", "diff", "--name-only", base_tree, head_tree])
    except (OSError, RuntimeError):
        return None
    if proc.returncode != 0:
        return None
    return sorted({_normal_path(line) for line in (proc.stdout or "").splitlines() if line.strip()})


def changed_files_across_steps(
    runner: Callable[[Sequence[str]], Any],
    base_tree: str,
    steps: Sequence[dict[str, Any]],
) -> list[str] | None:
    """묶음 단계별 트리 변화를 모두 합쳐 바뀐 파일 목록을 돌려줍니다."""
    previous = str(base_tree or "").strip()
    changed: set[str] = set()
    for step in steps:
        tree = str(step.get("tree", "")).strip() if isinstance(step, dict) else ""
        paths = changed_files_between_trees(runner, previous, tree)
        if paths is None:
            return None
        changed.update(paths)
        previous = tree
    return sorted(changed)


def changed_files_from_base(
    runner: Callable[[Sequence[str]], Any], base_ref: str = "main"
) -> list[str] | None:
    """현재 HEAD 와 base_ref 의 공통 조상 사이 변경 파일을 돌려줍니다."""
    try:
        merge_base = runner(["git", "merge-base", base_ref, "HEAD"])
        head_tree = runner(["git", "rev-parse", "HEAD^{tree}"])
    except (OSError, RuntimeError):
        return None
    base_sha = (merge_base.stdout or "").strip()
    head = (head_tree.stdout or "").strip()
    if merge_base.returncode != 0 or not base_sha:
        return None
    if head_tree.returncode != 0 or not head:
        return None
    try:
        proc = runner(["git", "diff", "--name-only", base_sha, "HEAD"])
    except (OSError, RuntimeError):
        return None
    if proc.returncode != 0:
        return None
    return sorted({_normal_path(line) for line in (proc.stdout or "").splitlines() if line.strip()})


def _load_verification_helpers() -> Any:
    root = Path(__file__).resolve().parent.parent
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from scripts import orca_run_verification as verification_records

    return verification_records


def find_main_full_suite_pass(
    repo: Path,
    *,
    runner: Callable[[Sequence[str]], Any],
    records_dir: Path,
    base_ref: str = "main",
    canonical_command: str = "",
    now: datetime.datetime | None = None,
    max_age_seconds: int = DAILY_FULL_SUITE_MAX_AGE_SECONDS,
) -> dict[str, Any] | None:
    """main 이력의 tree 에 기록된 최근 24시간 전량 통과 기록을 돌려줍니다."""
    if not base_ref or not canonical_command:
        return None
    try:
        log_proc = runner(["git", "log", "--format=%T", "-n", "500", base_ref])
    except (OSError, RuntimeError):
        return None
    if log_proc.returncode != 0:
        return None
    trees: list[str] = []
    for line in (log_proc.stdout or "").splitlines():
        tree = line.strip()
        if _TREE_SHA_RE.fullmatch(tree) and tree not in trees:
            trees.append(tree)
    if not trees:
        return None
    helper = _load_verification_helpers()
    current = now if now is not None else datetime.datetime.now(datetime.UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=datetime.UTC)
    matches_command = getattr(helper, "commands_match", None)
    parse_executed_at = getattr(helper, "parse_executed_at", None)
    if matches_command is None or parse_executed_at is None:
        return None
    for tree in trees:
        records = helper.load_tree_records(repo, tree, records_dir=records_dir)
        for record in reversed(records):
            if not isinstance(record, dict):
                continue
            if not matches_command(str(record.get("command", "")), canonical_command):
                continue
            if record.get("worktree_clean") is not True:
                continue
            try:
                if int(record.get("exit_code")) != 0:
                    continue
            except (TypeError, ValueError):
                continue
            executed_at = parse_executed_at(record.get("executed_at"))
            if executed_at is None:
                continue
            age = (current - executed_at).total_seconds()
            if age < -300 or age > max_age_seconds:
                continue
            return record
    return None
