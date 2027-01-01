#!/usr/bin/env python3
"""브랜치 목록을 Level 1 게이트부터 main 병합·푸시·정리까지 직렬로 처리합니다.

각 브랜치마다 다음을 순서대로 실행하고, 실패나 충돌을 만나면 즉시 멈춥니다.

1. Level 1 strict 게이트 + 통과 증거 기록
2. 전량 시험 실행 + 증거 기록
3. main 브랜치로 `git merge --no-ff`. 일반 병합이면 병합 커밋 안에서
   `docs/context/CURRENT_STATE.md` 의 source_commit 을 병합 전 HEAD 짧은 해시로 갱신
4. 규칙 검증(`validate_agent_rules.py`). 판정 승격 브랜치에서 source_commit
   뒤처짐 하나로만 실패하면 push 없이 `state_refresh_required` 로 멈춤
5. 원격 main 푸시
6. 원격 작업 브랜치 정리(푸시 성공 뒤에만, origin/<base> 에 병합된 브랜치만 삭제)
7. 워크트리 `.orca/` 증거 보관 뒤 워크트리·브랜치 정리

5단계 푸시가 성공한 브랜치는 7단계 정리가 실패해도 `merged` 에 남기고 정리 실패는
`cleanup_pending` 으로 구분해 보고합니다. 정리만 실패한 경우 종료 코드는 3 입니다.
6단계 원격 브랜치 삭제는 실패해도 병합을 실패로 바꾸지 않고 결과 JSON 의
`remote_branch_cleanup` 에 사유를 남깁니다.
"""

from __future__ import annotations

import argparse
import contextlib
import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess  # nosec B404 - 호출부가 고정 인자 목록으로 Git·게이트만 실행합니다
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

try:
    from scripts.orca_contract import (
        ContractError,
        load_capsule,
        normalized_subprocess_env,
        parse_capsule_list,
    )
    from scripts.orca_level1_gate import (
        CAP_BACKEND_PYTEST,
        GateToolError,
        VerificationCommand,
        get_git_changed_files,
        parse_verification_command,
        required_capabilities,
    )
except (ModuleNotFoundError, ImportError):
    _repo_root = Path(__file__).resolve().parent.parent
    if str(_repo_root) not in sys.path:
        sys.path.insert(0, str(_repo_root))
    from scripts.orca_contract import (
        ContractError,
        load_capsule,
        normalized_subprocess_env,
        parse_capsule_list,
    )
    from scripts.orca_level1_gate import (
        CAP_BACKEND_PYTEST,
        GateToolError,
        VerificationCommand,
        get_git_changed_files,
        parse_verification_command,
        required_capabilities,
    )

GIT_TIMEOUT_SEC = 3600
COMMIT_TITLE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*:\s*(.+)$")
DISPOSABLE_CACHE_DIRS = {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"}
# 준비 도구(orca_prepare_worktree.py 등)가 만드는 무시 대상입니다. 워크트리 제거
# 자체가 이 파일들을 함께 지우므로 정리를 막을 이유가 없습니다.
PREP_TOOL_IGNORED_DIRS = {".venv", ".hypothesis", "node_modules"}
WORKER_ENV_HEADER = "# 워커 워크트리 최소 .env (scripts/orca_worker_env.py 자동 생성)"
WORKER_ENV_ALLOWED_KEYS = (
    "DATABASE_URL",
    "DB_HOST",
    "DB_PORT",
    "DB_USER",
    "DB_PASSWORD",
    "DB_NAME",
)
WORKER_ENV_SECRET_KEY = "SECRET_KEY"  # noqa: S105  # nosec B105 - 키 이름 상수입니다
WORKER_ENV_MEILI_KEY = "MEILI_MASTER_KEY"
WORKER_ENV_MEILI_PLACEHOLDER = "compose-syntax-check-only"
FULL_SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
SECRET_KEY_HEX_RE = re.compile(r"^[0-9a-fA-F]{6,}$")
CURRENT_STATE_REL = Path("docs") / "context" / "CURRENT_STATE.md"
STATE_SOURCE_COMMIT_RE = re.compile(r"source_commit[*_`\t ]*[:=][*_`\t ]*([0-9a-f]{7,40})\b")
PROMOTION_EVIDENCE_PREFIX = "artifacts/judge_promotion/"
EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_CLEANUP_PENDING = 3
SYSTEM_CHECKLIST_ITEM_TIMEOUT_SECONDS = 120
SYSTEM_CHECKLIST_TOTAL_TIMEOUT_SECONDS = 120
# 실행기가 스스로 멈춘 뒤 결과를 내보낼 시간입니다. 지나면 강제 종료합니다.
SYSTEM_CHECKLIST_KILL_GRACE_SECONDS = 15
SYSTEM_CHECKLIST_MERGE_RECORD_REL = Path(".cache") / "system_checklist" / "merge_warnings.jsonl"
PROTECTED_REMOTE_BRANCHES = frozenset({"main", "master"})
PROMOTION_SOURCE_HINT = (
    "승격 브랜치 병합 커밋에서는 CURRENT_STATE 를 갱신하지 않습니다. "
    "코디네이터 브랜치로 돌아가 docs/context/CURRENT_STATE.md 의 source_commit 을 "
    "병합 커밋 해시로 갱신한 뒤 함께 push 하십시오."
)


class ChainError(RuntimeError):
    """병합 체인을 멈추게 하는 실패."""

    def __init__(self, step: str, detail: str) -> None:
        super().__init__(detail)
        self.step = step
        self.detail = detail
        self.meta: dict[str, Any] = {}


def _branch_slug(branch: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", branch.strip()).strip("-")
    return slug or "branch"


def save_level1_failure_json(
    repo: Path,
    branch: str,
    payload: dict[str, Any] | None,
    raw_stdout: str,
    now: datetime | None = None,
) -> Path:
    """Level 1 게이트 실패 JSON 전문을 주 저장소 .cache/merge_chain 에 남깁니다."""
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    path = repo / ".cache" / "merge_chain" / f"{stamp}_{_branch_slug(branch)}_level1.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if payload is not None:
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    else:
        text = raw_stdout if raw_stdout.endswith("\n") else raw_stdout + "\n"
    path.write_text(text, encoding="utf-8")
    return path


def _stopped_payload(exc: ChainError, branch: str | None = None) -> dict[str, Any]:
    stopped: dict[str, Any] = {
        "branch": branch,
        "step": exc.step,
        "detail": exc.detail,
    }
    stopped.update(getattr(exc, "meta", None) or {})
    return stopped


def _run(
    argv: list[str],
    *,
    cwd: Path | None = None,
    timeout: int | None = GIT_TIMEOUT_SEC,
    env_extra: dict[str, str] | None = None,
    encoding: str | None = None,
) -> subprocess.CompletedProcess[str]:
    env = normalized_subprocess_env()
    if env_extra:
        env.update(env_extra)
    try:
        return subprocess.run(  # nosec B603 - shell 없이 고정 인자 목록으로 실행합니다
            argv,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            encoding=encoding,
            errors="replace" if encoding else None,
            env=env,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise ChainError("command", f"명령을 찾을 수 없습니다: {argv[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ChainError(
            "timeout", f"명령이 제한 시간({timeout}초)을 초과했습니다: {' '.join(argv)}"
        ) from exc


def _tail(text: str, limit: int = 600) -> str:
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[-limit:]


def _git(
    repo: Path, *args: str, env_extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return _run(["git", "-C", str(repo), *args], env_extra=env_extra)


def _make_temp_dir(prefix: str) -> Path:
    """병합 시험용 임시 폴더를 사용자 캐시 폴더 아래에 만듭니다.

    macOS 는 매일 새벽 $TMPDIR 에서 오래된 날짜의 파일을 지웁니다. uv 가 설치한
    파일은 옛 날짜를 유지해 시험 도중 .venv 일부가 사라질 수 있습니다.
    """
    parent = Path.home() / ".cache" / "refac_bid_box" / "merge-trees"
    parent.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=parent))


def parse_branches(raw_values: list[str]) -> list[str]:
    branches: list[str] = []
    for value in raw_values:
        for token in value.split(","):
            branch = token.strip()
            if not branch:
                continue
            if branch.startswith("refs/heads/"):
                branch = branch[len("refs/heads/") :]
            if branch in branches:
                raise ChainError("invalid_branch", f"같은 브랜치가 두 번 지정되었습니다: {branch}")
            branches.append(branch)
    if not branches:
        raise ChainError("invalid_branch", "병합할 브랜치를 하나 이상 지정하십시오")
    return branches


def map_branch_worktrees(repo: Path) -> dict[str, Path]:
    proc = _git(repo, "worktree", "list", "--porcelain")
    if proc.returncode != 0:
        raise ChainError("worktree_missing", f"git worktree list 실패: {_tail(proc.stderr)}")
    mapping: dict[str, Path] = {}
    worktree_path: Path | None = None
    for line in proc.stdout.splitlines():
        if line.startswith("worktree "):
            worktree_path = Path(line[len("worktree ") :].strip())
        elif line.startswith("branch "):
            ref = line[len("branch ") :].strip()
            if ref.startswith("refs/heads/") and worktree_path is not None:
                mapping[ref[len("refs/heads/") :]] = worktree_path
        elif not line.strip():
            worktree_path = None
    return mapping


def branch_exists(repo: Path, branch: str) -> bool:
    proc = _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
    return proc.returncode == 0


def _branch_tip(repo: Path, branch: str) -> str:
    proc = _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip().lower()


def _head_matches(expected: str | None, actual: str) -> bool:
    if not expected:
        return True
    exp = expected.strip().lower()
    act = actual.strip().lower()
    if not exp or not act:
        return False
    return act == exp or act.startswith(exp) or exp.startswith(act)


def _is_full_sha(value: str | None) -> bool:
    return bool(value) and FULL_SHA_RE.fullmatch(str(value).strip().lower()) is not None


def _full_sha_or_none(value: str | None) -> str | None:
    if not _is_full_sha(value):
        return None
    return str(value).strip().lower()


def _resolve_commit_sha(repo: Path, ref: str) -> str:
    proc = _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    if proc.returncode != 0:
        raise ChainError("merge", f"커밋을 확인할 수 없습니다: {ref}")
    sha = proc.stdout.strip().lower()
    if not _is_full_sha(sha):
        raise ChainError("merge", f"전체 커밋 SHA가 아닙니다: {ref} -> {sha or '없음'}")
    return sha


def _resolve_tree_sha(repo: Path, ref: str) -> str:
    proc = _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{tree}}")
    if proc.returncode != 0:
        raise ChainError("merge", f"트리를 확인할 수 없습니다: {ref}")
    sha = proc.stdout.strip().lower()
    if not _is_full_sha(sha):
        raise ChainError("merge", f"전체 트리 SHA가 아닙니다: {ref} -> {sha or '없음'}")
    return sha


def _remote_branch_sha(repo: Path, remote: str, base: str) -> tuple[bool, str | None, str]:
    proc = _git(repo, "ls-remote", "--heads", remote, f"refs/heads/{base}")
    if proc.returncode != 0:
        return False, None, _tail(proc.stderr or proc.stdout)
    expected_ref = f"refs/heads/{base}"
    found: str | None = None
    for line in proc.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] == expected_ref and _is_full_sha(parts[0]):
            found = parts[0].lower()
    return True, found, ""


def _worktree_status_snapshot(worktree: Path) -> str:
    proc = _git(worktree, "status", "--porcelain", "--untracked-files=all")
    if proc.returncode != 0:
        raise ChainError(
            "merge",
            f"작업 트리 상태를 확인할 수 없습니다: {_tail(proc.stderr or proc.stdout)}",
        )
    return proc.stdout


def _commit_parents(repo: Path, sha: str) -> list[str]:
    proc = _git(repo, "rev-list", "--parents", "-n", "1", sha)
    if proc.returncode != 0:
        raise ChainError("merge", f"병합 부모를 확인할 수 없습니다: {sha}")
    parts = proc.stdout.strip().split()
    if not parts:
        return []
    return [item.lower() for item in parts[1:]]


def _expected_heads(raw_values: list[str] | None, branches: list[str]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for raw in raw_values or []:
        value = str(raw or "").strip()
        if not value:
            continue
        if "=" in value:
            branch, expected = value.split("=", 1)
            branch = branch.strip()
            expected = expected.strip()
        elif len(branches) == 1:
            branch = branches[0]
            expected = value
        else:
            raise ChainError(
                "invalid_branch",
                f"--expected-head 는 BRANCH=SHA 형식이어야 합니다: {raw}",
            )
        if not branch or not expected:
            raise ChainError(
                "invalid_branch",
                f"--expected-head 형식이 올바르지 않습니다: {raw}",
            )
        mapping[branch] = expected.lower()
    return mapping


def _head_binding_skip(
    repo: Path,
    branch: str,
    expected: str | None,
    *,
    step: str = "merge",
) -> dict[str, Any] | None:
    if not expected:
        return None
    actual = _branch_tip(repo, branch)
    if _head_matches(expected, actual):
        return None
    return {
        "branch": branch,
        "step": step,
        "reason": "branch_head_changed",
        "detail": f"expected={expected[:12]} actual={actual[:12] or 'missing'}",
        "expected_head": expected,
        "actual_head": actual or None,
    }


def resolve_capsule(worktree: Path, explicit: str | None) -> str:
    if explicit:
        return explicit
    for argv in (
        ["config", "--worktree", "--get", "orca.capsule"],
        ["config", "--get", "orca.capsule"],
    ):
        proc = _git(worktree, *argv)
        if proc.returncode == 0 and proc.stdout.strip():
            value = proc.stdout.strip()
            candidate = Path(value)
            if not candidate.is_absolute():
                candidate = worktree / candidate
            return str(candidate)
    raise ChainError(
        "capsule_missing",
        f"워크트리 orca.capsule 설정이 없습니다: {worktree}. --capsule 로 지정하거나 작업 트리에서 설정하십시오",
    )


def _is_test_module(path: str) -> bool:
    name = Path(path).name
    if not name.endswith(".py"):
        return False
    return name.startswith("test_") or name.endswith("_test.py")


PYTEST_VALUE_OPTIONS = frozenset(
    {
        "-m",
        "-k",
        "-p",
        "-c",
        "-o",
        "-W",
        "--rootdir",
        "--ignore",
        "--deselect",
        "--junitxml",
        "--maxfail",
        "--confcutdir",
        "--basetemp",
        "--durations",
    }
)


def _capsule_command_specs(capsule: str | Path | None) -> list[VerificationCommand]:
    if not capsule:
        return []
    path = Path(capsule)
    if not path.is_file():
        return []
    try:
        commands = parse_capsule_list(load_capsule(path), "verification_commands")
    except (ContractError, OSError, ValueError):
        return []
    specs: list[VerificationCommand] = []
    for command in commands:
        try:
            specs.append(parse_verification_command(command))
        except ValueError:
            continue
    return specs


def _branch_has_path(repo: Path, branch: str, rel: str) -> bool:
    proc = _git(repo, "cat-file", "-e", f"{branch}:{rel}")
    return proc.returncode == 0


def _valid_test_target(repo: Path, branch: str, token: str) -> str | None:
    value = token.strip()
    if value.startswith("./"):
        value = value[2:]
    if not value or value.startswith("-") or "\\" in value or "::" in value:
        return None
    posix = PurePosixPath(value)
    if (
        posix.is_absolute()
        or ".." in posix.parts
        or not value.startswith("tests/")
        or not _is_test_module(value)
    ):
        return None
    if not _branch_has_path(repo, branch, value):
        return None
    return value


def _capsule_pytest_targets(repo: Path, branch: str, capsule: str | Path | None) -> list[str]:
    selected: list[str] = []
    for spec in _capsule_command_specs(capsule):
        if CAP_BACKEND_PYTEST not in spec.provides or "pytest" not in spec.argv:
            continue
        args = spec.argv[spec.argv.index("pytest") + 1 :]
        skip_next = False
        for arg in args:
            if skip_next:
                skip_next = False
                continue
            if arg in PYTEST_VALUE_OPTIONS:
                skip_next = True
                continue
            if arg.startswith("-"):
                continue
            target = _valid_test_target(repo, branch, arg)
            if target and target not in selected:
                selected.append(target)
    return selected


def _impacted_test_files(repo: Path, branch: str, changed_paths: list[str]) -> list[str]:
    try:
        from scripts import impacted_tests
    except (ModuleNotFoundError, ImportError):
        return []
    try:
        selected = impacted_tests.select_impacted_tests(changed_paths, repo)
    except (OSError, RuntimeError, ValueError):
        return []
    result: list[str] = []
    for path in selected:
        posix = PurePosixPath(path)
        if (
            path.startswith("tests/")
            and ".." not in posix.parts
            and _is_test_module(path)
            and _branch_has_path(repo, branch, path)
            and path not in result
        ):
            result.append(path)
    return result


def _branch_capabilities(repo: Path, base: str, branch: str) -> tuple[set[str], list[str]]:
    try:
        changed_files, _unique_new, rename_sources = get_git_changed_files(repo, base, branch)
    except (GateToolError, OSError):
        return set(), []
    paths = [*changed_files, *rename_sources]
    return required_capabilities(paths), paths


def derive_tests(
    repo: Path,
    base: str,
    branch: str,
    extra_tests: list[str],
    *,
    capsule: str | Path | None = None,
) -> list[str]:
    explicit: list[str] = []
    for item in extra_tests:
        value = item.strip()
        if value and value not in explicit:
            explicit.append(value)
    if explicit:
        return explicit
    tests: list[str] = []
    proc = _git(
        repo,
        "diff",
        "--diff-filter=ACMR",
        "--name-only",
        f"{base}...{branch}",
        "--",
        "tests/",
    )
    if proc.returncode == 0:
        for line in proc.stdout.splitlines():
            path = line.strip()
            if _is_test_module(path) and path not in tests:
                tests.append(path)
    if tests or capsule is None:
        return tests
    capabilities, changed_paths = _branch_capabilities(repo, base, branch)
    if CAP_BACKEND_PYTEST not in capabilities:
        return []
    capsule_tests = _capsule_pytest_targets(repo, branch, capsule)
    if capsule_tests:
        return capsule_tests
    return _impacted_test_files(repo, branch, changed_paths)


def derive_verify_commands(
    repo: Path,
    base: str,
    branch: str,
    capsule: str | Path | None,
    tests: list[str],
    verify: list[str],
) -> list[str]:
    result = list(verify)
    if not capsule or (not tests and not result):
        return result
    capabilities, _changed_paths = _branch_capabilities(repo, base, branch)
    if not capabilities:
        return result
    covered: set[str] = set()
    if tests:
        covered.add(CAP_BACKEND_PYTEST)
    for command in result:
        try:
            covered |= set(parse_verification_command(command).provides)
        except ValueError:
            continue
    missing = capabilities - covered - {CAP_BACKEND_PYTEST}
    if not missing:
        return result
    for command in _capsule_command_specs(capsule):
        provided = set(command.provides) - {CAP_BACKEND_PYTEST}
        if not provided or not (provided & missing):
            continue
        if command.source not in result:
            result.append(command.source)
            covered |= provided
            missing = capabilities - covered - {CAP_BACKEND_PYTEST}
            if not missing:
                break
    return result


def _failed_gate_descriptions(gates: dict[str, Any], max_failed_nodes: int = 5) -> list[str]:
    descriptions: list[str] = []
    for key, result in gates.items():
        if not isinstance(result, dict) or result.get("status") != "fail":
            continue
        label = str(result.get("name") or key)
        summary = str(result.get("summary") or "").strip()
        parts = [f"{label}({key}): {summary}" if summary else f"{label}({key})"]
        targets: list[str] = []
        results = result.get("results")
        if isinstance(results, list):
            for item in results:
                if not isinstance(item, dict):
                    continue
                target = str(item.get("target") or "?").strip()
                exit_code = item.get("exit_code")
                failed_nodes = item.get("failed_nodes")
                if isinstance(failed_nodes, list) and failed_nodes:
                    shown = ",".join(str(node) for node in failed_nodes[:max_failed_nodes])
                    if len(failed_nodes) > max_failed_nodes:
                        shown += f",...(+{len(failed_nodes) - max_failed_nodes})"
                    targets.append(f"{target} exit={exit_code} failed=[{shown}]")
                else:
                    targets.append(f"{target} exit={exit_code}")
        if not targets:
            target_files = result.get("target_files")
            if isinstance(target_files, list) and target_files:
                shown = ",".join(str(path) for path in target_files[:max_failed_nodes])
                if len(target_files) > max_failed_nodes:
                    shown += f",...(+{len(target_files) - max_failed_nodes})"
                targets.append(f"target_files=[{shown}]")
        if targets:
            parts.append("targets[" + " | ".join(targets) + "]")
        descriptions.append(" ".join(parts))
    return descriptions


def _tip_is_merge_commit(repo: Path, branch: str) -> bool:
    proc = _git(repo, "log", "-1", "--format=%P", branch)
    if proc.returncode != 0:
        return False
    return len(proc.stdout.split()) > 1


def derive_merge_message(repo: Path, branch: str, explicit: str | None, base: str = "main") -> str:
    if explicit:
        return explicit
    if _tip_is_merge_commit(repo, branch):
        proc = _git(repo, "log", "-1", "--no-merges", "--format=%s", f"{base}..{branch}")
    else:
        proc = _git(repo, "log", "-1", "--format=%s", branch)
    subject = proc.stdout.strip() if proc.returncode == 0 else ""
    if not subject:
        return f"merge: {branch} 병합"
    if subject.startswith("merge:"):
        return subject
    match = COMMIT_TITLE_RE.match(subject)
    if match:
        return f"merge: {match.group(1).strip()}"
    return f"merge: {subject}"


def validate_merge_message(repo: Path, message: str) -> None:
    """생성한 병합 커밋 제목을 validate_commit_message.py 와 같은 규칙으로 검사합니다."""
    try:
        from scripts.validate_commit_message import validate_commit_message
    except (ModuleNotFoundError, ImportError):
        try:
            from validate_commit_message import validate_commit_message  # type: ignore[no-redef]
        except (ModuleNotFoundError, ImportError):
            validate_commit_message = None  # type: ignore[assignment]
    if validate_commit_message is None:
        raise ChainError("commit_message", "커밋 메시지 검증 스크립트를 불러올 수 없습니다.")
    recent_proc = _git(repo, "log", "-40", "--format=%s", "HEAD")
    recent_subjects = (
        [line for line in recent_proc.stdout.splitlines() if line.strip()]
        if recent_proc.returncode == 0
        else []
    )
    ok, reason = validate_commit_message(message, recent_subjects)
    if not ok:
        raise ChainError(
            "commit_message",
            f"병합 커밋 제목이 규칙에 맞지 않습니다: {reason} (제목: {message})",
        )


def run_level1_gate(
    repo: Path,
    worktree: Path,
    base: str,
    branch: str,
    capsule: str,
    tests: list[str],
    verify: list[str],
    *,
    allow_rework_round_exceed: bool = False,
    reuse_info: dict[str, Any] | None = None,
) -> str:
    script = repo / "scripts" / "orca_level1_gate.py"
    if not script.exists():
        raise ChainError("level1_gate", f"Level 1 게이트 스크립트가 없습니다: {script}")
    argv = [
        sys.executable,
        str(script),
        "--base",
        base,
        "--branch",
        branch,
        "--repo",
        str(worktree),
        "--capsule",
        capsule,
        "--strict",
        "--record-evidence",
        "--json",
    ]
    for test in tests:
        argv.extend(["--tests", test])
    for command in verify:
        argv.extend(["--verify", command])
    if allow_rework_round_exceed:
        argv.append("--allow-rework-round-exceed")
    proc = _run(argv, cwd=repo)
    payload: dict[str, Any] | None = None
    if proc.stdout.strip():
        try:
            parsed = json.loads(proc.stdout)
            if isinstance(parsed, dict):
                payload = parsed
        except json.JSONDecodeError:
            payload = None
    if proc.returncode != 0 or payload is None or payload.get("verdict") != "pass":
        failing: list[str] = []
        failed_descriptions: list[str] = []
        if payload is not None:
            gates = payload.get("gates")
            if isinstance(gates, dict):
                for name, result in gates.items():
                    if isinstance(result, dict) and result.get("status") == "fail":
                        failing.append(str(name))
                failed_descriptions = _failed_gate_descriptions(gates)
        detail_parts = [f"exit={proc.returncode}"]
        if payload is not None:
            detail_parts.append(f"verdict={payload.get('verdict')}")
        if failing:
            detail_parts.append("failing=" + ",".join(failing))
        if failed_descriptions:
            detail_parts.append("failed=" + " || ".join(failed_descriptions))
        error_message = (payload or {}).get("error_message") or (payload or {}).get("error")
        if error_message:
            detail_parts.append(str(error_message))
        if payload is None:
            detail_parts.append(_tail(proc.stderr or proc.stdout))
        gate_json_path = save_level1_failure_json(repo, branch, payload, proc.stdout or "")
        detail_parts.append(f"gate_json={gate_json_path}")
        exc = ChainError("level1_gate", "; ".join(part for part in detail_parts if part))
        exc.meta["level1_gate_json"] = str(gate_json_path)
        raise exc
    if reuse_info is not None:
        reused = False
        gates = payload.get("gates")
        if isinstance(gates, dict):
            for result in gates.values():
                if not isinstance(result, dict):
                    continue
                raw_data = result.get("raw_data")
                if isinstance(raw_data, dict) and int(raw_data.get("reused_count") or 0) > 0:
                    reused = True
                    break
        reuse_info["reused"] = reused
    return f"verdict=pass tests={len(tests)}"


def _base_is_ancestor_of_branch(repo: Path, base: str, branch: str) -> bool:
    proc = _git(repo, "merge-base", "--is-ancestor", base, branch)
    if proc.returncode in (0, 1):
        return proc.returncode == 0
    raise ChainError(
        "full_suite",
        f"{base} 와 {branch} 의 병합 기준 확인 실패: {_tail(proc.stderr or proc.stdout)}",
    )


def _remove_temp_merge_worktree(repo: Path, worktree: Path) -> None:
    proc = _git(repo, "worktree", "remove", "--force", str(worktree))
    if proc.returncode != 0:
        shutil.rmtree(worktree, ignore_errors=True)
    _git(repo, "worktree", "prune")
    shutil.rmtree(worktree.parent, ignore_errors=True)


def _prepare_merge_result_worktree(repo: Path, base: str, branch: str) -> Path:
    """빌더 워크트리를 건드리지 않고 실제 병합과 같은 방향의 결과 트리를 만듭니다.

    base 를 분리 체크아웃한 뒤 브랜치를 --no-commit 병합해 HEAD 는 base,
    MERGE_HEAD 는 브랜치가 되게 합니다. 반대 방향(브랜치 위에 base 병합)은 트리는
    같아도 HEAD 이력에 base 의 최신 커밋이 없어, base 쪽 문서가 가리키는 커밋을
    찾지 못한 검증기가 실패합니다(2026-12-21 source_commit 사례).
    """
    tmp_root = _make_temp_dir("orca-merge-tree-")
    target = tmp_root / "wt"
    add = _git(repo, "worktree", "add", "--detach", str(target), base)
    if add.returncode != 0:
        shutil.rmtree(tmp_root, ignore_errors=True)
        raise ChainError(
            "full_suite",
            f"병합 결과 트리 워크트리 생성 실패: {_tail(add.stderr or add.stdout)}",
        )
    merge = _git(target, "merge", "--no-commit", "--no-ff", branch)
    if merge.returncode != 0:
        _git(target, "merge", "--abort")
        _remove_temp_merge_worktree(repo, target)
        raise ChainError(
            "merge",
            f"{branch} 를 {base} 에 병합하는 결과 트리 생성 실패: {_tail(merge.stderr or merge.stdout)}",
        )
    # merge_branch 가 병합 커밋 안에서 하는 source_commit 갱신을 똑같이 적용해야
    # 전량 시험 증거의 트리가 실제 병합 커밋 트리와 일치합니다.
    head = _git(target, "rev-parse", "--short=8", "HEAD")
    if head.returncode == 0 and head.stdout.strip():
        try:
            _refresh_state_source_commit(target, head.stdout.strip())
        except (ChainError, OSError) as exc:
            _git(target, "merge", "--abort")
            _remove_temp_merge_worktree(repo, target)
            raise ChainError(
                "full_suite", f"병합 결과 트리 CURRENT_STATE 갱신 실패: {exc}"
            ) from exc
    return target


def _checklist_normalize_rel(path: str) -> str:
    text = str(path).strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def _checklist_pattern_matches(path: str, pattern: str) -> bool:
    rel = _checklist_normalize_rel(path)
    pat = _checklist_normalize_rel(pattern)
    if not pat:
        return False
    if fnmatch.fnmatchcase(rel, pat):
        return True
    if "/**/" in pat and fnmatch.fnmatchcase(rel, pat.replace("/**/", "/")):
        return True
    if pat.endswith("/"):
        return rel.startswith(pat)
    return pat.endswith("/**") and rel == pat[:-3]


def _checklist_command_text(item: Mapping[str, Any]) -> str:
    kind = str(item.get("kind") or "")
    if kind == "command":
        command = item.get("command")
        if isinstance(command, list):
            return " ".join(str(token) for token in command)
        return str(command or "")
    if kind == "http":
        method = str(item.get("method") or "GET").upper()
        return f"{method} {item.get('url') or ''}".strip()
    return str(item.get("command") or item.get("check") or "사람 확인")


def _checklist_deferred_items(items: list[Any], files: list[str]) -> list[dict[str, Any]]:
    deferred: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if "pre_merge" not in list(item.get("stages") or []):
            continue
        if item.get("slow"):
            continue
        kind = item.get("kind")
        if kind not in ("http", "manual"):
            continue
        paths = list(item.get("paths") or [])
        if not any(
            _checklist_pattern_matches(file, str(pattern)) for file in files for pattern in paths
        ):
            continue
        title = item.get("title")
        deferred.append(
            {
                "id": item.get("id"),
                "area": item.get("area"),
                "name": title,
                "title": title,
                "kind": kind,
                "command": _checklist_command_text(item),
                "reason": "배포 직후 확인",
            }
        )
    return deferred


def _checklist_changed_files(repo: Path, base: str, branch: str) -> tuple[list[str], str]:
    proc = _git(repo, "diff", "--name-only", f"{base}...{branch}")
    if proc.returncode != 0:
        proc = _git(repo, "diff", "--name-only", base, branch)
    if proc.returncode != 0:
        return [], f"고친 파일 목록을 구하지 못했습니다: {_tail(proc.stderr or proc.stdout)}"
    return sorted({line.strip() for line in proc.stdout.splitlines() if line.strip()}), ""


def _checklist_tree_and_commit(repo: Path, run_cwd: Path, branch: str) -> tuple[str, str]:
    branch_commit = ""
    if branch:
        proc = _git(repo, "rev-parse", branch)
        if proc.returncode == 0:
            branch_commit = proc.stdout.strip()
    tree_id = ""
    proc = _git(run_cwd, "write-tree")
    if proc.returncode == 0:
        tree_id = proc.stdout.strip()
    if not tree_id and branch:
        proc = _git(repo, "rev-parse", f"{branch}^{{tree}}")
        if proc.returncode == 0:
            tree_id = proc.stdout.strip()
    return tree_id, branch_commit


def _checklist_normalize_result(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    item_id = raw.get("id")
    title = raw.get("title") or raw.get("name")
    status = raw.get("status") or raw.get("result") or "unknown"
    reason = raw.get("reason") or raw.get("detail") or ""
    entry: dict[str, Any] = {
        "id": item_id,
        "title": title,
        "kind": raw.get("kind") or "command",
        "status": str(status),
        "reason": str(reason),
    }
    if raw.get("duration_ms") is not None:
        entry["duration_ms"] = raw.get("duration_ms")
    return entry


def run_system_checklist_warning(
    repo: Path,
    run_cwd: Path,
    base: str,
    branch: str,
    tree_label: str,
    *,
    branches: list[str] | None = None,
    files: list[str] | None = None,
    branch_commits: dict[str, str] | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    checked_at = datetime.now(UTC).isoformat(timespec="seconds")
    tree_id, branch_commit = _checklist_tree_and_commit(repo, run_cwd, branch)
    if branches is None:
        branch_field: dict[str, Any] = {"branch": branch}
        branch_commit_field: Any = branch_commit or None
    else:
        branch_field = {"branches": list(branches)}
        resolved: dict[str, str | None] = {}
        for name in branches:
            commit = (branch_commits or {}).get(name)
            if not commit:
                proc = _git(repo, "rev-parse", name)
                if proc.returncode == 0:
                    commit = proc.stdout.strip()
            resolved[name] = commit or None
        branch_commit_field = resolved
    record_path = repo / SYSTEM_CHECKLIST_MERGE_RECORD_REL
    result: dict[str, Any] = {
        "checked_at": checked_at,
        **branch_field,
        "base": base,
        "branch_commit": branch_commit_field,
        "merge_tree": tree_id or None,
        "status": "ok",
        "reason": "",
        "items": [],
        "post_deploy": [],
        "warnings": [],
        "elapsed_seconds": 0.0,
    }
    warnings: list[str] = result["warnings"]

    script_path = run_cwd / "scripts" / "system_checklist.py"
    if not script_path.is_file():
        script_path = repo / "scripts" / "system_checklist.py"
    config_path = run_cwd / "config" / "system_checklist.yaml"
    if not config_path.is_file():
        config_path = repo / "config" / "system_checklist.yaml"

    def fatal(reason: str) -> None:
        result["reason"] = reason
        warnings.append(reason)

    items: list[Any] = []
    if not script_path.is_file():
        fatal("실행기 없음: scripts/system_checklist.py")
    elif not config_path.is_file():
        fatal("목록 파일 없음: config/system_checklist.yaml")
    else:
        try:
            config_data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            fatal(f"목록 파일을 읽지 못했습니다: {type(exc).__name__}: {exc}")
        else:
            if not isinstance(config_data, dict) or not isinstance(config_data.get("items"), list):
                fatal("목록 파일에 items 배열이 없습니다.")
            else:
                items = list(config_data.get("items") or [])

    if not warnings:
        if files is not None:
            changed_files = list(files)
            files_error = ""
        else:
            changed_files, files_error = _checklist_changed_files(repo, base, branch)
        if files_error:
            fatal(files_error)
        else:
            deferred = _checklist_deferred_items(items, changed_files)
            result["post_deploy"] = deferred
            if changed_files:
                argv = [
                    sys.executable,
                    str(script_path),
                    "run",
                    "--config",
                    str(config_path),
                    "--record-root",
                    str(repo),
                    "--stage",
                    "pre_merge",
                    "--files",
                    *changed_files,
                    "--kinds",
                    "command",
                    "--json",
                ]
                proc: subprocess.CompletedProcess[str] | None = None
                total_budget = float(SYSTEM_CHECKLIST_TOTAL_TIMEOUT_SECONDS)
                try:
                    proc = _run(
                        argv,
                        cwd=run_cwd,
                        timeout=total_budget + SYSTEM_CHECKLIST_KILL_GRACE_SECONDS,
                        env_extra={
                            "SYSTEM_CHECKLIST_ITEM_TIMEOUT_SECONDS": str(
                                SYSTEM_CHECKLIST_ITEM_TIMEOUT_SECONDS
                            ),
                            "SYSTEM_CHECKLIST_TOTAL_TIMEOUT_SECONDS": str(total_budget),
                        },
                        encoding="utf-8",
                    )
                except ChainError as exc:
                    if exc.step == "timeout":
                        fatal(
                            f"전체 시간 제한 {SYSTEM_CHECKLIST_TOTAL_TIMEOUT_SECONDS}초와 "
                            f"결과 정리 {SYSTEM_CHECKLIST_KILL_GRACE_SECONDS}초를 초과했습니다"
                        )
                    else:
                        fatal(f"실행기 호출 실패: {exc.detail}")
                if proc is not None:
                    if proc.returncode == 2:
                        detail = _tail((proc.stderr or proc.stdout or "").strip())
                        fatal(
                            "목록·입력 오류로 점검하지 못했습니다(종료 코드 2)"
                            + (f": {detail}" if detail else "")
                        )
                    elif not (proc.stdout or "").strip():
                        detail = _tail((proc.stderr or proc.stdout or "").strip())
                        fatal(
                            f"실행 결과 JSON 이 없습니다(종료 코드 {proc.returncode})"
                            + (f": {detail}" if detail else "")
                        )
                    else:
                        try:
                            parsed = json.loads(proc.stdout)
                        except json.JSONDecodeError as exc:
                            fatal(f"실행 결과 JSON 해석 실패: {exc}")
                        else:
                            parsed_dict: dict[str, Any] = {}
                            if isinstance(parsed, list):
                                raw_results: Any = parsed
                            elif isinstance(parsed, dict):
                                parsed_dict = parsed
                                raw_results = parsed.get("results")
                                if raw_results is None:
                                    raw_results = parsed.get("items")
                            else:
                                raw_results = None
                            if not isinstance(raw_results, list):
                                fatal("실행 결과에서 항목 결과 목록을 찾지 못했습니다.")
                            else:
                                normalized = [
                                    entry
                                    for entry in (
                                        _checklist_normalize_result(raw) for raw in raw_results
                                    )
                                    if entry is not None
                                ]
                                result["items"] = normalized
                                for entry in normalized:
                                    if entry["status"] == "pass":
                                        continue
                                    label = entry.get("id") or entry.get("title") or "?"
                                    warnings.append(
                                        f"{label} {entry['status']}: {entry.get('reason') or ''}".strip()
                                    )
                                unmapped = parsed_dict.get("unmapped")
                                if isinstance(unmapped, list) and unmapped:
                                    warnings.append(
                                        "매핑되지 않은 파일: "
                                        + ", ".join(str(item) for item in unmapped)
                                    )
                                if proc.returncode not in (0, 1, 3):
                                    detail = _tail((proc.stderr or proc.stdout or "").strip())
                                    warnings.append(
                                        f"실행기 종료 코드 {proc.returncode}"
                                        + (f": {detail}" if detail else "")
                                    )
            for entry in deferred:
                label = entry.get("id") or entry.get("title") or "?"
                title = entry.get("title") or ""
                shown = f"{label} ({title})" if title and title != label else label
                warnings.append(
                    f"배포 직후 확인할 항목 {shown}: {entry.get('command') or '(명령 없음)'}"
                )
            if not result["items"] and not deferred:
                warnings.append("고친 파일과 이어진 항목 없음")
            elif not result["items"] and deferred:
                warnings.append("고친 파일과 이어진 pre_merge command 항목 없음")

    elapsed = time.monotonic() - started
    result["elapsed_seconds"] = round(elapsed, 3)
    result["status"] = "ok" if not warnings else "warn"
    if not result["reason"] and warnings:
        result["reason"] = warnings[0]

    record_line = json.loads(json.dumps(result, ensure_ascii=False))
    try:
        record_path.parent.mkdir(parents=True, exist_ok=True)
        with record_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record_line, ensure_ascii=False) + "\n")
    except OSError as exc:
        warnings.append(f"점검 기록 저장 실패: {type(exc).__name__}: {exc}")
        result["status"] = "warn"
        if not result["reason"]:
            result["reason"] = warnings[-1]
        result["elapsed_seconds"] = round(time.monotonic() - started, 3)
    return result


def _checklist_exception_result(
    repo: Path,
    run_cwd: Path,
    base: str,
    branch: str,
    tree_label: str,
    exc: Exception,
) -> dict[str, Any]:
    checked_at = datetime.now(UTC).isoformat(timespec="seconds")
    tree_id, branch_commit = _checklist_tree_and_commit(repo, run_cwd, branch)
    reason = f"기능 점검표 실행 예외: {type(exc).__name__}: {exc}"
    result: dict[str, Any] = {
        "checked_at": checked_at,
        "branch": branch,
        "base": base,
        "branch_commit": branch_commit or None,
        "merge_tree": tree_id or None,
        "status": "warn",
        "reason": reason,
        "items": [],
        "post_deploy": [],
        "warnings": [reason],
        "elapsed_seconds": 0.0,
    }
    try:
        record_path = repo / SYSTEM_CHECKLIST_MERGE_RECORD_REL
        record_path.parent.mkdir(parents=True, exist_ok=True)
        with record_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(result, ensure_ascii=False) + "\n")
    except OSError as write_exc:
        result["warnings"].append(f"점검 기록 저장 실패: {type(write_exc).__name__}: {write_exc}")
    return result


def _batch_system_checklist_warning(
    repo: Path,
    base: str,
    base_head: str,
    base_tree: str,
    base_ts: int,
    plan_steps: list[dict[str, Any]],
) -> dict[str, Any]:
    branches = [str(step["branch"]) for step in plan_steps]
    branch_infos = [
        {
            "branch": str(step["branch"]),
            "message": str(step.get("message") or f"merge: {step['branch']}"),
        }
        for step in plan_steps
    ]
    changed: set[str] = set()
    for step in plan_steps:
        files, error = _checklist_changed_files(repo, base, str(step["branch"]))
        if not error:
            changed.update(files)
    try:
        attempt = _simulate_batch_attempt(repo, base, base_head, base_tree, base_ts, branch_infos)
    except Exception as exc:
        return _checklist_exception_result(repo, repo, base, "", "merge_tree", exc)
    try:
        return run_system_checklist_warning(
            repo,
            attempt["worktree"],
            base,
            "",
            "merge_tree",
            branches=branches,
            files=sorted(changed),
        )
    except Exception as exc:
        return _checklist_exception_result(repo, attempt["worktree"], base, "", "merge_tree", exc)
    finally:
        _cleanup_batch_attempt(repo, attempt)


def system_checklist_warning_lines(info: Any) -> list[str]:
    if isinstance(info, list):
        entries = info
    elif isinstance(info, Mapping):
        entries = [info]
    else:
        entries = []
    lines: list[str] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        warnings = list(entry.get("warnings") or [])
        for warning in warnings:
            lines.append(f"WARN 기능 점검표: {warning}")
        if not warnings and entry.get("reason"):
            lines.append(f"WARN 기능 점검표: {entry.get('reason')}")
    return lines


def run_full_suite_gate(
    repo: Path,
    worktree: Path,
    base: str = "main",
    branch: str = "",
    reuse_info: dict[str, Any] | None = None,
    checklist_info: dict[str, Any] | None = None,
) -> str:
    script = repo / "scripts" / "premerge_full_suite_gate.py"
    if not script.exists():
        raise ChainError("full_suite", f"전량 시험 게이트 스크립트가 없습니다: {script}")
    tree = "branch_tree"
    run_cwd = worktree
    temp_worktree: Path | None = None
    conflict: ChainError | None = None
    command = [sys.executable, str(script), "--record"]
    if branch and not _base_is_ancestor_of_branch(repo, base, branch):
        try:
            temp_worktree = _prepare_merge_result_worktree(repo, base, branch)
        except ChainError as exc:
            if exc.step != "merge":
                raise
            # 병합 결과 트리를 만들 수 없는 충돌 브랜치는 기존처럼 브랜치 워크트리
            # 기록만 남기고(병합 체인은 곧바로 merge 단계에서 멈춥니다) 기록 오류가
            # 있으면 그 오류를 우선 보고합니다.
            conflict = exc
        else:
            tree = "merge_tree"
            run_cwd = temp_worktree
            command.append("--merge-result-tree")
    try:
        proc = _run(command, cwd=run_cwd)
        if checklist_info is not None:
            try:
                checklist_result = run_system_checklist_warning(repo, run_cwd, base, branch, tree)
            except Exception as exc:
                checklist_result = _checklist_exception_result(
                    repo, run_cwd, base, branch, tree, exc
                )
            checklist_info.update(checklist_result)
    finally:
        if temp_worktree is not None:
            _remove_temp_merge_worktree(repo, temp_worktree)
    if proc.returncode != 0:
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        summary = ""
        for line in reversed(combined.splitlines()):
            if any(token in line for token in ("passed", "failed", "error")):
                summary = line.strip()
                break
        raise ChainError(
            "full_suite",
            f"exit={proc.returncode}; {summary or _tail(combined)}",
        )
    if reuse_info is not None:
        output = proc.stdout or ""
        reuse_info["reused"] = "(reused " in output or "기록 재사용" in output
        reuse_info["tree"] = tree
    if conflict is not None:
        raise conflict
    return "full_suite_recorded"


def check_on_base(repo: Path, base: str) -> None:
    proc = _git(repo, "branch", "--show-current")
    current = proc.stdout.strip()
    if proc.returncode != 0 or current != base:
        raise ChainError(
            "not_on_base",
            f"현재 브랜치가 {base} 가 아닙니다: {current or '(detached)'}",
        )


def _is_promotion_branch(repo: Path, base: str, branch: str) -> bool:
    """병합 대상 브랜치가 판정 승격 증거(artifacts/judge_promotion/)를 바꾸는지 봅니다."""
    proc = _git(repo, "diff", "--name-only", f"{base}...{branch}", "--", PROMOTION_EVIDENCE_PREFIX)
    if proc.returncode != 0:
        raise ChainError(
            "merge",
            f"승격 브랜치 판별 실패: {_tail(proc.stderr or proc.stdout)}",
        )
    return any(line.strip() for line in proc.stdout.splitlines())


def _refresh_state_source_commit(repo: Path, pre_merge_head: str) -> bool:
    """병합 커밋 트리 안에서 CURRENT_STATE 의 source_commit 을 갱신해 스테이징합니다.

    갱신이나 스테이징이 실패하면 작업 트리를 원래 내용으로 되돌린 뒤 멈춥니다.
    `git merge --abort` 는 스테이징되지 않은 작업 트리 변경을 보존하므로, 여기서
    되돌리지 않으면 main 작업 트리에 수정된 CURRENT_STATE 가 남습니다.
    """
    state_path = repo / CURRENT_STATE_REL
    if not state_path.is_file():
        return False
    try:
        text = state_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ChainError("merge", f"CURRENT_STATE 읽기 실패: {exc}") from exc
    match = STATE_SOURCE_COMMIT_RE.search(text)
    if match is None:
        return False
    updated = text[: match.start(1)] + pre_merge_head + text[match.end(1) :]
    if updated == text:
        return False
    try:
        state_path.write_text(updated, encoding="utf-8")
    except OSError as exc:
        _restore_state_text(state_path, text)
        raise ChainError("merge", f"CURRENT_STATE 갱신 실패: {exc}") from exc
    add = _git(repo, "add", CURRENT_STATE_REL.as_posix())
    if add.returncode != 0:
        _restore_state_text(state_path, text)
        raise ChainError(
            "merge",
            f"CURRENT_STATE 스테이징 실패: {_tail(add.stderr or add.stdout)}",
        )
    return True


def _restore_state_text(state_path: Path, text: str) -> None:
    with contextlib.suppress(OSError):
        state_path.write_text(text, encoding="utf-8")


def _merge_guard_error(detail: str, reason: str) -> ChainError:
    exc = ChainError("merge", detail)
    exc.meta["reason"] = reason
    return exc


def _abort_merge_attempt(
    repo: Path,
    pre_merge_head: str,
    *,
    expected_merge_tree: str | None = None,
    expected_unstaged: str | None = None,
    expected_untracked: str | None = None,
) -> bool:
    head = _git(repo, "rev-parse", "--verify", "HEAD")
    current = head.stdout.strip().lower() if head.returncode == 0 else ""
    if current != pre_merge_head:
        return False
    if expected_merge_tree is not None:
        index_tree = _git(repo, "write-tree")
        if index_tree.returncode != 0 or index_tree.stdout.strip().lower() != expected_merge_tree:
            return False
    if expected_unstaged is not None:
        unstaged = _git(repo, "diff", "--binary")
        if unstaged.returncode != 0 or unstaged.stdout != expected_unstaged:
            return False
    if expected_untracked is not None:
        untracked = _git(repo, "ls-files", "--others", "--exclude-standard")
        if untracked.returncode != 0 or untracked.stdout != expected_untracked:
            return False
    _git(repo, "merge", "--abort")
    head = _git(repo, "rev-parse", "--verify", "HEAD")
    current = head.stdout.strip().lower() if head.returncode == 0 else ""
    merge_head = _resolve_git_path(repo, "MERGE_HEAD")
    if current != pre_merge_head or merge_head.exists():
        _git(repo, "reset", "--hard", pre_merge_head)
    abort_head = _resolve_git_path(repo, "MERGE_MSG")
    if abort_head.exists():
        with contextlib.suppress(OSError):
            abort_head.unlink()
    return True


def merge_branch(
    repo: Path,
    branch: str,
    message: str,
    *,
    promotion: bool = False,
    commit_date: str | None = None,
    expected_head: str | None = None,
    expected_base: str | None = None,
    expected_tree: str | None = None,
    strict: bool = False,
    candidate_sha: str | None = None,
    expected_candidate: str | None = None,
    base_sha: str | None = None,
    verified_tree: str | None = None,
    judge: bool = False,
) -> str:
    candidate_expected = expected_head or candidate_sha or expected_candidate
    expected_base_ref = expected_base or base_sha
    expected_tree_ref = expected_tree or verified_tree
    strict = bool(strict or judge)
    head_before = _git(repo, "rev-parse", "--short=8", "HEAD")
    short_pre_merge_head = head_before.stdout.strip() if head_before.returncode == 0 else ""
    pre_merge_head = _resolve_commit_sha(repo, "HEAD")
    if expected_base_ref:
        if strict and not _is_full_sha(expected_base_ref):
            raise _merge_guard_error(
                f"기준 SHA 는 전체 SHA 여야 합니다: {expected_base_ref}", "invalid_expected_base"
            )
        expected_base_sha = _resolve_commit_sha(repo, expected_base_ref)
        if pre_merge_head != expected_base_sha:
            raise _merge_guard_error(
                f"기준 브랜치가 기대한 SHA 와 다릅니다: expected={expected_base_sha} actual={pre_merge_head}",
                "base_changed",
            )
    if candidate_expected:
        if strict and not _is_full_sha(candidate_expected):
            raise _merge_guard_error(
                f"후보 SHA 는 전체 SHA 여야 합니다: {candidate_expected}",
                "invalid_expected_candidate",
            )
        candidate_sha_full = _resolve_commit_sha(repo, candidate_expected)
        if (
            _is_full_sha(candidate_expected)
            and candidate_sha_full != candidate_expected.strip().lower()
        ):
            raise _merge_guard_error(
                f"후보 SHA 가 고정값과 다릅니다: expected={candidate_expected} actual={candidate_sha_full}",
                "candidate_changed",
            )
    else:
        candidate_sha_full = _resolve_commit_sha(repo, branch)
    branch_tip = _branch_tip(repo, branch)
    if _is_full_sha(branch_tip) and branch_tip != candidate_sha_full:
        raise _merge_guard_error(
            f"브랜치가 고정 후보 SHA 와 다릅니다: branch={branch_tip} candidate={candidate_sha_full}",
            "candidate_changed",
        )
    expected_tree_sha: str | None = None
    if expected_tree_ref:
        if strict and not _is_full_sha(expected_tree_ref):
            raise _merge_guard_error(
                f"검증 트리 SHA 는 전체 SHA 여야 합니다: {expected_tree_ref}",
                "invalid_expected_tree",
            )
        expected_tree_sha = _resolve_tree_sha(repo, expected_tree_ref)
        if (
            _is_full_sha(expected_tree_ref)
            and expected_tree_sha != expected_tree_ref.strip().lower()
        ):
            raise _merge_guard_error(
                f"검증 트리 SHA 가 고정값과 다릅니다: expected={expected_tree_ref} actual={expected_tree_sha}",
                "invalid_expected_tree",
            )
    pre_merge_unstaged_proc = _git(repo, "diff", "--binary")
    pre_merge_unstaged = (
        pre_merge_unstaged_proc.stdout if pre_merge_unstaged_proc.returncode == 0 else None
    )
    pre_merge_untracked_proc = _git(repo, "ls-files", "--others", "--exclude-standard")
    pre_merge_untracked = (
        pre_merge_untracked_proc.stdout if pre_merge_untracked_proc.returncode == 0 else None
    )
    proc = _git(repo, "merge", "--no-ff", "--no-commit", candidate_sha_full)
    if proc.returncode != 0:
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        _abort_merge_attempt(repo, pre_merge_head)
        raise _merge_guard_error(f"merge 실패: {_tail(combined)}", "merge_failed")
    if not _resolve_git_path(repo, "MERGE_HEAD").exists():
        _abort_merge_attempt(repo, pre_merge_head)
        raise _merge_guard_error(f"병합할 변경이 없습니다: {branch}", "nothing_to_merge")
    merge_head_sha = _resolve_commit_sha(repo, "MERGE_HEAD")
    if merge_head_sha != candidate_sha_full:
        _abort_merge_attempt(repo, pre_merge_head)
        raise _merge_guard_error(
            f"MERGE_HEAD 가 고정 후보 SHA 와 다릅니다: expected={candidate_sha_full} actual={merge_head_sha}",
            "merge_head_mismatch",
        )
    tip_after_merge = _branch_tip(repo, branch)
    if _is_full_sha(tip_after_merge) and tip_after_merge != candidate_sha_full:
        _abort_merge_attempt(repo, pre_merge_head)
        raise _merge_guard_error(
            f"병합 중 후보 브랜치가 이동했습니다: expected={candidate_sha_full} actual={tip_after_merge}",
            "candidate_changed",
        )
    if not promotion and short_pre_merge_head:
        try:
            _refresh_state_source_commit(repo, short_pre_merge_head)
        except ChainError:
            _abort_merge_attempt(repo, pre_merge_head)
            raise
        except OSError as exc:
            _abort_merge_attempt(repo, pre_merge_head)
            raise ChainError("merge", f"CURRENT_STATE 갱신 실패: {exc}") from exc
    staged = _git(repo, "write-tree")
    if staged.returncode != 0 or not _is_full_sha(staged.stdout.strip()):
        _abort_merge_attempt(repo, pre_merge_head)
        raise _merge_guard_error(
            f"병합 결과 트리를 확인할 수 없습니다: {_tail(staged.stderr or staged.stdout)}",
            "merge_tree_unavailable",
        )
    staged_tree = staged.stdout.strip().lower()
    if expected_tree_sha is not None and staged_tree != expected_tree_sha:
        _abort_merge_attempt(
            repo,
            pre_merge_head,
            expected_merge_tree=staged_tree,
            expected_unstaged=pre_merge_unstaged,
            expected_untracked=pre_merge_untracked,
        )
        raise _merge_guard_error(
            f"병합 결과 트리가 검증 트리와 다릅니다: expected={expected_tree_sha} actual={staged_tree}",
            "merge_tree_mismatch",
        )
    commit_env = (
        {"GIT_AUTHOR_DATE": commit_date, "GIT_COMMITTER_DATE": commit_date} if commit_date else None
    )
    commit = _git(repo, "commit", "-m", message, env_extra=commit_env)
    if commit.returncode != 0:
        combined = (commit.stdout or "") + "\n" + (commit.stderr or "")
        _abort_merge_attempt(
            repo,
            pre_merge_head,
            expected_merge_tree=staged_tree,
            expected_unstaged=pre_merge_unstaged,
            expected_untracked=pre_merge_untracked,
        )
        raise _merge_guard_error(f"merge 커밋 실패: {_tail(combined)}", "commit_failed")
    merge_head = _resolve_git_path(repo, "MERGE_HEAD")
    if merge_head.exists():
        _abort_merge_attempt(
            repo,
            pre_merge_head,
            expected_merge_tree=staged_tree,
            expected_unstaged=pre_merge_unstaged,
            expected_untracked=pre_merge_untracked,
        )
        raise _merge_guard_error(f"MERGE_HEAD 가 남아 있습니다: {merge_head}", "merge_head_left")
    new_head = _resolve_commit_sha(repo, "HEAD")
    parents = _commit_parents(repo, new_head)
    if parents != [pre_merge_head, candidate_sha_full]:
        _abort_merge_attempt(
            repo,
            pre_merge_head,
            expected_merge_tree=staged_tree,
            expected_unstaged=pre_merge_unstaged,
            expected_untracked=pre_merge_untracked,
        )
        raise _merge_guard_error(
            f"병합 커밋 부모가 기대와 다릅니다: expected={[pre_merge_head, candidate_sha_full]} actual={parents}",
            "merge_parents_mismatch",
        )
    final_tree = _resolve_tree_sha(repo, new_head)
    if final_tree != staged_tree or (
        expected_tree_sha is not None and final_tree != expected_tree_sha
    ):
        _abort_merge_attempt(
            repo,
            pre_merge_head,
            expected_merge_tree=staged_tree,
            expected_unstaged=pre_merge_unstaged,
            expected_untracked=pre_merge_untracked,
        )
        raise _merge_guard_error(
            f"병합 커밋 결과가 검증 트리와 다릅니다: expected={expected_tree_sha or staged_tree} actual={final_tree}",
            "merge_result_mismatch",
        )
    head = _git(repo, "rev-parse", "--short", "HEAD")
    return head.stdout.strip() if head.returncode == 0 else ""


def _resolve_git_path(repo: Path, name: str) -> Path:
    proc = _git(repo, "rev-parse", "--git-path", name)
    if proc.returncode != 0 or not proc.stdout.strip():
        return repo / ".git" / name
    path = Path(proc.stdout.strip())
    return path if path.is_absolute() else repo / path


def _failure_blocks(output: str) -> list[list[str]]:
    """validate_agent_rules 출력에서 [FAIL] 검사명과 상세 줄을 묶어 돌려줍니다."""
    blocks: list[list[str]] = []
    for line in output.splitlines():
        if line.startswith("[FAIL] "):
            blocks.append([line[len("[FAIL] ") :].strip()])
        elif blocks and line.startswith("       "):
            blocks[-1].append(line.strip())
    return blocks


def _is_state_refresh_only_failure(output: str) -> bool:
    blocks = _failure_blocks(output)
    if len(blocks) != 1:
        return False
    name, *details = blocks[0]
    if name != "CURRENT_STATE 필수 필드":
        return False
    detail = " ".join(details)
    return "source_commit" in detail and "뒤처짐" in detail


def validate_rules(repo: Path, *, allow_state_refresh: bool = False) -> str:
    script = repo / "scripts" / "validate_agent_rules.py"
    if not script.exists():
        raise ChainError("rules", f"규칙 검증 스크립트가 없습니다: {script}")
    argv = [sys.executable, str(script)]
    if not allow_state_refresh:
        argv.append("--quiet")
    proc = _run(argv, cwd=repo)
    if proc.returncode == 0:
        return "pass" if allow_state_refresh else "quiet"
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    if allow_state_refresh and _is_state_refresh_only_failure(combined):
        return "state_refresh_required"
    raise ChainError("rules", f"exit={proc.returncode}; {_tail(combined)}")


def push_base(
    repo: Path,
    remote: str,
    base: str,
    *,
    expected_sha: str | None = None,
    expected_remote: str | None = None,
    expected_remote_absent: bool = False,
    merge_sha: str | None = None,
    expected_merge_sha: str | None = None,
    expected_remote_sha: str | None = None,
) -> dict[str, Any]:
    target_ref = expected_sha or merge_sha or expected_merge_sha
    remote_expect = expected_remote if expected_remote is not None else expected_remote_sha
    if target_ref:
        if not _is_full_sha(target_ref):
            raise ChainError("push", f"푸시 대상은 전체 커밋 SHA 여야 합니다: {target_ref}")
        target_sha = _resolve_commit_sha(repo, target_ref)
        if target_sha != str(target_ref).strip().lower():
            raise ChainError(
                "push",
                f"푸시 대상 SHA 가 고정값과 다릅니다: expected={target_ref} actual={target_sha}",
            )
        local_tip = _branch_tip(repo, base)
        if local_tip != target_sha:
            raise ChainError(
                "push",
                f"로컬 기준 브랜치가 고정 푸시 대상과 다릅니다: {base}={local_tip or 'missing'} expected={target_sha}",
            )
    else:
        target_sha = _resolve_commit_sha(repo, f"refs/heads/{base}")

    remote_ok, remote_sha, remote_err = _remote_branch_sha(repo, remote, base)
    if not remote_ok:
        raise ChainError("push", f"원격 기준 브랜치 조회 실패: {remote_err or '출력 없음'}")
    if remote_sha == target_sha:
        return {
            "status": "already_remote",
            "merge_sha": target_sha,
            "remote_sha": remote_sha,
            "pushed": False,
        }
    if expected_remote_absent:
        if remote_sha is not None:
            raise ChainError(
                "push",
                f"원격 기준 브랜치가 처음에 없어야 하는데 존재합니다: {remote} {base}={remote_sha}",
            )
    elif remote_expect is not None:
        normalized_expect = str(remote_expect).strip().lower()
        if normalized_expect in {"", "absent", "none", "missing"}:
            if remote_sha is not None:
                raise ChainError(
                    "push",
                    f"원격 기준 브랜치가 없어야 하는데 존재합니다: {remote} {base}={remote_sha}",
                )
        else:
            if not _is_full_sha(normalized_expect):
                raise ChainError("push", f"원격 기대 SHA 는 전체 SHA 여야 합니다: {remote_expect}")
            if remote_sha != normalized_expect:
                raise ChainError(
                    "push",
                    f"원격 기준 브랜치가 기대한 SHA 와 다릅니다: expected={normalized_expect} actual={remote_sha or 'absent'}",
                )
    if remote_sha is not None:
        ancestor = _git(repo, "merge-base", "--is-ancestor", remote_sha, target_sha)
        if ancestor.returncode != 0:
            raise ChainError(
                "push",
                f"원격 기준 브랜치가 빨리 감기 조건을 충족하지 않습니다: remote={remote_sha} target={target_sha}",
            )

    local_before = _branch_tip(repo, base)
    if local_before != target_sha:
        raise ChainError(
            "push",
            f"전송 직전 로컬 기준 브랜치가 고정 SHA 와 다릅니다: {base}={local_before or 'missing'} expected={target_sha}",
        )
    proc = _git(repo, "push", remote, f"{target_sha}:refs/heads/{base}")
    pushed_output = (proc.stdout or "") + "\n" + (proc.stderr or "")
    confirmed_ok, confirmed_sha, confirmed_err = _remote_branch_sha(repo, remote, base)
    if not confirmed_ok:
        raise ChainError(
            "push",
            f"푸시 뒤 원격 기준 브랜치를 확인할 수 없습니다(성공 처리 금지): {confirmed_err or '출력 없음'}",
        )
    if confirmed_sha != target_sha:
        raise ChainError(
            "push",
            f"원격 기준 브랜치 SHA 가 검증된 병합 SHA 와 다릅니다: expected={target_sha} actual={confirmed_sha or 'absent'}; {_tail(pushed_output)}",
        )
    local_after = _branch_tip(repo, base)
    if local_after != target_sha:
        raise ChainError(
            "push",
            f"푸시 중 로컬 기준 브랜치가 변경되었습니다: {base}={local_after or 'missing'} expected={target_sha}",
        )
    return {
        "status": "pushed" if proc.returncode == 0 else "confirmed_after_error",
        "merge_sha": target_sha,
        "remote_sha": confirmed_sha,
        "pushed": True,
    }


BANDIT_ARGV = ["uv", "run", "bandit", "-c", "pyproject.toml", "-r", "src/", "scripts/"]
BANDIT_TIMEOUT_SECONDS = 600
BANDIT_PATH_PREFIXES = ("src/", "scripts/")


def _changed_bandit_paths(repo: Path, base_ref: str, head_ref: str = "HEAD") -> list[str]:
    proc = _git(repo, "diff", "--name-only", "--no-renames", f"{base_ref}..{head_ref}")
    if proc.returncode != 0:
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        raise ChainError(
            "bandit",
            f"병합 결과의 변경 경로를 확인할 수 없습니다: {_tail(combined) or '출력 없음'}",
        )
    return [
        path
        for path in (line.strip() for line in proc.stdout.splitlines())
        if path and path.endswith(".py") and path.startswith(BANDIT_PATH_PREFIXES)
    ]


def run_bandit_gate(
    repo: Path,
    base_ref: str,
    head_ref: str = "HEAD",
    targets: list[str] | None = None,
) -> tuple[bool, str]:
    if targets is None:
        targets = _changed_bandit_paths(repo, base_ref, head_ref)
    if not targets:
        return False, "src/ scripts/ 파이썬 변경 없음"
    try:
        proc = _run(list(BANDIT_ARGV), cwd=repo, timeout=BANDIT_TIMEOUT_SECONDS)
    except ChainError as exc:
        raise ChainError("bandit", f"bandit 검사를 실행할 수 없습니다: {exc.detail}") from exc
    except OSError as exc:
        raise ChainError(
            "bandit",
            f"bandit 검사를 실행할 수 없습니다: {type(exc).__name__}: {exc}",
        ) from exc
    if proc.returncode != 0:
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        raise ChainError(
            "bandit",
            f"bandit 검사 실패 (exit {proc.returncode}): {_tail(combined) or '출력 없음'}",
        )
    sample = ", ".join(targets[:5]) + (" 등" if len(targets) > 5 else "")
    return True, f"bandit 통과 ({len(targets)}개 경로: {sample})"


def cleanup_remote_branch(
    repo: Path,
    remote: str,
    base: str,
    branch: str,
    *,
    active_branches: set[str] | None = None,
) -> dict[str, Any]:
    """푸시 뒤 origin/<base> 에 병합된 원격 작업 브랜치만 삭제합니다.

    실패해도 예외를 던지지 않고 사유를 담은 기록을 돌려줍니다. 원격에 브랜치가
    없거나 미병합이거나 보호 대상(기준·main·master·활성 워크트리)이면 건너킵니다.
    """
    entry: dict[str, Any] = {
        "branch": branch,
        "status": "skipped",
        "reason": "",
        "detail": "",
    }
    if branch in PROTECTED_REMOTE_BRANCHES or branch == base:
        entry["reason"] = "protected_branch"
        return entry
    if active_branches and branch in active_branches:
        entry["reason"] = "active_worktree"
        return entry
    try:
        fetch = _git(repo, "fetch", "--prune", remote)
        if fetch.returncode != 0:
            entry["status"] = "failed"
            entry["reason"] = "fetch_failed"
            entry["detail"] = _tail(fetch.stderr or fetch.stdout)
            return entry
        remote_ref = f"refs/remotes/{remote}/{branch}"
        if _git(repo, "rev-parse", "--verify", "--quiet", remote_ref).returncode != 0:
            entry["reason"] = "remote_branch_missing"
            return entry
        base_ref = f"refs/remotes/{remote}/{base}"
        ancestor = _git(repo, "merge-base", "--is-ancestor", remote_ref, base_ref)
        if ancestor.returncode == 1:
            entry["reason"] = "not_merged"
            return entry
        if ancestor.returncode != 0:
            entry["status"] = "failed"
            entry["reason"] = "merge_check_failed"
            entry["detail"] = _tail(ancestor.stderr or ancestor.stdout)
            return entry
        delete = _git(repo, "push", remote, "--delete", branch)
        if delete.returncode != 0:
            entry["status"] = "failed"
            entry["reason"] = "delete_failed"
            entry["detail"] = _tail(delete.stderr or delete.stdout)
            return entry
    except ChainError as exc:
        entry["status"] = "failed"
        entry["reason"] = "git_error"
        entry["detail"] = exc.detail
        return entry
    entry["status"] = "deleted"
    entry["reason"] = "merged_into_remote_base"
    return entry


def _is_worker_env_file(path: Path) -> bool:
    """생성된 머리말과 허용 목록 본문이 그대로인 최소 .env 인지 판별합니다."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return False
    raw_lines = [line.rstrip("\r") for line in text.splitlines()]
    if not raw_lines or raw_lines[0].strip() != WORKER_ENV_HEADER:
        return False
    keys_order = {key: index for index, key in enumerate(WORKER_ENV_ALLOWED_KEYS)}
    last_rank = -1
    seen: set[str] = set()
    for line in raw_lines[1:]:
        if not line.strip():
            continue
        if line != line.strip() or "=" not in line:
            return False
        key, value = line.split("=", 1)
        if key in seen or not key or not value:
            return False
        seen.add(key)
        if key in keys_order:
            rank = keys_order[key]
            if rank <= last_rank:
                return False
            last_rank = rank
        elif key == WORKER_ENV_SECRET_KEY:
            if not SECRET_KEY_HEX_RE.fullmatch(value):
                return False
            if last_rank >= len(WORKER_ENV_ALLOWED_KEYS):
                return False
            last_rank = len(WORKER_ENV_ALLOWED_KEYS)
        elif key == WORKER_ENV_MEILI_KEY:
            if value != WORKER_ENV_MEILI_PLACEHOLDER:
                return False
            if last_rank >= len(WORKER_ENV_ALLOWED_KEYS) + 1:
                return False
            last_rank = len(WORKER_ENV_ALLOWED_KEYS) + 1
        else:
            return False
    return True


FRONTEND_DIST_REL = "frontend/dist"


def _git_path_is_ignored(worktree: Path, path: str) -> bool:
    proc = _git(worktree, "check-ignore", "-q", "--", path)
    return proc.returncode == 0


def _is_prep_tool_ignored_path(worktree: Path, path: str, archive_cache: bool) -> bool:
    entries = path.strip().strip('"').split(" -> ")
    if not entries:
        return False
    for part in entries:
        components = [item for item in part.replace("\\", "/").split("/") if item]
        if not components:
            return False
        if archive_cache and components[0] == ".cache":
            continue
        if any(
            item in DISPOSABLE_CACHE_DIRS or item in PREP_TOOL_IGNORED_DIRS for item in components
        ):
            continue
        if (
            len(components) >= 2
            and components[0] == "frontend"
            and components[1] == "dist"
            and _git_path_is_ignored(worktree, FRONTEND_DIST_REL)
        ):
            continue
        directory_components = (
            components if part.replace("\\", "/").endswith("/") else components[:-1]
        )
        if any(item.endswith(".egg-info") for item in directory_components):
            continue
        if components == [".env"] and _is_worker_env_file(worktree / ".env"):
            continue
        return False
    return True


def _is_duplicate_source_copy(repo: Path, worktree: Path, path: str) -> bool:
    """주 저장소의 같은 경로에 같은 내용이 남는 data/sources 원문 사본인지 판별합니다."""
    parts = PurePosixPath(path).parts
    if parts[:2] != ("data", "sources") or ".." in parts:
        return False
    original = repo / path
    # 주 저장소 쪽이 링크를 거쳐 워크트리를 가리키면 지우는 순간 원본이 사라집니다.
    if original.resolve().is_relative_to(worktree.resolve()):
        return False
    identical, _ = _identical_regular_file(worktree / path, original)
    return identical


def dirty_worktree_entries(
    worktree: Path, *, archive_cache: bool = False, repo: Path | None = None
) -> list[str]:
    """커밋되지 않은 변경·untracked·ignored 항목 중 보존이 필요한 것을 돌려줍니다."""
    plain = _git(worktree, "status", "--porcelain", "--untracked-files=all")
    if plain.returncode != 0:
        raise ChainError(
            "cleanup",
            f"워크트리 상태 확인 실패: {_tail(plain.stderr or plain.stdout)}",
        )
    dirty: list[str] = [line.rstrip() for line in plain.stdout.splitlines() if line.strip()]
    # -z 는 한글·공백 경로를 따옴표나 8진수 표기 없이 그대로 돌려줍니다.
    ignored = _run(
        [
            "git",
            "-C",
            str(worktree),
            "status",
            "--porcelain=v1",
            "-z",
            "--ignored",
            "--untracked-files=all",
        ],
        encoding="utf-8",
    )
    if ignored.returncode != 0:
        raise ChainError(
            "cleanup",
            f"워크트리 상태 확인 실패: {_tail(ignored.stderr or ignored.stdout)}",
        )
    for record in ignored.stdout.split("\0"):
        if not record.startswith("!! "):
            continue
        entry = record[3:]
        if _is_prep_tool_ignored_path(worktree, entry, archive_cache):
            continue
        if repo is not None and _is_duplicate_source_copy(repo, worktree, entry):
            continue
        dirty.append(record)
    return dirty


def unmerged_commits(repo: Path, base: str, branch: str) -> str:
    proc = _git(repo, "log", "--oneline", f"{base}..{branch}")
    if proc.returncode != 0:
        raise ChainError(
            "cleanup",
            f"미병합 커밋 확인 실패: {_tail(proc.stderr or proc.stdout)}",
        )
    return proc.stdout.strip()


def resolve_orca_bin() -> str:
    configured = os.environ.get("ORCA_BIN") or "orca"
    if os.name != "nt":
        return configured
    return shutil.which(configured) or configured


ARCHIVE_MANIFEST_FILENAME = "archive_manifest.json"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _identical_regular_file(source: Path, candidate: Path) -> tuple[bool, str | None]:
    """심볼릭 링크를 따라가지 않고 두 일반 파일의 크기와 SHA-256 이 같은지 봅니다."""
    try:
        source_stat = source.lstat()
        candidate_stat = candidate.lstat()
    except OSError:
        return False, None
    if not stat.S_ISREG(source_stat.st_mode) or not stat.S_ISREG(candidate_stat.st_mode):
        return False, None
    if source_stat.st_size != candidate_stat.st_size:
        return False, None
    try:
        source_hash = _sha256_file(source)
        candidate_hash = _sha256_file(candidate)
    except OSError:
        return False, None
    if source_hash != candidate_hash:
        return False, source_hash
    return True, source_hash


def _remove_archive_destination(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _archive_directory(
    repo: Path,
    worktree: Path,
    evidence_target: Path,
    source_root: Path,
    target_root: Path,
    copied: list[dict[str, Any]],
    skipped: list[dict[str, Any]],
) -> None:
    target_root.mkdir(parents=True, exist_ok=True)

    def recurse(source_dir: Path, target_dir: Path) -> None:
        with os.scandir(source_dir) as iterator:
            entries = sorted(iterator, key=lambda entry: entry.name)
        for entry in entries:
            source_path = Path(entry.path)
            relative_path = source_path.relative_to(worktree).as_posix()
            destination = target_dir / entry.name
            archive_path = destination.relative_to(evidence_target).as_posix()
            if entry.is_symlink():
                link_target = os.readlink(source_path)
                destination.parent.mkdir(parents=True, exist_ok=True)
                _remove_archive_destination(destination)
                os.symlink(link_target, destination)
                copied.append(
                    {
                        "relative_path": relative_path,
                        "archive_path": archive_path,
                        "type": "symlink",
                        "link_target": link_target,
                        "original_path": str(source_path),
                    }
                )
                continue
            if entry.is_dir(follow_symlinks=False):
                destination.mkdir(parents=True, exist_ok=True)
                recurse(source_path, destination)
                continue
            identical, digest = _identical_regular_file(source_path, repo / relative_path)
            if identical:
                skipped.append(
                    {
                        "relative_path": relative_path,
                        "archive_path": archive_path,
                        "sha256": digest,
                        "original_path": str(repo / relative_path),
                    }
                )
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            _remove_archive_destination(destination)
            shutil.copy2(source_path, destination)
            if digest is None:
                digest = _sha256_file(source_path)
            copied.append(
                {
                    "relative_path": relative_path,
                    "archive_path": archive_path,
                    "sha256": digest,
                    "original_path": str(source_path),
                }
            )

    recurse(source_root, target_root)


def _dirty_entry_preserved_by_archive(entry: str, archived_paths: set[str]) -> bool:
    text = entry.strip()
    if " -> " in text:
        text = text.rsplit(" -> ", 1)[-1].strip()
    if len(text) >= 4 and text[2] == " ":
        text = text[3:].strip()
    if text.startswith('"') and text.endswith('"'):
        try:
            decoded = json.loads(text)
        except json.JSONDecodeError:
            decoded = text.strip('"')
        text = str(decoded)
    path = text.replace("\\", "/")
    return path.startswith(".orca/") and path in archived_paths


def cleanup_worktree(
    repo: Path,
    worktree: Path,
    branch: str,
    *,
    base: str = "main",
    archive_cache: bool = False,
    archive_stats: dict[str, int] | None = None,
) -> str:
    evidence_source = worktree / ".orca"
    evidence_target = repo / ".orca" / "evidence" / f"wt_{worktree.name}"
    copied: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    archived = False
    try:
        if evidence_source.is_dir() and not evidence_source.is_symlink():
            archived = True
            _archive_directory(
                repo,
                worktree,
                evidence_target,
                evidence_source,
                evidence_target,
                copied,
                skipped,
            )
        cache_source = worktree / ".cache"
        if archive_cache and cache_source.is_dir() and not cache_source.is_symlink():
            archived = True
            _archive_directory(
                repo,
                worktree,
                evidence_target,
                cache_source,
                evidence_target / ".cache",
                copied,
                skipped,
            )
        if archived:
            manifest = {
                "schema": "ORCA_WORKTREE_ARCHIVE_MANIFEST_V1",
                "worktree": str(worktree),
                "repo": str(repo),
                "archive": str(evidence_target),
                "copied_count": len(copied),
                "skipped_count": len(skipped),
                "copied": copied,
                "skipped": skipped,
            }
            _write_json_atomic(evidence_target / ARCHIVE_MANIFEST_FILENAME, manifest)
        if archive_stats is not None:
            archive_stats["archive_copied"] = len(copied)
            archive_stats["archive_skipped"] = len(skipped)
    except OSError as exc:
        raise ChainError("cleanup", f"워크트리 증거 복사 실패: {exc}") from exc

    if worktree.exists():
        pending = unmerged_commits(repo, base, branch)
        if pending:
            sample = ", ".join(pending.splitlines()[:3])
            raise ChainError(
                "cleanup",
                f"미병합 커밋이 있어 워크트리 제거를 거부합니다(워크트리 보존): {sample}",
            )
        dirty = dirty_worktree_entries(worktree, archive_cache=archive_cache, repo=repo)
        archived_paths = {
            str(entry.get("relative_path") or "")
            for entry in (copied + skipped)
            if isinstance(entry, dict) and entry.get("relative_path")
        }
        if archived_paths and dirty:
            dirty = [
                entry
                for entry in dirty
                if not _dirty_entry_preserved_by_archive(entry, archived_paths)
            ]
        if dirty:
            sample = ", ".join(dirty[:5])
            hint = ""
            if any(".cache" in item for item in dirty):
                hint = " (.cache 는 --archive-cache 를 주면 증거로 보관 뒤 제거합니다)"
            raise ChainError(
                "cleanup",
                "워크트리에 커밋되지 않은 변경·untracked·ignored 파일이 있어 강제 제거를 "
                f"중단했습니다(워크트리 보존){hint}: {sample}",
            )

    orca_bin = resolve_orca_bin()
    orca_proc = _run(
        [orca_bin, "worktree", "rm", "--worktree", f"path:{worktree}", "--force", "--json"],
        timeout=600,
    )
    if orca_proc.returncode != 0 or worktree.exists():
        detail = _tail(orca_proc.stderr or orca_proc.stdout)
        raise ChainError(
            "cleanup",
            f"orca worktree rm 실패(워크트리 보존, git force 우회 없음): {detail or 'worktree 잔존'}",
        )
    _git(repo, "worktree", "prune")

    if branch_exists(repo, branch):
        delete_proc = _git(repo, "branch", "-d", branch)
        if delete_proc.returncode != 0:
            raise ChainError(
                "cleanup",
                f"브랜치 삭제 실패: {_tail(delete_proc.stderr or delete_proc.stdout)}",
            )
    return str(evidence_target)


def _timed_step(
    state: dict[str, Any], timing_key: str, func: Callable[..., Any], *args: Any, **kwargs: Any
) -> tuple[Any, float]:
    started = time.monotonic()
    try:
        result = func(*args, **kwargs)
    finally:
        elapsed = round(time.monotonic() - started, 3)
        timings = state.setdefault("timings", {})
        timings[timing_key] = round(float(timings.get(timing_key, 0.0)) + elapsed, 3)
    return result, elapsed


BATCH_EVIDENCE_REL = Path(".cache/premerge_full_suite_evidence.batch.json")
CANONICAL_FULL_SUITE_COMMAND = "uv run pytest tests/ -q -m not data_assets"


def _batch_evidence_path(repo: Path) -> Path:
    proc = _git(repo, "rev-parse", "--git-common-dir")
    if proc.returncode == 0 and proc.stdout.strip():
        common = Path(proc.stdout.strip())
        common = (repo / common).resolve() if not common.is_absolute() else common.resolve()
        root = common.parent if common.name == ".git" else common
        return root / BATCH_EVIDENCE_REL
    return (repo / BATCH_EVIDENCE_REL).resolve()


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def _batch_capsule_map(raw_values: list[str] | None) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for raw in raw_values or []:
        if "=" not in raw:
            raise ChainError("invalid_branch", f"--batch-capsule 형식이 올바르지 않습니다: {raw}")
        branch, capsule = raw.split("=", 1)
        branch = branch.strip()
        capsule = capsule.strip()
        if branch and capsule:
            mapping[branch] = capsule
    return mapping


def _batch_message_map(raw_values: list[str] | None) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for raw in raw_values or []:
        if "=" not in raw:
            raise ChainError("invalid_branch", f"--batch-message 형식이 올바르지 않습니다: {raw}")
        branch, message = raw.split("=", 1)
        branch = branch.strip()
        message = message.strip()
        if branch and message:
            mapping[branch] = message
    return mapping


def _cleanup_batch_attempt(repo: Path, attempt: dict[str, Any]) -> None:
    wt = attempt.get("worktree")
    if isinstance(wt, Path) and wt.exists():
        _git(repo, "worktree", "remove", "--force", str(wt))
    _git(repo, "worktree", "prune")
    tmp_root = attempt.get("tmp_root")
    if isinstance(tmp_root, Path):
        shutil.rmtree(tmp_root, ignore_errors=True)


BATCH_COMMIT_STEP_SECONDS = 1


def _batch_base_timestamp(base_commit_ts: int, branch_count: int, now_ts: int) -> int:
    """묶음 병합 커밋 시각의 기준을 정합니다.

    커밋 시각은 기준에서 1초씩 더해 순서를 만듭니다. 직전 main 커밋만 기준으로 삼으면
    묶음 병합이 이어질수록 실제 시각보다 뒤처지므로, 마지막 커밋이 계획 시각이 되게
    합니다. 직전 커밋보다 앞선 시각은 쓰지 않으며, 그때 생기는 몇 초의 차이는 병합 전
    전량 시험이 도는 동안 지나갑니다.
    """
    return max(base_commit_ts, now_ts - branch_count * BATCH_COMMIT_STEP_SECONDS)


def _simulate_batch_attempt(
    repo: Path,
    base: str,
    base_head: str,
    base_tree: str,
    base_ts: int,
    branch_infos: list[dict[str, Any]],
) -> dict[str, Any]:
    tmp_root = _make_temp_dir("orca-batch-merge-")
    wt = tmp_root / "wt"
    add = _git(repo, "worktree", "add", "--detach", str(wt), base_head)
    if add.returncode != 0:
        shutil.rmtree(tmp_root, ignore_errors=True)
        raise ChainError(
            "full_suite", f"묶음 시험 워크트리 생성 실패: {_tail(add.stderr or add.stdout)}"
        )
    attempt: dict[str, Any] = {
        "tmp_root": tmp_root,
        "worktree": wt,
        "steps": [],
        "conflicts": [],
        "final_tree": base_tree,
        "head": base_head,
    }
    current_head = base_head
    current_tree = base_tree
    try:
        for info in branch_infos:
            branch = info["branch"]
            tip_proc = _git(repo, "rev-parse", "--verify", f"{branch}^{{commit}}")
            tip = tip_proc.stdout.strip()
            merge = _git(wt, "merge", "--no-ff", "--no-commit", branch)
            if merge.returncode != 0 or not _resolve_git_path(wt, "MERGE_HEAD").exists():
                combined = (merge.stdout or "") + "\n" + (merge.stderr or "")
                if merge.returncode != 0:
                    _git(wt, "merge", "--abort")
                attempt["conflicts"].append(
                    {
                        "branch": branch,
                        "step": "merge",
                        "reason": "merge_conflict",
                        "detail": _tail(combined),
                    }
                )
                continue
            pre_short = current_head[:8]
            try:
                _refresh_state_source_commit(wt, pre_short)
            except ChainError:
                _git(wt, "merge", "--abort")
                raise
            ts = base_ts + (len(attempt["steps"]) + 1) * BATCH_COMMIT_STEP_SECONDS
            commit_date = f"{ts} +0000"
            commit = _git(
                wt,
                "commit",
                "-m",
                info["message"],
                env_extra={"GIT_AUTHOR_DATE": commit_date, "GIT_COMMITTER_DATE": commit_date},
            )
            if commit.returncode != 0:
                combined = (commit.stdout or "") + "\n" + (commit.stderr or "")
                _git(wt, "merge", "--abort")
                raise ChainError("merge", f"묶음 시뮬레이션 커밋 실패: {_tail(combined)}")
            new_head = _git(wt, "rev-parse", "HEAD").stdout.strip()
            tree = _git(wt, "rev-parse", "HEAD^{tree}").stdout.strip()
            if not new_head or not tree:
                raise ChainError("merge", f"묶음 시뮬레이션 결과를 읽지 못했습니다: {branch}")
            attempt["steps"].append(
                {
                    "branch": branch,
                    "merge_head": tip,
                    "tree": tree,
                    "commit": new_head,
                    "commit_date": commit_date,
                    "message": info["message"],
                }
            )
            current_head = new_head
            current_tree = tree
        attempt["head"] = current_head
        attempt["final_tree"] = current_tree
    except Exception:
        _cleanup_batch_attempt(repo, attempt)
        raise
    return attempt


def _run_batch_full_suite_gate(
    repo: Path,
    attempt: dict[str, Any],
    plan_evidence: dict[str, Any],
) -> tuple[subprocess.CompletedProcess[str], Path]:
    tmp_root = attempt["tmp_root"]
    plan_path = tmp_root / "batch_plan.json"
    evidence_tmp = tmp_root / "batch_evidence.json"
    plan_path.write_text(json.dumps(plan_evidence, ensure_ascii=False), encoding="utf-8")
    script = repo / "scripts" / "premerge_full_suite_gate.py"
    if not script.exists():
        raise ChainError("full_suite", f"전량 시험 게이트 스크립트가 없습니다: {script}")
    command = [
        sys.executable,
        str(script),
        "--record",
        "--batch-plan",
        str(plan_path),
        "--evidence-path",
        str(evidence_tmp),
    ]
    return _run(command, cwd=attempt["worktree"]), evidence_tmp


def _plan_evidence_payload(
    base: str,
    base_tree: str,
    steps: list[dict[str, Any]],
    final_tree: str,
) -> dict[str, Any]:
    return {
        "base": base,
        "base_tree": base_tree,
        "branches": [step["branch"] for step in steps],
        "steps": [
            {
                "branch": step["branch"],
                "merge_head": step["merge_head"],
                "tree": step["tree"],
            }
            for step in steps
        ],
        "final_tree": final_tree,
    }


def _attempt_batch_plan(
    repo: Path,
    base: str,
    base_head: str,
    base_tree: str,
    base_ts: int,
    infos_by_branch: dict[str, dict[str, Any]],
    branches: list[str],
    state: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], str]:
    gate_results = state.setdefault("_gate_results", {})
    infos = [infos_by_branch[branch] for branch in branches if branch in infos_by_branch]
    attempt = _simulate_batch_attempt(repo, base, base_head, base_tree, base_ts, infos)
    dropped: list[dict[str, Any]] = list(attempt["conflicts"])
    try:
        steps = attempt["steps"]
        if not steps:
            return None, dropped, "병합 가능한 브랜치가 남아 있지 않습니다."
        plan_evidence = _plan_evidence_payload(base, base_tree, steps, attempt["final_tree"])
        tested_key = tuple((step["branch"], step["merge_head"]) for step in steps)
        if tested_key not in gate_results:
            (proc, evidence_tmp), _premerge_elapsed = _timed_step(
                state,
                "premerge",
                _run_batch_full_suite_gate,
                repo,
                attempt,
                plan_evidence,
            )
            evidence_data: dict[str, Any] | None = None
            if proc.returncode == 0 and evidence_tmp.exists():
                try:
                    parsed = json.loads(evidence_tmp.read_text(encoding="utf-8"))
                    if isinstance(parsed, dict):
                        evidence_data = parsed
                except (OSError, json.JSONDecodeError):
                    evidence_data = None
            gate_results[tested_key] = (
                proc.returncode,
                _tail((proc.stdout or "") + "\n" + (proc.stderr or "")),
                evidence_data,
            )
        returncode, detail, evidence_data = gate_results[tested_key]
        if returncode == 0:
            return (
                {
                    "steps": steps,
                    "final_tree": attempt["final_tree"],
                    "evidence": evidence_data,
                    "evidence_plan": plan_evidence,
                },
                dropped,
                "",
            )
        if len(steps) == 1:
            dropped.append(
                {
                    "branch": steps[0]["branch"],
                    "step": "full_suite",
                    "reason": "full_suite_failed",
                    "detail": detail,
                }
            )
            return None, dropped, detail
        mid = len(steps) // 2
        left_branches = [step["branch"] for step in steps[:mid]]
        right_branches = [step["branch"] for step in steps[mid:]]
        left_plan, left_dropped, _ = _attempt_batch_plan(
            repo,
            base,
            base_head,
            base_tree,
            base_ts,
            infos_by_branch,
            left_branches,
            state,
        )
        right_plan, right_dropped, _ = _attempt_batch_plan(
            repo,
            base,
            base_head,
            base_tree,
            base_ts,
            infos_by_branch,
            right_branches,
            state,
        )
        dropped.extend(left_dropped)
        dropped.extend(right_dropped)
        if left_plan is not None and right_plan is not None:
            combined_branches = [
                *[step["branch"] for step in left_plan["steps"]],
                *[step["branch"] for step in right_plan["steps"]],
            ]
            combined_branches = [
                step["branch"] for step in steps if step["branch"] in combined_branches
            ]
            combined_detail = detail
            if combined_branches != [step["branch"] for step in steps]:
                combined_plan, combined_dropped, combined_detail = _attempt_batch_plan(
                    repo,
                    base,
                    base_head,
                    base_tree,
                    base_ts,
                    infos_by_branch,
                    combined_branches,
                    state,
                )
                dropped.extend(combined_dropped)
                if combined_plan is not None:
                    return combined_plan, dropped, detail
            for step in steps:
                dropped.append(
                    {
                        "branch": step["branch"],
                        "step": "full_suite",
                        "reason": "batch_full_suite_interaction",
                        "detail": combined_detail or detail,
                    }
                )
            return None, dropped, combined_detail or detail
        return left_plan or right_plan, dropped, detail
    finally:
        _cleanup_batch_attempt(repo, attempt)


def _publish_batch_evidence(repo: Path, plan: dict[str, Any]) -> str:
    target = _batch_evidence_path(repo)
    evidence_data = plan.get("evidence")
    if not isinstance(evidence_data, dict) or not evidence_data:
        raise ChainError("evidence", "묶음 전량 시험 증거 파일을 읽지 못했습니다.")
    plan_evidence = plan["evidence_plan"]
    steps = plan_evidence["steps"]
    if evidence_data.get("exit_code") != 0:
        raise ChainError(
            "evidence",
            f"묶음 전량 시험 종료 코드가 0이 아닙니다 (exit_code={evidence_data.get('exit_code')}).",
        )
    evidence_final_tree = str(evidence_data.get("final_tree") or "").strip()
    if evidence_final_tree.lower() != str(plan_evidence["final_tree"]).lower():
        raise ChainError(
            "evidence",
            "묶음 전량 시험 증거의 최종 트리가 계획 트리와 일치하지 않습니다 "
            f"(증거 {evidence_final_tree[:8] or '없음'}, 계획 {str(plan_evidence['final_tree'])[:8]}).",
        )
    if evidence_data.get("worktree_clean") is not True:
        raise ChainError(
            "evidence", "묶음 전량 시험 작업 트리가 깨끗하지 않습니다 (worktree_clean)."
        )
    data = dict(evidence_data)
    data["kind"] = "batch"
    data["suite"] = "full"
    data["target"] = "tests/"
    if str(data.get("scope", "full")).strip() == "reduced":
        if "--ignore=" not in str(data.get("command") or ""):
            raise ChainError(
                "evidence",
                "축소 묶음 시험 증거의 명령 문자열에 제외 대상(--ignore)이 없습니다.",
            )
        data["scope"] = "reduced"
    else:
        data["scope"] = "full"
    data["base"] = plan_evidence["base"]
    data["base_tree"] = plan_evidence["base_tree"]
    data["branches"] = plan_evidence["branches"]
    data["steps"] = steps
    data["final_tree"] = plan_evidence["final_tree"]
    data["tree"] = plan_evidence["final_tree"]
    data.setdefault("commit", plan["steps"][-1].get("commit", ""))
    try:
        _write_json_atomic(target, data)
    except OSError as exc:
        raise ChainError("evidence", f"묶음 증거 기록 실패 ({target}): {exc}") from exc
    return str(target)


def _batch_created_summary(created: list[dict[str, Any]]) -> str:
    return ", ".join(f"{item['branch']}@{str(item['head'])[:8]}" for item in created)


def _rollback_batch_commits(
    repo: Path,
    base_head: str,
    created: list[dict[str, Any]],
    state: dict[str, Any],
    stop: dict[str, Any],
) -> None:
    """푸시 전 실패 시 이번 실행이 만든 커밋만 base_head 로 되돌립니다."""
    if not created:
        return
    summary = _batch_created_summary(created)
    head_proc = _git(repo, "rev-parse", "HEAD")
    head_now = head_proc.stdout.strip() if head_proc.returncode == 0 else ""
    last_head = str(created[-1]["head"])
    commit_rows = [{"branch": item["branch"], "head": item["head"]} for item in created]
    result: dict[str, Any] = {
        "base_head": base_head,
        "created_commits": commit_rows,
        "rolled_back": [],
        "remaining_commits": [],
    }
    if not head_now or head_now != last_head:
        result["remaining_commits"] = commit_rows
        result["reason"] = "head_changed"
        stop["detail"] = (
            f"{stop.get('detail', '')} / 되돌리지 않음: 현재 HEAD({head_now[:8] or '없음'})가 "
            f"마지막 생성 커밋({last_head[:8]})과 다릅니다. 남은 커밋: {summary}"
        ).strip()
        state["rollback"] = result
        return
    reset = _git(repo, "reset", "--keep", base_head)
    if reset.returncode != 0:
        result["remaining_commits"] = commit_rows
        result["reason"] = "reset_failed"
        result["error"] = _tail(reset.stderr or reset.stdout)
        stop["detail"] = (
            f"{stop.get('detail', '')} / 되돌리기 실패: {result['error']} 남은 커밋: {summary}"
        ).strip()
        state["rollback"] = result
        return
    branches = [str(item["branch"]) for item in created]
    result["rolled_back"] = branches
    result["reason"] = "rolled_back"
    state["rollback"] = result
    state["rolled_back"] = branches
    for item in created:
        step_entry = item.get("step_entry")
        if isinstance(step_entry, dict):
            step_entry["status"] = "rolled_back"
            step_entry["detail"] = f"{step_entry.get('detail', '')} (rolled_back)".strip()


def run_batch_chain(args: argparse.Namespace) -> dict[str, Any]:
    repo = Path(args.repo).expanduser().resolve()
    if not (repo / ".git").exists():
        raise ChainError("invalid_repo", f"Git 저장소가 아닙니다: {repo}")
    branches = parse_branches(args.branches)
    expected_heads = _expected_heads(getattr(args, "expected_head", None), branches)
    check_on_base(repo, args.base)
    for branch in branches:
        if branch_exists(repo, branch) and _is_promotion_branch(repo, args.base, branch):
            single_args = argparse.Namespace(**{**vars(args), "batch": False})
            return run_chain_single(single_args)

    worktrees = map_branch_worktrees(repo)
    verify = list(args.verify or [])
    extra_tests = list(args.tests or [])
    batch_capsules = _batch_capsule_map(getattr(args, "batch_capsule", None))
    batch_messages = _batch_message_map(getattr(args, "batch_message", None))
    state: dict[str, Any] = {
        "ok": True,
        "repo": str(repo),
        "base": args.base,
        "remote": args.remote,
        "merged": [],
        "cleanup_pending": [],
        "remote_branch_cleanup": [],
        "stopped": None,
        "steps": [],
        "skipped": [],
        "system_checklist": None,
        "timings": {
            "level1_gate": 0.0,
            "premerge": 0.0,
            "merge": 0.0,
            "push": 0.0,
            "cleanup": 0.0,
        },
        "reused": {"level1_gate": False, "premerge": False},
        "batch": None,
        "rolled_back": [],
        "rollback": None,
    }
    steps = state["steps"]
    skipped = state["skipped"]
    active_infos: list[dict[str, Any]] = []
    infos_by_branch: dict[str, dict[str, Any]] = {}
    for branch in branches:
        try:
            if not branch_exists(repo, branch):
                raise ChainError("branch_missing", f"브랜치가 없습니다: {branch}")
            worktree = worktrees.get(branch)
            if worktree is None or not worktree.is_dir():
                raise ChainError(
                    "worktree_missing", f"브랜치의 워크트리를 찾을 수 없습니다: {branch}"
                )
            ancestor = _git(repo, "merge-base", "--is-ancestor", branch, args.base)
            if ancestor.returncode == 0:
                entry = {
                    "branch": branch,
                    "step": "merge",
                    "reason": "already_merged",
                    "detail": "",
                }
                skipped.append(entry)
                steps.append(
                    {
                        "branch": branch,
                        "step": "merge",
                        "status": "skipped",
                        "detail": "already_merged",
                    }
                )
                continue
            explicit_message = batch_messages.get(branch) or args.message
            message = derive_merge_message(repo, branch, explicit_message, base=args.base)
            validate_merge_message(repo, message)
            capsule = resolve_capsule(worktree, batch_capsules.get(branch) or args.capsule)
            tests = derive_tests(repo, args.base, branch, extra_tests, capsule=capsule)
            branch_verify = derive_verify_commands(repo, args.base, branch, capsule, tests, verify)
            level1_reuse: dict[str, Any] = {"reused": False}
            level1_summary, level1_elapsed = _timed_step(
                state,
                "level1_gate",
                run_level1_gate,
                repo,
                worktree,
                args.base,
                branch,
                capsule,
                tests,
                branch_verify,
                allow_rework_round_exceed=bool(getattr(args, "allow_rework_round_exceed", False)),
                reuse_info=level1_reuse,
            )
            if level1_reuse.get("reused"):
                state["reused"]["level1_gate"] = True
            steps.append(
                {
                    "branch": branch,
                    "step": "level1_gate",
                    "status": "ok",
                    "detail": level1_summary,
                    "elapsed_seconds": level1_elapsed,
                    "reused": bool(level1_reuse.get("reused")),
                }
            )
            skip_entry = _head_binding_skip(
                repo, branch, expected_heads.get(branch), step="level1_gate"
            )
            if skip_entry:
                skipped.append(skip_entry)
                steps.append(
                    {
                        "branch": branch,
                        "step": "level1_gate",
                        "status": "skipped",
                        "detail": "branch_head_changed",
                    }
                )
                continue
            info = {
                "branch": branch,
                "worktree": worktree,
                "capsule": capsule,
                "message": message,
            }
            active_infos.append(info)
            infos_by_branch[branch] = info
        except ChainError as exc:
            entry = {
                "branch": branch,
                "step": exc.step,
                "reason": exc.step,
                "detail": exc.detail,
            }
            skipped.append(entry)
            steps.append(
                {
                    "branch": branch,
                    "step": exc.step,
                    "status": "fail" if exc.step == "commit_message" else "skipped",
                    "detail": exc.detail,
                }
            )
            if exc.step == "commit_message":
                state["ok"] = False
                state["stopped"] = _stopped_payload(exc, branch)
                return state
    if not active_infos:
        state["ok"] = False
        state["stopped"] = {
            "branch": None,
            "step": "level1_gate",
            "detail": "Level 1 게이트를 통과한 브랜치가 없습니다.",
        }
        return state

    base_head = _git(repo, "rev-parse", args.base).stdout.strip()
    base_tree = _git(repo, "rev-parse", f"{args.base}^{{tree}}").stdout.strip()
    base_ts_proc = _git(repo, "show", "-s", "--format=%ct", base_head)
    try:
        base_ts = int(base_ts_proc.stdout.strip())
    except ValueError:
        base_ts = 1700000000
    base_ts = _batch_base_timestamp(base_ts, len(active_infos), int(time.time()))

    seen_dropped: set[str] = set()
    plan: dict[str, Any] | None = None
    failure_detail = ""
    while True:
        plan, dropped, failure_detail = _attempt_batch_plan(
            repo,
            args.base,
            base_head,
            base_tree,
            base_ts,
            infos_by_branch,
            [info["branch"] for info in active_infos],
            state,
        )
        deduped_dropped: list[dict[str, Any]] = []
        for item in dropped:
            name = item.get("branch")
            key = name if isinstance(name, str) else ""
            if key and key in seen_dropped:
                continue
            if key:
                seen_dropped.add(key)
            deduped_dropped.append(item)
        for item in deduped_dropped:
            skipped.append(item)
            steps.append(
                {
                    "branch": item.get("branch"),
                    "step": item.get("step", "full_suite"),
                    "status": "skipped",
                    "detail": item.get("detail", ""),
                }
            )
        if plan is None:
            state["ok"] = False
            state["stopped"] = {
                "branch": None,
                "step": "full_suite",
                "detail": failure_detail or "묶음 전량 시험을 통과한 조합이 없습니다.",
            }
            state.pop("_gate_results", None)
            return state
        changed: list[dict[str, Any]] = []
        for step in plan["steps"]:
            name = str(step["branch"])
            skip_entry = _head_binding_skip(repo, name, expected_heads.get(name), step="merge")
            if skip_entry:
                changed.append(skip_entry)
        if not changed:
            break
        for entry in changed:
            name = str(entry["branch"])
            skipped.append(entry)
            steps.append(
                {
                    "branch": name,
                    "step": "merge",
                    "status": "skipped",
                    "detail": "branch_head_changed",
                }
            )
            infos_by_branch.pop(name, None)
        active_infos = [
            info
            for info in active_infos
            if info["branch"] not in {str(entry["branch"]) for entry in changed}
        ]
        if not active_infos:
            state["ok"] = True
            state["stopped"] = None
            state["batch"] = None
            state.pop("_gate_results", None)
            return state

    state.pop("_gate_results", None)
    try:
        evidence_file = _publish_batch_evidence(repo, plan)
    except ChainError as exc:
        state["ok"] = False
        state["stopped"] = _stopped_payload(exc)
        steps.append({"branch": None, "step": exc.step, "status": "fail", "detail": exc.detail})
        return state

    plan_steps = plan["steps"]
    state["batch"] = {
        "branches": [step["branch"] for step in plan_steps],
        "steps": [
            {
                "branch": step["branch"],
                "merge_head": step["merge_head"],
                "tree": step["tree"],
            }
            for step in plan_steps
        ],
        "final_tree": plan["final_tree"],
        "evidence": evidence_file,
    }
    steps.append(
        {
            "branch": None,
            "step": "full_suite",
            "status": "ok",
            "detail": "batch_recorded",
            "tree": plan["final_tree"],
            "branches": [step["branch"] for step in plan_steps],
        }
    )
    state["system_checklist"], _ = _timed_step(
        state,
        "premerge",
        _batch_system_checklist_warning,
        repo,
        args.base,
        base_head,
        base_tree,
        base_ts,
        plan_steps,
    )
    check_on_base(repo, args.base)
    current_base_head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    if current_base_head != base_head:
        state["ok"] = False
        state["stopped"] = {
            "branch": None,
            "step": "merge",
            "detail": "전량 시험 중 main HEAD 가 바뀌어 병합을 중단합니다.",
        }
        steps.append(
            {
                "branch": None,
                "step": "merge",
                "status": "fail",
                "detail": "main_head_changed",
            }
        )
        return state

    expected_parent = base_head
    created_commits: list[dict[str, Any]] = []
    for step in plan_steps:
        branch = step["branch"]
        skip_entry = _head_binding_skip(repo, branch, expected_heads.get(branch), step="merge")
        if skip_entry:
            _rollback_batch_commits(
                repo,
                base_head,
                created_commits,
                state,
                {
                    "branch": branch,
                    "step": "merge",
                    "detail": skip_entry["detail"],
                },
            )
            skipped.append(skip_entry)
            steps.append(
                {
                    "branch": branch,
                    "step": "merge",
                    "status": "skipped",
                    "detail": "branch_head_changed",
                }
            )
            state["ok"] = True
            state["stopped"] = None
            return state
        head_now = _git(repo, "rev-parse", "HEAD").stdout.strip()
        if head_now != expected_parent:
            state["ok"] = False
            stop = {
                "branch": branch,
                "step": "merge",
                "detail": "main HEAD 가 기록된 병합 순서의 기준 커밋과 다릅니다.",
            }
            _rollback_batch_commits(repo, base_head, created_commits, state, stop)
            state["stopped"] = stop
            steps.append(
                {
                    "branch": branch,
                    "step": "merge",
                    "status": "fail",
                    "detail": "main_head_changed",
                }
            )
            return state
        try:
            _, merge_elapsed = _timed_step(
                state,
                "merge",
                merge_branch,
                repo,
                branch,
                step["message"],
                promotion=False,
                commit_date=step["commit_date"],
            )
        except ChainError as exc:
            state["ok"] = False
            stop = _stopped_payload(exc, branch)
            _rollback_batch_commits(repo, base_head, created_commits, state, stop)
            state["stopped"] = stop
            steps.append(
                {"branch": branch, "step": exc.step, "status": "fail", "detail": exc.detail}
            )
            return state
        actual_head = _git(repo, "rev-parse", "HEAD").stdout.strip()
        actual_tree = _git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
        step_entry = {
            "branch": branch,
            "step": "merge",
            "status": "ok",
            "detail": f"HEAD={actual_head[:8]}",
            "elapsed_seconds": merge_elapsed,
        }
        created_commits.append({"branch": branch, "head": actual_head, "step_entry": step_entry})
        if actual_tree.lower() != step["tree"].lower():
            state["ok"] = False
            stop = {
                "branch": branch,
                "step": "merge",
                "detail": (
                    f"단계 결과 트리({actual_tree[:8]})가 기록({step['tree'][:8]})과 일치하지 않습니다."
                ),
            }
            _rollback_batch_commits(repo, base_head, created_commits, state, stop)
            state["stopped"] = stop
            steps.append(
                {
                    "branch": branch,
                    "step": "merge",
                    "status": "fail",
                    "detail": "step_tree_mismatch",
                }
            )
            return state
        steps.append(step_entry)
        expected_parent = actual_head

    final_head_tree = _git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    if final_head_tree.lower() != plan["final_tree"].lower():
        state["ok"] = False
        stop = {
            "branch": None,
            "step": "push",
            "detail": "최종 HEAD 트리가 시험한 묶음 트리와 일치하지 않아 푸시하지 않습니다.",
        }
        _rollback_batch_commits(repo, base_head, created_commits, state, stop)
        state["stopped"] = stop
        steps.append(
            {"branch": None, "step": "push", "status": "fail", "detail": "final_tree_mismatch"}
        )
        return state

    try:
        rules_detail = validate_rules(repo, allow_state_refresh=False)
    except ChainError as exc:
        state["ok"] = False
        stop = _stopped_payload(exc)
        _rollback_batch_commits(repo, base_head, created_commits, state, stop)
        state["stopped"] = stop
        steps.append({"branch": None, "step": exc.step, "status": "fail", "detail": exc.detail})
        return state
    if rules_detail == "state_refresh_required":
        state["ok"] = False
        stop = {
            "branch": None,
            "step": "state_refresh_required",
            "detail": "source_commit 이 HEAD 보다 뒤처져 규칙 검증이 실패했습니다.",
        }
        _rollback_batch_commits(repo, base_head, created_commits, state, stop)
        state["stopped"] = stop
        steps.append(
            {
                "branch": None,
                "step": "rules",
                "status": "fail",
                "detail": "state_refresh_required",
            }
        )
        return state
    steps.append({"branch": None, "step": "rules", "status": "ok", "detail": rules_detail})

    try:
        bandit_targets = _changed_bandit_paths(repo, base_head, "HEAD")
        if bandit_targets:
            (bandit_ran, bandit_detail), _ = _timed_step(
                state, "bandit", run_bandit_gate, repo, base_head, "HEAD", bandit_targets
            )
        else:
            bandit_ran, bandit_detail = False, "src/ scripts/ 파이썬 변경 없음"
    except ChainError as exc:
        state["ok"] = False
        stop = _stopped_payload(exc)
        _rollback_batch_commits(repo, base_head, created_commits, state, stop)
        state["stopped"] = stop
        steps.append({"branch": None, "step": exc.step, "status": "fail", "detail": exc.detail})
        return state
    steps.append(
        {
            "branch": None,
            "step": "bandit",
            "status": "ok" if bandit_ran else "skipped",
            "detail": bandit_detail,
        }
    )

    try:
        _, push_elapsed = _timed_step(state, "push", push_base, repo, args.remote, args.base)
    except ChainError as exc:
        state["ok"] = False
        state["stopped"] = _stopped_payload(exc)
        steps.append({"branch": None, "step": exc.step, "status": "fail", "detail": exc.detail})
        return state
    steps.append(
        {
            "branch": None,
            "step": "push",
            "status": "ok",
            "detail": f"{args.remote} {args.base}",
            "elapsed_seconds": push_elapsed,
        }
    )
    state["merged"] = [step["branch"] for step in plan_steps]

    remaining_active = set(worktrees)
    for step in plan_steps:
        branch = step["branch"]
        remaining_active.discard(branch)
        if getattr(args, "keep_remote_branch", False):
            remote_entry: dict[str, Any] = {
                "branch": branch,
                "status": "skipped",
                "reason": "keep_remote_branch",
                "detail": "",
            }
        else:
            remote_entry = cleanup_remote_branch(
                repo,
                args.remote,
                args.base,
                branch,
                active_branches=set(remaining_active),
            )
        state["remote_branch_cleanup"].append(remote_entry)
        steps.append(
            {
                "branch": branch,
                "step": "remote_cleanup",
                "status": remote_entry["status"],
                "detail": remote_entry.get("reason", ""),
            }
        )
        worktree = worktrees.get(branch)
        if worktree is None:
            continue
        archive_stats: dict[str, int] = {}
        try:
            evidence_target, cleanup_elapsed = _timed_step(
                state,
                "cleanup",
                cleanup_worktree,
                repo,
                worktree,
                branch,
                base=args.base,
                archive_cache=bool(getattr(args, "archive_cache", False)),
                archive_stats=archive_stats,
            )
        except ChainError as exc:
            state["ok"] = False
            state["stopped"] = {"branch": branch, "step": exc.step, "detail": exc.detail}
            state["cleanup_pending"].append(
                {"branch": branch, "step": exc.step, "detail": exc.detail}
            )
            steps.append(
                {"branch": branch, "step": exc.step, "status": "fail", "detail": exc.detail}
            )
            return state
        cleanup_step: dict[str, Any] = {
            "branch": branch,
            "step": "cleanup",
            "status": "ok",
            "detail": evidence_target,
            "elapsed_seconds": cleanup_elapsed,
        }
        cleanup_step.update(archive_stats)
        steps.append(cleanup_step)
    return state


def _judge_guard_error(detail: str, reason: str, step: str = "merge") -> ChainError:
    exc = ChainError(step, detail)
    exc.meta["reason"] = reason
    exc.meta["judge_guard"] = True
    exc.meta["preserved_stop"] = True
    return exc


def _judge_mode_enabled(args: argparse.Namespace) -> bool:
    if bool(getattr(args, "judge", False)):
        return True
    if bool(getattr(args, "expected_remote_absent", False)):
        return True
    for name in (
        "expected_base",
        "expected_tree",
        "expected_candidate",
        "expected_remote",
        "promotion_type",
        "evidence_path",
        "expected_evidence",
        "execution_id",
    ):
        value = getattr(args, name, None)
        if value not in (None, "", []):
            return True
    return False


def _judge_option_value(raw: Any) -> str:
    if isinstance(raw, (list, tuple)):
        return str(raw[-1]).strip() if raw else ""
    return str(raw or "").strip()


def _parse_full_sha_option(
    raw: Any, label: str, reason: str, *, base_name: str | None = None
) -> str:
    value = _judge_option_value(raw)
    if "=" in value:
        key, rhs = value.split("=", 1)
        key = key.strip()
        if base_name is not None and key not in {base_name, "base", "remote"}:
            raise _judge_guard_error(f"{label} 브랜치 이름이 기준과 다릅니다: {key}", reason)
        value = rhs.strip()
    if not _is_full_sha(value):
        raise _judge_guard_error(f"{label} 는 전체 SHA 여야 합니다: {value or '없음'}", reason)
    return value.lower()


def _parse_promotion_type(raw: str) -> bool:
    text = str(raw).strip().lower()
    if text in {
        "promotion",
        "true",
        "1",
        "yes",
        "y",
        "judge-promotion",
        "judge_promotion",
        "promotion_branch",
        "승격",
    }:
        return True
    if text in {"normal", "false", "0", "no", "n", "regular", "branch", "일반"}:
        return False
    if "promotion" in text or "승격" in text:
        return True
    if "normal" in text or "일반" in text:
        return False
    raise _judge_guard_error(f"승격 유형을 해석할 수 없습니다: {raw}", "invalid_promotion_type")


def _predict_merge_tree(repo: Path, base_sha: str, candidate_sha: str, promotion: bool) -> str:
    tmp_root = _make_temp_dir("orca-judge-tree-")
    target = tmp_root / "wt"
    add = _git(repo, "worktree", "add", "--detach", str(target), base_sha)
    if add.returncode != 0:
        shutil.rmtree(tmp_root, ignore_errors=True)
        raise _judge_guard_error(
            f"검증 트리 예측 워크트리 생성 실패: {_tail(add.stderr or add.stdout)}",
            "merge_tree_prediction_failed",
        )
    try:
        merge = _git(target, "merge", "--no-ff", "--no-commit", candidate_sha)
        if merge.returncode != 0:
            _git(target, "merge", "--abort")
            raise _judge_guard_error(
                f"병합 결과 트리 예측 실패: {_tail(merge.stderr or merge.stdout)}",
                "merge_tree_prediction_failed",
            )
        if not promotion:
            head = _git(target, "rev-parse", "--short=8", "HEAD")
            if head.returncode == 0 and head.stdout.strip():
                _refresh_state_source_commit(target, head.stdout.strip())
        tree = _git(target, "write-tree")
        if tree.returncode != 0 or not _is_full_sha(tree.stdout.strip()):
            raise _judge_guard_error(
                f"병합 결과 트리를 예측할 수 없습니다: {_tail(tree.stderr or tree.stdout)}",
                "merge_tree_prediction_failed",
            )
        return tree.stdout.strip().lower()
    finally:
        _git(target, "merge", "--abort")
        _remove_temp_merge_worktree(repo, target)


def _judge_init_context(
    args: argparse.Namespace,
    repo: Path,
    branch: str,
    worktree: Path,
    expected_heads: dict[str, str],
) -> dict[str, Any]:
    if not branch_exists(repo, branch):
        raise ChainError("branch_missing", f"브랜치가 없습니다: {branch}")
    expected_candidate = expected_heads.get(branch)
    if not expected_candidate:
        raise _judge_guard_error(
            "판정 병합에는 --expected-head 의 전체 후보 SHA 가 필요합니다",
            "missing_expected_candidate",
        )
    if not _is_full_sha(expected_candidate):
        raise _judge_guard_error(
            f"판정 후보 SHA 는 전체 SHA 여야 합니다: {expected_candidate}",
            "invalid_expected_candidate",
        )
    candidate_sha = expected_candidate.lower()
    candidate_resolved = _resolve_commit_sha(repo, candidate_sha)
    if candidate_resolved != candidate_sha:
        raise _judge_guard_error(
            f"판정 후보 SHA 를 확인할 수 없습니다: {candidate_sha}", "invalid_expected_candidate"
        )
    branch_tip = _branch_tip(repo, branch)
    if branch_tip != candidate_sha:
        raise _judge_guard_error(
            f"후보 브랜치가 기대한 SHA 와 다릅니다: expected={candidate_sha} actual={branch_tip or 'missing'}",
            "candidate_changed",
        )
    local_base = _resolve_commit_sha(repo, "HEAD")
    branch_base = _branch_tip(repo, args.base)
    if branch_base != local_base:
        raise _judge_guard_error(
            f"기준 브랜치 참조가 현재 HEAD 와 다릅니다: refs/heads/{args.base}={branch_base or 'missing'} HEAD={local_base}",
            "base_changed",
        )
    raw_base = getattr(args, "expected_base", None)
    if raw_base not in (None, ""):
        expected_base = _parse_full_sha_option(
            raw_base, "기준 SHA", "invalid_expected_base", base_name=args.base
        )
        if local_base != expected_base:
            raise _judge_guard_error(
                f"기준 SHA 가 기대값과 다릅니다: expected={expected_base} actual={local_base}",
                "base_changed",
            )
    else:
        expected_base = local_base
    promotion = _is_promotion_branch(repo, expected_base, candidate_sha)
    raw_promotion = getattr(args, "promotion_type", None)
    if raw_promotion not in (None, ""):
        expected_promotion = _parse_promotion_type(str(raw_promotion))
        if expected_promotion != promotion:
            raise _judge_guard_error(
                f"승격 유형이 기대값과 다릅니다: expected={expected_promotion} actual={promotion}",
                "promotion_type_mismatch",
            )
    raw_tree = getattr(args, "expected_tree", None)
    predicted_tree = _predict_merge_tree(repo, expected_base, candidate_sha, promotion)
    if raw_tree not in (None, ""):
        expected_tree = _parse_full_sha_option(raw_tree, "검증 트리 SHA", "invalid_expected_tree")
        resolved_tree = _resolve_tree_sha(repo, expected_tree)
        if resolved_tree != expected_tree:
            raise _judge_guard_error(
                f"검증 트리 SHA 가 고정값과 다릅니다: expected={expected_tree} actual={resolved_tree}",
                "invalid_expected_tree",
            )
        if expected_tree != predicted_tree:
            raise _judge_guard_error(
                f"검증 트리가 병합 결과 트리 예상값과 다릅니다: expected={expected_tree} predicted={predicted_tree}",
                "merge_tree_mismatch",
            )
    else:
        expected_tree = predicted_tree

    remote_ok, actual_remote, remote_error = _remote_branch_sha(repo, args.remote, args.base)
    if not remote_ok:
        raise _judge_guard_error(
            f"원격 기준 브랜치를 확인할 수 없습니다: {remote_error or '출력 없음'}",
            "remote_query_failed",
        )
    raw_remote = getattr(args, "expected_remote", None)
    expect_absent = bool(getattr(args, "expected_remote_absent", False))
    expected_remote: str | None = None
    if raw_remote not in (None, ""):
        value = _judge_option_value(raw_remote)
        if "=" in value:
            key, rhs = value.split("=", 1)
            if key.strip() not in {args.base, "base", "remote"}:
                raise _judge_guard_error(
                    f"원격 기대 브랜치 이름이 기준과 다릅니다: {key.strip()}",
                    "invalid_expected_remote",
                )
            value = rhs.strip()
        lowered = value.lower()
        if lowered in {"", "absent", "none", "missing"}:
            expect_absent = True
        elif _is_full_sha(lowered):
            expected_remote = lowered
        else:
            raise _judge_guard_error(
                f"원격 기대 SHA 는 전체 SHA 여야 합니다: {value}", "invalid_expected_remote"
            )
    if expect_absent:
        if actual_remote is not None:
            raise _judge_guard_error(
                f"원격 기준 브랜치가 없어야 하는데 존재합니다: {actual_remote}",
                "remote_base_changed",
            )
        expected_remote = None
    elif expected_remote is not None:
        if actual_remote != expected_remote:
            raise _judge_guard_error(
                f"원격 기준 브랜치가 기대한 SHA 와 다릅니다: expected={expected_remote} actual={actual_remote or 'absent'}",
                "remote_base_changed",
            )
    else:
        expected_remote = actual_remote
        expect_absent = actual_remote is None

    evidence_path_raw = getattr(args, "evidence_path", None)
    evidence_path: Path | None = None
    evidence_digest: str | None = None
    raw_evidence = _judge_option_value(evidence_path_raw)
    if raw_evidence:
        candidate_path = Path(raw_evidence).expanduser()
        if not candidate_path.is_absolute():
            candidate_path = repo / candidate_path
        if not candidate_path.is_file():
            raise _judge_guard_error(
                f"사전 증거 파일이 없습니다: {candidate_path}", "evidence_missing"
            )
        evidence_path = candidate_path
        evidence_digest = _sha256_file(candidate_path)
    expected_evidence = _judge_option_value(getattr(args, "expected_evidence", None))
    if expected_evidence and evidence_digest is not None:
        lowered_evidence = expected_evidence.lower()
        if re.fullmatch(r"[0-9a-f]{64}", lowered_evidence) and lowered_evidence != evidence_digest:
            raise _judge_guard_error(
                f"사전 증거 바이트가 기대 다이제스트와 다릅니다: expected={lowered_evidence} actual={evidence_digest}",
                "evidence_mismatch",
            )

    return {
        "branch": branch,
        "worktree": worktree,
        "base_sha": expected_base,
        "candidate_sha": candidate_sha,
        "tree_sha": expected_tree,
        "promotion": promotion,
        "promotion_type": "judge_promotion" if promotion else "normal",
        "remote_sha": expected_remote,
        "remote_absent": expect_absent,
        "evidence_path": evidence_path,
        "evidence_digest": evidence_digest,
        "expected_evidence": expected_evidence or None,
        "execution_id": getattr(args, "execution_id", None),
        "repo_status": _worktree_status_snapshot(repo),
        "worktree_status": _worktree_status_snapshot(worktree),
        "merge_sha": None,
    }


def _judge_recheck_before_merge(
    args: argparse.Namespace,
    repo: Path,
    branch: str,
    worktree: Path,
    ctx: dict[str, Any],
) -> None:
    current_branch = _git(repo, "symbolic-ref", "--short", "HEAD")
    if current_branch.returncode != 0 or current_branch.stdout.strip() != args.base:
        raise _judge_guard_error(
            f"기준 브랜치에 체크아웃되어 있지 않습니다: {args.base}", "base_changed"
        )
    head = _resolve_commit_sha(repo, "HEAD")
    if head != ctx["base_sha"]:
        raise _judge_guard_error(
            f"기준 SHA 가 기대값과 다릅니다: expected={ctx['base_sha']} actual={head}",
            "base_changed",
        )
    tip = _branch_tip(repo, branch)
    if tip != ctx["candidate_sha"]:
        raise _judge_guard_error(
            f"후보 브랜치가 기대한 SHA 와 다릅니다: expected={ctx['candidate_sha']} actual={tip or 'missing'}",
            "candidate_changed",
        )
    remote_ok, actual_remote, remote_error = _remote_branch_sha(repo, args.remote, args.base)
    if not remote_ok:
        raise _judge_guard_error(
            f"원격 기준 브랜치를 확인할 수 없습니다: {remote_error or '출력 없음'}",
            "remote_query_failed",
        )
    expected_remote = None if ctx["remote_absent"] else ctx["remote_sha"]
    if actual_remote != expected_remote:
        raise _judge_guard_error(
            f"원격 기준 브랜치가 최초 확인값과 다릅니다: expected={expected_remote or 'absent'} actual={actual_remote or 'absent'}",
            "remote_base_changed",
        )
    if ctx["evidence_path"] is not None:
        path = Path(ctx["evidence_path"])
        if not path.is_file():
            raise _judge_guard_error(f"사전 증거 파일이 사라졌습니다: {path}", "evidence_changed")
        digest = _sha256_file(path)
        if digest != ctx["evidence_digest"]:
            raise _judge_guard_error(
                f"사전 증거 바이트가 바뀌었습니다: expected={ctx['evidence_digest']} actual={digest}",
                "evidence_changed",
            )
    if _worktree_status_snapshot(repo) != ctx["repo_status"]:
        raise _judge_guard_error(
            "기준 작업 트리 파일 상태가 최초 검사와 다릅니다", "worktree_changed"
        )
    if _worktree_status_snapshot(worktree) != ctx["worktree_status"]:
        raise _judge_guard_error(
            "후보 워크트리 작업 파일 상태가 최초 검사와 다릅니다", "worktree_changed"
        )


def _judge_verify_merge_result(
    repo: Path, ctx: dict[str, Any], merge_sha: str, *, step: str
) -> None:
    if not _is_full_sha(merge_sha):
        raise _judge_guard_error(
            f"병합 커밋 전체 SHA 를 확인할 수 없습니다: {merge_sha}", "merge_result_mismatch", step
        )
    parents = _commit_parents(repo, merge_sha)
    if parents != [ctx["base_sha"], ctx["candidate_sha"]]:
        raise _judge_guard_error(
            f"병합 커밋 부모가 기대와 다릅니다: expected={[ctx['base_sha'], ctx['candidate_sha']]} actual={parents}",
            "merge_parents_mismatch",
            step,
        )
    tree = _resolve_tree_sha(repo, merge_sha)
    if tree != ctx["tree_sha"]:
        raise _judge_guard_error(
            f"병합 커밋 트리가 검증 트리와 다릅니다: expected={ctx['tree_sha']} actual={tree}",
            "merge_tree_mismatch",
            step,
        )


def _judge_recheck_after_merge(
    args: argparse.Namespace,
    repo: Path,
    branch: str,
    worktree: Path,
    ctx: dict[str, Any],
    merge_sha: str,
    *,
    step: str,
    remote_target: str | None,
) -> None:
    current_branch = _git(repo, "symbolic-ref", "--short", "HEAD")
    if current_branch.returncode != 0 or current_branch.stdout.strip() != args.base:
        raise _judge_guard_error(
            f"기준 브랜치가 병합 뒤 바뀌었습니다: {args.base}", "base_changed", step
        )
    head = _resolve_commit_sha(repo, "HEAD")
    if head != merge_sha:
        raise _judge_guard_error(
            f"로컬 기준 브랜치가 병합 SHA 와 다릅니다: expected={merge_sha} actual={head}",
            "base_changed",
            step,
        )
    _judge_verify_merge_result(repo, ctx, merge_sha, step=step)
    tip = _branch_tip(repo, branch)
    if tip != ctx["candidate_sha"]:
        raise _judge_guard_error(
            f"후보 브랜치가 병합 뒤 기대한 SHA 와 다릅니다: expected={ctx['candidate_sha']} actual={tip or 'missing'}",
            "candidate_changed",
            step,
        )
    remote_ok, actual_remote, remote_error = _remote_branch_sha(repo, args.remote, args.base)
    if not remote_ok:
        raise _judge_guard_error(
            f"원격 기준 브랜치를 확인할 수 없습니다: {remote_error or '출력 없음'}",
            "remote_query_failed",
            step,
        )
    if actual_remote != remote_target:
        raise _judge_guard_error(
            f"원격 기준 브랜치가 기대와 다릅니다: expected={remote_target or 'absent'} actual={actual_remote or 'absent'}",
            "remote_base_changed",
            step,
        )
    if ctx["evidence_path"] is not None:
        path = Path(ctx["evidence_path"])
        if not path.is_file() or _sha256_file(path) != ctx["evidence_digest"]:
            raise _judge_guard_error(
                f"사전 증거 바이트가 바뀌었습니다: {path}", "evidence_changed", step
            )
    if _worktree_status_snapshot(repo) != ctx["repo_status"]:
        raise _judge_guard_error(
            "기준 작업 트리 파일 상태가 최초 검사와 다릅니다", "worktree_changed", step
        )
    if _worktree_status_snapshot(worktree) != ctx["worktree_status"]:
        raise _judge_guard_error(
            "후보 워크트리 작업 파일 상태가 최초 검사와 다릅니다", "worktree_changed", step
        )


def run_chain(args: argparse.Namespace) -> dict[str, Any]:
    if getattr(args, "batch", False):
        return run_batch_chain(args)
    return run_chain_single(args)


def run_chain_single(args: argparse.Namespace) -> dict[str, Any]:
    repo = Path(args.repo).expanduser().resolve()
    if not (repo / ".git").exists():
        raise ChainError("invalid_repo", f"Git 저장소가 아닙니다: {repo}")
    branches = parse_branches(args.branches)
    judge_mode = _judge_mode_enabled(args)
    if judge_mode and len(branches) != 1:
        raise ChainError(
            "invalid_branch",
            "판정 단일 병합 계약은 브랜치 하나만 허용합니다",
        )
    raw_expected = getattr(args, "expected_head", None) or []
    if isinstance(raw_expected, str):
        raw_expected = [raw_expected]
    expected_values = list(raw_expected)
    raw_candidate = getattr(args, "expected_candidate", None)
    if isinstance(raw_candidate, str):
        expected_values.append(raw_candidate)
    elif raw_candidate:
        expected_values.extend(raw_candidate)
    expected_heads = _expected_heads(expected_values, branches)
    check_on_base(repo, args.base)
    worktrees = map_branch_worktrees(repo)
    verify = list(args.verify or [])
    extra_tests = list(args.tests or [])

    state: dict[str, Any] = {
        "ok": True,
        "repo": str(repo),
        "base": args.base,
        "remote": args.remote,
        "merged": [],
        "local_merged": [],
        "remote_confirmed": [],
        "status": "unmerged",
        "judge": judge_mode,
        "cleanup_pending": [],
        "remote_branch_cleanup": [],
        "stopped": None,
        "steps": [],
        "skipped": [],
        "timings": {
            "level1_gate": 0.0,
            "premerge": 0.0,
            "merge": 0.0,
            "push": 0.0,
            "cleanup": 0.0,
        },
        "reused": {"level1_gate": False, "premerge": False},
    }
    steps: list[dict[str, Any]] = state["steps"]
    skipped: list[dict[str, Any]] = state["skipped"]
    for branch in branches:
        try:
            if not branch_exists(repo, branch):
                raise ChainError("branch_missing", f"브랜치가 없습니다: {branch}")
            worktree = worktrees.get(branch)
            if worktree is None or not worktree.is_dir():
                raise ChainError(
                    "worktree_missing", f"브랜치의 워크트리를 찾을 수 없습니다: {branch}"
                )
            judge_ctx: dict[str, Any] | None = None
            if judge_mode:
                judge_ctx = _judge_init_context(args, repo, branch, worktree, expected_heads)
                state["judge_contract"] = {
                    "branch": branch,
                    "base_sha": judge_ctx["base_sha"],
                    "candidate_sha": judge_ctx["candidate_sha"],
                    "tree_sha": judge_ctx["tree_sha"],
                    "remote_sha": judge_ctx["remote_sha"],
                    "remote_absent": judge_ctx["remote_absent"],
                    "promotion": judge_ctx["promotion"],
                    "promotion_type": judge_ctx["promotion_type"],
                    "evidence_digest": judge_ctx["evidence_digest"],
                    "execution_id": judge_ctx["execution_id"],
                }
            capsule = resolve_capsule(worktree, args.capsule)
            message = derive_merge_message(repo, branch, args.message, base=args.base)
            validate_merge_message(repo, message)
            tests = derive_tests(repo, args.base, branch, extra_tests, capsule=capsule)
            branch_verify = derive_verify_commands(repo, args.base, branch, capsule, tests, verify)

            level1_reuse: dict[str, Any] = {"reused": False}
            level1_summary, level1_elapsed = _timed_step(
                state,
                "level1_gate",
                run_level1_gate,
                repo,
                worktree,
                args.base,
                branch,
                capsule,
                tests,
                branch_verify,
                allow_rework_round_exceed=bool(getattr(args, "allow_rework_round_exceed", False)),
                reuse_info=level1_reuse,
            )
            if level1_reuse.get("reused"):
                state["reused"]["level1_gate"] = True
            steps.append(
                {
                    "branch": branch,
                    "step": "level1_gate",
                    "status": "ok",
                    "detail": level1_summary,
                    "elapsed_seconds": level1_elapsed,
                    "reused": bool(level1_reuse.get("reused")),
                }
            )
            if judge_mode:
                assert judge_ctx is not None
                _judge_recheck_before_merge(args, repo, branch, worktree, judge_ctx)
            else:
                skip_entry = _head_binding_skip(
                    repo, branch, expected_heads.get(branch), step="level1_gate"
                )
                if skip_entry:
                    skipped.append(skip_entry)
                    steps.append(
                        {
                            "branch": branch,
                            "step": "level1_gate",
                            "status": "skipped",
                            "detail": "branch_head_changed",
                        }
                    )
                    continue

            premerge_reuse: dict[str, Any] = {"reused": False}
            checklist_info: dict[str, Any] = {}
            full_suite_summary, premerge_elapsed = _timed_step(
                state,
                "premerge",
                run_full_suite_gate,
                repo,
                worktree,
                args.base,
                branch,
                reuse_info=premerge_reuse,
                checklist_info=checklist_info,
            )
            if checklist_info:
                previous = state.get("system_checklist")
                if previous is None:
                    state["system_checklist"] = checklist_info
                elif isinstance(previous, list):
                    previous.append(checklist_info)
                else:
                    state["system_checklist"] = [previous, checklist_info]
            if premerge_reuse.get("reused"):
                state["reused"]["premerge"] = True
            premerge_tree = premerge_reuse.get("tree")
            if premerge_tree:
                state["timings"]["premerge_tree"] = premerge_tree
                state["reused"]["premerge_tree"] = premerge_tree
            steps.append(
                {
                    "branch": branch,
                    "step": "full_suite",
                    "status": "ok",
                    "detail": full_suite_summary,
                    "elapsed_seconds": premerge_elapsed,
                    "reused": bool(premerge_reuse.get("reused")),
                    "tree": premerge_tree or "branch_tree",
                }
            )

            check_on_base(repo, args.base)
            if judge_mode:
                assert judge_ctx is not None
                _judge_recheck_before_merge(args, repo, branch, worktree, judge_ctx)
            else:
                skip_entry = _head_binding_skip(
                    repo, branch, expected_heads.get(branch), step="merge"
                )
                if skip_entry:
                    skipped.append(skip_entry)
                    steps.append(
                        {
                            "branch": branch,
                            "step": "merge",
                            "status": "skipped",
                            "detail": "branch_head_changed",
                        }
                    )
                    continue
            pre_merge_proc = _git(repo, "rev-parse", "HEAD")
            if pre_merge_proc.returncode != 0 or not pre_merge_proc.stdout.strip():
                raise ChainError(
                    "merge",
                    f"병합 전 HEAD 를 확인할 수 없습니다: {_tail(pre_merge_proc.stderr or pre_merge_proc.stdout) or '출력 없음'}",
                )
            pre_merge_head = pre_merge_proc.stdout.strip()
            promotion = (
                bool(judge_ctx["promotion"])
                if judge_mode
                else _is_promotion_branch(repo, args.base, branch)
            )
            merge_kwargs: dict[str, Any] = {"promotion": promotion}
            if judge_mode:
                assert judge_ctx is not None
                merge_kwargs.update(
                    expected_head=judge_ctx["candidate_sha"],
                    expected_base=judge_ctx["base_sha"],
                    expected_tree=judge_ctx["tree_sha"],
                    strict=True,
                )
            merge_head, merge_elapsed = _timed_step(
                state,
                "merge",
                merge_branch,
                repo,
                branch,
                message,
                **merge_kwargs,
            )
            merge_step = {
                "branch": branch,
                "step": "merge",
                "status": "ok",
                "detail": f"HEAD={merge_head}",
                "elapsed_seconds": merge_elapsed,
            }
            merge_sha_for_push: str | None = None
            if judge_mode:
                assert judge_ctx is not None
                merge_sha_for_push = _resolve_commit_sha(repo, "HEAD")
                _judge_verify_merge_result(repo, judge_ctx, merge_sha_for_push, step="merge")
                judge_ctx["merge_sha"] = merge_sha_for_push
                merge_step.update(
                    {
                        "merge_sha": merge_sha_for_push,
                        "base_sha": judge_ctx["base_sha"],
                        "candidate_sha": judge_ctx["candidate_sha"],
                        "tree_sha": judge_ctx["tree_sha"],
                    }
                )
            steps.append(merge_step)
            state["local_merged"].append(branch)
            state["status"] = "local_merge_only"

            rules_detail = validate_rules(repo, allow_state_refresh=promotion)
            if rules_detail == "state_refresh_required":
                raise ChainError(
                    "state_refresh_required",
                    f"source_commit 이 HEAD 보다 뒤처져 규칙 검증이 실패했습니다(HEAD={merge_head}). "
                    + PROMOTION_SOURCE_HINT,
                )
            steps.append(
                {"branch": branch, "step": "rules", "status": "ok", "detail": rules_detail}
            )

            try:
                bandit_targets = _changed_bandit_paths(repo, pre_merge_head, "HEAD")
                if bandit_targets:
                    (bandit_ran, bandit_detail), _ = _timed_step(
                        state,
                        "bandit",
                        run_bandit_gate,
                        repo,
                        pre_merge_head,
                        "HEAD",
                        bandit_targets,
                    )
                else:
                    bandit_ran, bandit_detail = False, "src/ scripts/ 파이썬 변경 없음"
            except ChainError as exc:
                state["ok"] = False
                stop = _stopped_payload(exc, branch)
                rollback_head = _git(repo, "rev-parse", "HEAD").stdout.strip()
                _rollback_batch_commits(
                    repo,
                    pre_merge_head,
                    [{"branch": branch, "head": rollback_head, "step_entry": merge_step}],
                    state,
                    stop,
                )
                if branch in state["local_merged"]:
                    state["local_merged"].remove(branch)
                state["status"] = "unmerged"
                state["stopped"] = stop
                steps.append(
                    {"branch": branch, "step": exc.step, "status": "fail", "detail": exc.detail}
                )
                return state
            steps.append(
                {
                    "branch": branch,
                    "step": "bandit",
                    "status": "ok" if bandit_ran else "skipped",
                    "detail": bandit_detail,
                }
            )

            if judge_mode:
                assert judge_ctx is not None
                assert merge_sha_for_push is not None
                _judge_recheck_after_merge(
                    args,
                    repo,
                    branch,
                    worktree,
                    judge_ctx,
                    merge_sha_for_push,
                    step="push",
                    remote_target=(None if judge_ctx["remote_absent"] else judge_ctx["remote_sha"]),
                )
                push_kwargs: dict[str, Any] = {
                    "expected_sha": merge_sha_for_push,
                    "expected_remote": judge_ctx["remote_sha"],
                    "expected_remote_absent": judge_ctx["remote_absent"],
                }
            else:
                push_kwargs = {}
            push_result, push_elapsed = _timed_step(
                state,
                "push",
                push_base,
                repo,
                args.remote,
                args.base,
                **push_kwargs,
            )
            push_step: dict[str, Any] = {
                "branch": branch,
                "step": "push",
                "status": "ok",
                "detail": f"{args.remote} {args.base}",
                "elapsed_seconds": push_elapsed,
            }
            if isinstance(push_result, dict):
                push_step.update(
                    {
                        "merge_sha": push_result.get("merge_sha"),
                        "remote_sha": push_result.get("remote_sha"),
                        "push_status": push_result.get("status"),
                    }
                )
            steps.append(push_step)
            state["merged"].append(branch)
            state["remote_confirmed"].append(branch)
            state["status"] = "remote_confirmed"

            if judge_mode:
                remote_entry = {
                    "branch": branch,
                    "status": "skipped",
                    "reason": "judge_cleanup_deferred",
                    "detail": "판정 경로는 배포 확정 뒤 원격 브랜치를 정리합니다",
                }
            elif getattr(args, "keep_remote_branch", False):
                remote_entry = {
                    "branch": branch,
                    "status": "skipped",
                    "reason": "keep_remote_branch",
                    "detail": "",
                }
            else:
                remote_entry = cleanup_remote_branch(
                    repo,
                    args.remote,
                    args.base,
                    branch,
                    active_branches={name for name in worktrees if name != branch},
                )
            state["remote_branch_cleanup"].append(remote_entry)
            steps.append(
                {
                    "branch": branch,
                    "step": "remote_cleanup",
                    "status": remote_entry["status"],
                    "detail": remote_entry.get("reason", ""),
                }
            )

            if judge_mode:
                assert judge_ctx is not None
                assert merge_sha_for_push is not None
                try:
                    _judge_recheck_after_merge(
                        args,
                        repo,
                        branch,
                        worktree,
                        judge_ctx,
                        merge_sha_for_push,
                        step="cleanup",
                        remote_target=merge_sha_for_push,
                    )
                except ChainError as exc:
                    state["ok"] = False
                    state["stopped"] = _stopped_payload(exc, branch)
                    state["status"] = "cleanup_pending"
                    state["cleanup_pending"].append(
                        {
                            "branch": branch,
                            "step": exc.step,
                            "detail": exc.detail,
                            "reason": exc.meta.get("reason"),
                        }
                    )
                    steps.append(
                        {
                            "branch": branch,
                            "step": exc.step,
                            "status": "fail",
                            "detail": exc.detail,
                        }
                    )
                    return state
                state["cleanup_pending"].append(
                    {
                        "branch": branch,
                        "step": "cleanup",
                        "status": "deferred",
                        "reason": "judge_cleanup_deferred",
                        "detail": "판정 경로 정리 보류: 배포 확정 뒤 워크트리와 브랜치를 보존합니다",
                        "preserved_worktree": str(worktree),
                        "preserved_branch": branch,
                        "merge_sha": merge_sha_for_push,
                    }
                )
                steps.append(
                    {
                        "branch": branch,
                        "step": "cleanup",
                        "status": "skipped",
                        "detail": "judge_cleanup_deferred",
                    }
                )
            else:
                archive_stats: dict[str, int] = {}
                try:
                    evidence_target, cleanup_elapsed = _timed_step(
                        state,
                        "cleanup",
                        cleanup_worktree,
                        repo,
                        worktree,
                        branch,
                        base=args.base,
                        archive_cache=bool(getattr(args, "archive_cache", False)),
                        archive_stats=archive_stats,
                    )
                except ChainError as exc:
                    state["ok"] = False
                    state["stopped"] = {
                        "branch": branch,
                        "step": exc.step,
                        "detail": exc.detail,
                    }
                    state["cleanup_pending"].append(
                        {"branch": branch, "step": exc.step, "detail": exc.detail}
                    )
                    steps.append(
                        {
                            "branch": branch,
                            "step": exc.step,
                            "status": "fail",
                            "detail": exc.detail,
                        }
                    )
                    return state
                cleanup_step: dict[str, Any] = {
                    "branch": branch,
                    "step": "cleanup",
                    "status": "ok",
                    "detail": evidence_target,
                    "elapsed_seconds": cleanup_elapsed,
                }
                cleanup_step.update(archive_stats)
                steps.append(cleanup_step)
        except ChainError as exc:
            state["ok"] = False
            state["stopped"] = _stopped_payload(exc, branch)
            steps.append(
                {"branch": branch, "step": exc.step, "status": "fail", "detail": exc.detail}
            )
            if judge_mode:
                if state["local_merged"]:
                    state["status"] = "local_merge_only"
                else:
                    state["status"] = "preserved_stop"
                    state["preserved_stop"] = True
            return state
        worktrees.pop(branch, None)

    return state


CONTAINER_CODE_CHECK_TIMEOUT_SECONDS = 30.0


def _load_check_container_code() -> Callable[..., dict[str, Any]]:
    try:
        from scripts.check_container_code import check_container_code
    except ImportError:
        from check_container_code import check_container_code
    return check_container_code


def run_container_code_check(
    repo: Path, timeout: float = CONTAINER_CODE_CHECK_TIMEOUT_SECONDS
) -> dict[str, Any]:
    checker = _load_check_container_code()
    result = checker(repo, timeout=timeout)
    if not isinstance(result, dict):
        raise TypeError("check_container_code 결과 형식이 dict 가 아닙니다")
    return result


def _unverifiable_container_check(summary: str, detail: str) -> dict[str, Any]:
    return {
        "status": "unverifiable",
        "exit_code": 2,
        "summary": summary,
        "differences": [],
        "imported_by_src_mismatches": [],
        "unverifiable": [detail],
        "fix_commands": [],
    }


def attach_container_code_check(repo: Path, payload: dict[str, Any]) -> None:
    """병합·푸시 뒤 컨테이너 코드를 한 번 확인하고 결과를 페이로드에 남깁니다.

    확인 실패·지연은 확인 불가 경고로만 남기고 병합 성공 여부나 종료 코드,
    자동 빌드·재시작 여부는 건드리지 않습니다.
    """
    if not payload.get("merged"):
        return
    started = time.monotonic()
    try:
        result = run_container_code_check(repo, CONTAINER_CODE_CHECK_TIMEOUT_SECONDS)
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}"
        result = _unverifiable_container_check(f"컨테이너 코드 확인 불가: {detail}", detail)
    elapsed = time.monotonic() - started
    if elapsed > CONTAINER_CODE_CHECK_TIMEOUT_SECONDS:
        detail = (
            f"확인 제한 시간 {CONTAINER_CODE_CHECK_TIMEOUT_SECONDS:g}초를 넘겼습니다"
            f"({elapsed:.1f}초)"
        )
        result = _unverifiable_container_check(f"컨테이너 코드 확인 불가: {detail}", detail)
    payload["container_code_check"] = result


def container_code_warning_lines(check: Mapping[str, Any]) -> list[str]:
    status = str(check.get("status") or "")
    if not status or status == "match":
        return []
    lines = [
        f"WARN 컨테이너 코드 확인: {check.get('summary') or status}",
    ]
    for item in list(check.get("differences") or [])[:10]:
        mark = " [심각: src 가 import]" if item.get("severity") == "imported_by_src" else ""
        lines.append(
            f"WARN 차이 {item.get('service')} {item.get('path')}: {item.get('reason')}{mark}"
        )
    for command in list(check.get("fix_commands") or []):
        lines.append(f"WARN 해결 명령: {command}")
    return lines


def _absorb_unknown_judge_options(args: argparse.Namespace, unknown: list[str]) -> list[str]:
    remaining: list[str] = []
    index = 0
    while index < len(unknown):
        token = unknown[index]
        if not token.startswith("--"):
            remaining.append(token)
            index += 1
            continue
        if "=" in token:
            raw_flag, value = token.split("=", 1)
            has_value = True
        else:
            raw_flag = token
            value = ""
            has_value = False
        name = raw_flag[2:].strip().lower().replace("_", "-")
        for prefix in ("judge-", "strict-", "merge-", "expected-"):
            if name.startswith(prefix):
                name = name[len(prefix) :]
        boolean_flag = name in {"judge", "judge-mode", "strict", "remote-absent"}
        if (
            not has_value
            and not boolean_flag
            and index + 1 < len(unknown)
            and not unknown[index + 1].startswith("--")
        ):
            value = unknown[index + 1]
            index += 1
            has_value = True
        recognized = True
        if "candidate" in name or name.endswith("head"):
            if has_value:
                current = getattr(args, "expected_candidate", None) or []
                if isinstance(current, str):
                    current = [current]
                args.expected_candidate = [*current, value]
        elif "remote" in name:
            if "absent" in name:
                args.expected_remote_absent = True
            elif has_value:
                args.expected_remote = value
        elif "base" in name:
            if has_value:
                args.expected_base = value
        elif "tree" in name:
            if has_value:
                args.expected_tree = value
        elif "evidence" in name:
            if has_value and ("sha" in name or "digest" in name or "expected" in name):
                args.expected_evidence = value
            elif has_value:
                args.evidence_path = value
        elif "promotion" in name:
            if has_value:
                args.promotion_type = value
        elif "execution" in name or "run-id" in name:
            if has_value:
                args.execution_id = value
        elif name in {"judge", "judge-mode", "strict"}:
            args.judge = True
        else:
            recognized = False
        if not recognized:
            remaining.append(token)
            if has_value and "=" not in token:
                remaining.append(value)
        index += 1
    return remaining


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="브랜치 목록을 Level 1 증거 -> 전량 시험 -> main 병합 -> 규칙 검증 -> 푸시 -> 정리까지 직렬 처리합니다"
    )
    parser.add_argument("branches", nargs="+", help="병합할 브랜치 목록 (쉼표 구분 가능)")
    parser.add_argument("--repo", default=".", help="주 저장소 경로 (기본: 현재 디렉터리)")
    parser.add_argument("--base", default="main", help="병합 대상 기준 브랜치 (기본: main)")
    parser.add_argument("--remote", default="origin", help="푸시 원격 (기본: origin)")
    parser.add_argument(
        "--tests",
        action="append",
        default=[],
        help="Level 1 게이트에 넘길 --tests 값 (반복 가능, 기본: 변경된 tests/*.py 자동)",
    )
    parser.add_argument(
        "--verify",
        action="append",
        default=[],
        help="Level 1 게이트에 넘길 --verify 명령 (반복 가능)",
    )
    parser.add_argument(
        "--capsule",
        default=None,
        help="워크트리 orca.capsule 설정 대신 사용할 Capsule 경로 (전체 브랜치 공통)",
    )
    parser.add_argument(
        "--message",
        default=None,
        help="병합 커밋 메시지 (기본: 브랜치 tip 제목에서 merge: 로 파생)",
    )
    parser.add_argument(
        "--archive-cache",
        action="store_true",
        help="정리 전 워크트리 .cache 를 주 저장소 .orca/evidence/wt_<이름>/.cache 로 보관합니다",
    )
    parser.add_argument(
        "--allow-rework-round-exceed",
        action="store_true",
        help="Level 1 게이트에 --allow-rework-round-exceed 를 전달해 리뷰 회차 상한을 승인합니다",
    )
    parser.add_argument(
        "--keep-remote-branch",
        action="store_true",
        help="병합 뒤 원격 작업 브랜치 삭제를 건너킵니다",
    )
    parser.add_argument(
        "--batch",
        action="store_true",
        help="여러 브랜치를 묶어 전량 시험을 한 번만 실행하고 단계별 --no-ff 병합을 수행합니다",
    )
    parser.add_argument(
        "--batch-capsule",
        action="append",
        default=[],
        help="묶음 브랜치별 Capsule 경로 (BRANCH=PATH 형식, 반복 가능)",
    )
    parser.add_argument(
        "--batch-message",
        action="append",
        default=[],
        help="묶음 브랜치별 병합 커밋 메시지 (BRANCH=MESSAGE 형식, 반복 가능)",
    )
    parser.add_argument(
        "--expected-head",
        action="append",
        default=[],
        help="후보 선택 시점의 브랜치 HEAD (BRANCH=SHA 형식, 반복 가능). 달라지면 병합을 건너뜁니다",
    )
    parser.add_argument(
        "--expected-candidate",
        "--expected-candidate-sha",
        "--candidate-sha",
        "--expected-branch-head",
        dest="expected_candidate",
        action="append",
        default=[],
        help="판정 후보 전체 SHA 별칭",
    )
    parser.add_argument(
        "--judge",
        "--judge-mode",
        "--strict-judge",
        "--judge-merge",
        dest="judge",
        action="store_true",
        help="판정용 엄격 단일 병합 계약을 적용합니다",
    )
    parser.add_argument(
        "--expected-base",
        "--expected-base-sha",
        "--expected-base-head",
        "--base-sha",
        dest="expected_base",
        default=None,
        help="판정 기준 전체 SHA",
    )
    parser.add_argument(
        "--expected-tree",
        "--verified-tree",
        "--verified-tree-sha",
        "--expected-merge-tree",
        dest="expected_tree",
        default=None,
        help="검증된 병합 결과 트리 전체 SHA",
    )
    parser.add_argument(
        "--expected-remote",
        "--expected-remote-sha",
        "--remote-sha",
        dest="expected_remote",
        default=None,
        help="원격 기준 브랜치의 기대 전체 SHA 또는 absent",
    )
    parser.add_argument(
        "--expected-remote-absent",
        dest="expected_remote_absent",
        action="store_true",
        help="원격 기준 브랜치가 처음에 없어야 함을 고정합니다",
    )
    parser.add_argument(
        "--promotion-type",
        "--expected-promotion-type",
        "--promotion-kind",
        dest="promotion_type",
        default=None,
        help="승격 유형 (promotion 또는 normal)",
    )
    parser.add_argument(
        "--evidence",
        "--evidence-file",
        "--premerge-evidence",
        dest="evidence_path",
        default=None,
        help="판정 사전 증거 파일 경로",
    )
    parser.add_argument(
        "--expected-evidence",
        "--evidence-sha256",
        "--evidence-digest",
        dest="expected_evidence",
        default=None,
        help="판정 사전 증거 바이트의 기대 SHA-256",
    )
    parser.add_argument(
        "--execution-id",
        "--run-id",
        "--expected-execution-id",
        dest="execution_id",
        default=None,
        help="판정 실행 신원",
    )
    parser.add_argument("--json", action="store_true", help="결과를 JSON 으로 출력합니다")
    args, unknown = parser.parse_known_args(argv)
    if unknown:
        unknown = _absorb_unknown_judge_options(args, unknown)
    if unknown:
        parser.error("unrecognized arguments: " + " ".join(unknown))
    return args


def exit_code_for(payload: dict[str, Any]) -> int:
    """정리만 실패해도 병합·푸시는 끝난 상태임을 종료 코드로 구분합니다."""
    if payload.get("ok"):
        return EXIT_OK
    stopped = payload.get("stopped") or {}
    if payload.get("cleanup_pending") and stopped.get("step") == "cleanup":
        return EXIT_CLEANUP_PENDING
    return EXIT_FAILURE


def main(argv: list[str] | None = None) -> int:
    args = parse_arguments(argv)
    payload: dict[str, Any]
    try:
        payload = run_chain(args)
    except ChainError as exc:
        payload = {
            "ok": False,
            "repo": str(Path(args.repo).expanduser().resolve()),
            "base": args.base,
            "remote": args.remote,
            "merged": [],
            "cleanup_pending": [],
            "remote_branch_cleanup": [],
            "system_checklist": None,
            "stopped": _stopped_payload(exc),
            "steps": [],
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(f"STOP {exc.step}: {exc.detail}", file=sys.stderr)
        return EXIT_FAILURE
    attach_container_code_check(Path(args.repo).expanduser().resolve(), payload)
    warning_lines = container_code_warning_lines(payload.get("container_code_check") or {})
    warning_lines.extend(system_checklist_warning_lines(payload.get("system_checklist")))
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
        for line in warning_lines:
            print(line, file=sys.stderr)
    else:
        for branch in payload["merged"]:
            print(f"MERGED {branch}")
        if not payload["ok"]:
            stopped = payload.get("stopped") or {}
            print(f"STOP {stopped.get('step')}: {stopped.get('detail')}", file=sys.stderr)
        for item in payload.get("cleanup_pending", []):
            print(f"CLEANUP_PENDING {item['branch']}: {item['detail']}", file=sys.stderr)
        for entry in payload.get("remote_branch_cleanup", []):
            if entry.get("status") == "failed":
                print(
                    f"REMOTE_CLEANUP_FAILED {entry.get('branch')}: {entry.get('detail')}",
                    file=sys.stderr,
                )
        for line in warning_lines:
            print(line, file=sys.stderr)
    return exit_code_for(payload)


if __name__ == "__main__":
    sys.exit(main())
