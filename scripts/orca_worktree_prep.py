#!/usr/bin/env python3
"""worker-start 전 워크트리 준비를 한 번에 수행합니다.

1. 주 저장소 `.orca/capsules` 의 Capsule 디렉터리와 `.orca/evidence` 의 증거를
   대상 워크트리로 복사합니다.
2. `git config --worktree orca.capsule` 로 Capsule 경로를 워크트리 설정에 심습니다.
3. `orca worktree create` 가 자동으로 연 빈 셸만 닫습니다. 기동 receipt 에 기록된
   핸들과 에이전트가 붙은 창은 닫지 않습니다.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess  # nosec B404 - 호출부가 고정 인자 목록으로 Orca CLI 만 실행합니다
import sys
from pathlib import Path
from typing import Any

TERMINAL_LIST_TIMEOUT_SEC = 60
TERMINAL_CLOSE_TIMEOUT_SEC = 60
RECEIPT_HANDLE_KEYS = frozenset({"handle", "terminal", "terminal_handle"})
CAPSULE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class PrepError(RuntimeError):
    """워크트리 준비 실패를 나타냅니다."""


def _run(
    argv: list[str], *, cwd: Path | None = None, timeout: int = 120
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(  # nosec B603 - shell 없이 고정 인자 목록으로 실행합니다
            argv,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise PrepError(f"명령을 찾을 수 없습니다: {argv[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise PrepError(f"명령이 제한 시간({timeout}초)을 초과했습니다: {' '.join(argv)}") from exc


def resolve_main_repo(worktree: Path, explicit: str | None) -> Path:
    if explicit:
        repo = Path(explicit).expanduser().resolve()
        if not (repo / ".git").exists():
            raise PrepError(f"주 저장소가 Git 저장소가 아닙니다: {repo}")
        return repo
    proc = _run(
        ["git", "-C", str(worktree), "rev-parse", "--path-format=absolute", "--git-common-dir"]
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise PrepError(f"Git 워크트리가 아닙니다: {worktree}\n{proc.stderr.strip()}")
    common_dir = Path(proc.stdout.strip())
    repo = common_dir.parent if common_dir.name == ".git" else common_dir
    return repo.resolve()


def normalize_capsule_name(value: str, *, prefix_task: bool) -> str:
    name = value.strip()
    if not name:
        raise PrepError("빈 Capsule 이름은 허용되지 않습니다")
    if prefix_task and not name.startswith("task_"):
        name = f"task_{name}"
    if not CAPSULE_NAME_RE.match(name) or name in {".", ".."}:
        raise PrepError(f"허용되지 않는 Capsule 이름입니다: {value}")
    return name


def collect_capsule_names(args: argparse.Namespace) -> list[str]:
    names: list[str] = []
    if args.task_id:
        names.append(normalize_capsule_name(args.task_id, prefix_task=True))
    if args.intent:
        names.append(normalize_capsule_name(args.intent, prefix_task=True))
    for raw in args.capsule_name or []:
        names.append(normalize_capsule_name(raw, prefix_task=False))
    deduped: list[str] = []
    for name in names:
        if name not in deduped:
            deduped.append(name)
    if not deduped:
        raise PrepError(
            "복사할 Capsule 을 --task-id, --intent, --capsule-name 중 하나로 지정하십시오"
        )
    return deduped


def validate_evidence_name(value: str) -> str:
    name = value.strip()
    if not name:
        raise PrepError("빈 증거 이름은 허용되지 않습니다")
    candidate = Path(name)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise PrepError(f"증거 경로는 .orca/evidence 기준 상대 경로만 허용합니다: {value}")
    return name


def validate_sources(
    repo: Path, capsule_names: list[str], evidence_names: list[str]
) -> tuple[list[Path], list[Path]]:
    capsule_sources: list[Path] = []
    for name in capsule_names:
        source = repo / ".orca" / "capsules" / name
        if not source.is_dir():
            raise PrepError(f"Capsule 디렉터리가 없습니다: {source}")
        capsule_sources.append(source)
    evidence_sources: list[Path] = []
    for name in evidence_names:
        source = repo / ".orca" / "evidence" / name
        if not source.exists():
            raise PrepError(f"증거 경로가 없습니다: {source}")
        evidence_sources.append(source)
    return capsule_sources, evidence_sources


def copy_sources(
    worktree: Path,
    capsule_sources: list[Path],
    evidence_sources: list[Path],
) -> tuple[list[str], list[str]]:
    capsules_copied: list[str] = []
    for source in capsule_sources:
        destination = worktree / ".orca" / "capsules" / source.name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, destination, dirs_exist_ok=True)
        capsules_copied.append(source.name)
    evidence_copied: list[str] = []
    for source in evidence_sources:
        destination = worktree / ".orca" / "evidence" / source.name
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, destination, dirs_exist_ok=True)
        else:
            shutil.copy2(source, destination)
        evidence_copied.append(source.name)
    return capsules_copied, evidence_copied


def set_worktree_capsule_config(worktree: Path, capsule_value: str) -> None:
    enable = _run(["git", "-C", str(worktree), "config", "extensions.worktreeConfig", "true"])
    if enable.returncode != 0:
        raise PrepError(f"extensions.worktreeConfig 설정 실패: {enable.stderr.strip()}")
    set_proc = _run(
        ["git", "-C", str(worktree), "config", "--worktree", "orca.capsule", capsule_value]
    )
    if set_proc.returncode != 0:
        raise PrepError(f"orca.capsule 설정 실패: {set_proc.stderr.strip()}")
    get_proc = _run(["git", "-C", str(worktree), "config", "--worktree", "--get", "orca.capsule"])
    if get_proc.returncode != 0 or get_proc.stdout.strip() != capsule_value:
        raise PrepError(
            f"orca.capsule 워크트리 설정 확인 실패: {get_proc.stdout.strip() or get_proc.stderr.strip()}"
        )


def _collect_handles(value: Any, tokens: set[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in RECEIPT_HANDLE_KEYS and isinstance(item, str) and item.strip():
                tokens.add(item.strip())
            elif isinstance(item, (dict, list)):
                _collect_handles(item, tokens)
    elif isinstance(value, list):
        for item in value:
            _collect_handles(item, tokens)


def load_receipt_handles(repo: Path, worktree: Path, extra_keep: list[str]) -> set[str]:
    handles: set[str] = {item.strip() for item in extra_keep if item and item.strip()}
    receipt_files: list[Path] = []
    for base in (repo, worktree):
        receipts_dir = base / ".orca" / "dispatch_receipts"
        if receipts_dir.is_dir():
            receipt_files.extend(sorted(receipts_dir.rglob("*.json")))
        capsules_dir = base / ".orca" / "capsules"
        if capsules_dir.is_dir():
            receipt_files.extend(sorted(capsules_dir.glob("*/dispatch_receipt*.json")))
    for path in receipt_files:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        _collect_handles(payload, handles)
    return handles


def parse_terminal_list(stdout: str) -> list[dict[str, Any]]:
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise PrepError(f"orca terminal list JSON 분석 실패: {exc}") from exc
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if not isinstance(data, dict):
        raise PrepError("orca terminal list 응답 형식이 예상과 다릅니다")
    if isinstance(data.get("result"), dict) and "terminals" in data["result"]:
        terminals = data["result"]["terminals"]
    elif "terminals" in data:
        terminals = data["terminals"]
    else:
        return []
    if not isinstance(terminals, list):
        raise PrepError("orca terminal list 의 terminals 가 목록이 아닙니다")
    return [item for item in terminals if isinstance(item, dict)]


SHELL_METADATA_VALUES = {"shell", "worktree-shell", "worktree_shell", "terminal-shell"}
PROTECTED_METADATA_KEYS = (
    "role",
    "owner",
    "createdBy",
    "created_by",
    "creator",
    "agent",
    "agentIdentity",
    "kind",
    "surface",
)
PROTECTED_TITLE_TOKENS = (
    "worker",
    "coordinator",
    "human",
    "reviewer",
    "agent",
    "claude",
    "codex",
    "kimi",
    "opencode",
)
ACTIVITY_MARKERS = (
    "orca orchestration",
    "worker_done",
    "pytest",
    "python3 ",
    "python scripts/",
    "uv run",
    "npm ",
)
SHELL_PROMPT_TAIL = ("$", "%", "#", ">", "\u276f", "\u279c")
ACTIVE_DISPATCH_STATES = frozenset({"running", "ready", "dispatched", "starting", "active"})
ACTIVE_TERMINAL_STATES = frozenset(
    {"active", "reclaimable", "retained", "release_pending", "release_unknown"}
)
CALLER_HANDLE_ENV_KEYS = (
    "ORCA_TERMINAL_HANDLE",
    "ORCA_WORKER_TERMINAL_HANDLE",
    "ORCA_WORKER_TERMINAL",
    "ORCA_TERMINAL",
)
WORKER_LIST_PAGE_LIMIT = 100
WORKER_LIST_MAX_PAGES = 10


def _matches_worktree(terminal: dict[str, Any], worktree: Path) -> bool:
    raw = (
        terminal.get("worktreePath")
        or terminal.get("worktree_path")
        or terminal.get("worktree")
        or terminal.get("cwd")
    )
    if not isinstance(raw, str) or not raw.strip():
        return False
    try:
        return Path(raw.strip()).resolve() == worktree.resolve()
    except OSError:
        return raw.strip() == str(worktree)


def _has_explicit_worktree_path(terminal: dict[str, Any]) -> bool:
    raw = (
        terminal.get("worktreePath")
        or terminal.get("worktree_path")
        or terminal.get("worktree")
        or terminal.get("cwd")
    )
    return isinstance(raw, str) and bool(raw.strip())


def _idle_shell_preview(terminal: dict[str, Any]) -> str | None:
    preview = terminal.get("preview") or terminal.get("tail")
    if not isinstance(preview, str):
        return "preview_missing"
    lines = [line.strip() for line in preview.splitlines() if line.strip()]
    if not lines:
        return "preview_missing"
    last = lines[-1]
    lowered = last.lower()
    if any(marker in lowered for marker in ACTIVITY_MARKERS):
        return "preview_active"
    if len(last) > 200 or not last.endswith(SHELL_PROMPT_TAIL):
        return "preview_not_shell_prompt"
    return None


def _orca_json(
    orca_bin: str, argv: list[str], timeout: int = TERMINAL_LIST_TIMEOUT_SEC
) -> dict[str, Any] | None:
    proc = _run([orca_bin, *argv], timeout=timeout)
    if proc.returncode != 0:
        return None
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict) or payload.get("ok") is False:
        return None
    return payload


def worktree_agent_sessions(orca_bin: str, worktree: Path) -> list[Any] | None:
    payload = _orca_json(
        orca_bin,
        ["agent", "list", "--worktree", f"path:{worktree}", "--json"],
    )
    if payload is None:
        return None
    result = payload.get("result")
    if not isinstance(result, dict):
        return None
    agents = result.get("agents")
    if not isinstance(agents, list):
        return None
    return agents


def active_worker_handles(orca_bin: str) -> set[str] | None:
    handles: set[str] = set()
    cursor: str | None = None
    for _ in range(WORKER_LIST_MAX_PAGES):
        argv = [
            "orchestration",
            "worker-list",
            "--json",
            "--limit",
            str(WORKER_LIST_PAGE_LIMIT),
        ]
        if cursor:
            argv.extend(["--cursor", cursor])
        payload = _orca_json(orca_bin, argv)
        if payload is None:
            return None
        result = payload.get("result")
        if not isinstance(result, dict):
            return None
        workers = result.get("workers")
        if not isinstance(workers, list):
            return None
        for worker in workers:
            if not isinstance(worker, dict):
                continue
            terminal = worker.get("terminal") or worker.get("terminalHandle")
            if not isinstance(terminal, str) or not terminal.strip():
                continue
            state = str(worker.get("state") or "").strip().lower()
            terminal_state = (
                str(worker.get("terminalState") or worker.get("terminal_state") or "")
                .strip()
                .lower()
            )
            if state in ACTIVE_DISPATCH_STATES or terminal_state in ACTIVE_TERMINAL_STATES:
                handles.add(terminal.strip())
        next_cursor = result.get("nextCursor")
        if not next_cursor:
            return handles
        cursor = str(next_cursor)
    return None


def caller_terminal_handles() -> set[str]:
    handles: set[str] = set()
    for key in CALLER_HANDLE_ENV_KEYS:
        value = os.environ.get(key)
        if isinstance(value, str) and value.strip():
            handles.add(value.strip())
    return handles


def classify_terminal(
    terminal: dict[str, Any],
    worktree: Path,
    receipt_handles: set[str],
    explicit_shell_handles: set[str],
    *,
    caller_handles: set[str] | None = None,
    worker_handles: set[str] | None = None,
    agent_sessions_present: bool = True,
    safety_ok: bool = False,
) -> tuple[str, str | None]:
    """(분류, 보존 사유) 를 돌려줍니다.

    분류는 ``close``(안전하게 닫을 빈 셸), ``receipt``(기동 receipt 로 보존),
    ``preserve``(불확실하거나 보호 대상이라 보존) 중 하나입니다. 근거가 부족한
    terminal 은 모두 ``preserve`` 로 기본 보존합니다.
    """
    handle = str(terminal.get("handle") or "").strip()
    if not handle:
        return "preserve", "handle_missing"
    if handle in (caller_handles or set()):
        return "preserve", "caller_terminal"
    if handle in receipt_handles:
        return "receipt", "receipt_handle"
    if not _has_explicit_worktree_path(terminal):
        return "preserve", "worktree_path_missing"
    if not _matches_worktree(terminal, worktree):
        return "preserve", "other_worktree"

    for key in PROTECTED_METADATA_KEYS:
        value = terminal.get(key)
        if value is None:
            continue
        if isinstance(value, str):
            cleaned = value.strip()
            if not cleaned:
                continue
            if cleaned.lower() in SHELL_METADATA_VALUES:
                continue
            if key == "agentIdentity":
                return "preserve", "agent_identity"
            return "preserve", f"protected_metadata:{key}={cleaned}"
        return "preserve", f"protected_metadata:{key}"

    title = str(terminal.get("title") or "").strip()
    lowered_title = title.lower()
    if any(token in lowered_title for token in PROTECTED_TITLE_TOKENS):
        return "preserve", "protected_title"
    if terminal.get("connected") is not True or terminal.get("writable") is not True:
        return "preserve", "not_connected_shell"
    if terminal.get("verdict") != "live":
        return "preserve", "not_live"
    if terminal.get("orphaned") is True:
        return "preserve", "orphaned"
    if handle in (worker_handles or set()):
        return "preserve", "active_dispatch_terminal"
    if not safety_ok:
        return "preserve", "safety_check_unavailable"
    if agent_sessions_present:
        return "preserve", "agent_session_present"

    if handle in explicit_shell_handles:
        return "close", None
    if title != worktree.name:
        return "preserve", "title_unverified"
    preview_reason = _idle_shell_preview(terminal)
    if preview_reason:
        return "preserve", preview_reason
    return "close", None


def find_empty_shell_handles(
    terminals: list[dict[str, Any]],
    worktree: Path,
    receipt_handles: set[str],
    explicit_shell_handles: set[str] | None = None,
    *,
    caller_handles: set[str] | None = None,
    worker_handles: set[str] | None = None,
    agent_sessions_present: bool = True,
    safety_ok: bool = False,
) -> tuple[list[str], list[str], list[str], dict[str, str]]:
    explicit = explicit_shell_handles or set()
    empty_shells: list[str] = []
    skipped_receipt: list[str] = []
    preserved: list[str] = []
    reasons: dict[str, str] = {}
    for terminal in terminals:
        handle = str(terminal.get("handle") or "").strip()
        if not handle:
            continue
        kind, reason = classify_terminal(
            terminal,
            worktree,
            receipt_handles,
            explicit,
            caller_handles=caller_handles,
            worker_handles=worker_handles,
            agent_sessions_present=agent_sessions_present,
            safety_ok=safety_ok,
        )
        if kind == "close":
            empty_shells.append(handle)
        elif kind == "receipt":
            skipped_receipt.append(handle)
            preserved.append(handle)
            reasons[handle] = reason or "receipt_handle"
        else:
            preserved.append(handle)
            reasons[handle] = reason or "unverified"
    return empty_shells, skipped_receipt, preserved, reasons


def resolve_orca_bin() -> str:
    configured = os.environ.get("ORCA_BIN") or "orca"
    if os.name != "nt":
        return configured
    return shutil.which(configured) or configured


def close_shell_handles(worktree: Path, handles: list[str]) -> list[str]:
    orca_bin = resolve_orca_bin()
    closed: list[str] = []
    failures: list[str] = []
    for handle in handles:
        proc = _run(
            [orca_bin, "terminal", "close", "--terminal", handle, "--json"],
            timeout=TERMINAL_CLOSE_TIMEOUT_SEC,
        )
        payload: Any = None
        if proc.stdout.strip():
            try:
                payload = json.loads(proc.stdout)
            except json.JSONDecodeError:
                payload = None
        ok = proc.returncode == 0 and not (isinstance(payload, dict) and payload.get("ok") is False)
        if ok:
            closed.append(handle)
        else:
            failures.append(f"{handle}: {proc.stderr.strip() or proc.stdout.strip()}")
    if failures:
        raise PrepError("빈 셸 닫기 실패: " + "; ".join(failures))
    return closed


def close_worktree_empty_shells(
    repo: Path,
    worktree: Path,
    keep_handles: list[str],
    shell_handles: list[str] | None = None,
) -> tuple[list[str], list[str], list[str], list[str], dict[str, str]]:
    orca_bin = resolve_orca_bin()
    list_proc = _run(
        [orca_bin, "terminal", "list", "--worktree", f"path:{worktree}", "--json"],
        timeout=TERMINAL_LIST_TIMEOUT_SEC,
    )
    if list_proc.returncode != 0:
        raise PrepError(
            f"orca terminal list 실패: {list_proc.stderr.strip() or list_proc.stdout.strip()}"
        )
    terminals = parse_terminal_list(list_proc.stdout)
    receipt_handles = load_receipt_handles(repo, worktree, keep_handles)
    explicit_shells = {item.strip() for item in (shell_handles or []) if item and item.strip()}
    agents = worktree_agent_sessions(orca_bin, worktree)
    workers = active_worker_handles(orca_bin)
    safety_ok = agents is not None and workers is not None
    empty_shells, skipped_receipt, preserved, reasons = find_empty_shell_handles(
        terminals,
        worktree,
        receipt_handles,
        explicit_shells,
        caller_handles=caller_terminal_handles(),
        worker_handles=workers or set(),
        agent_sessions_present=bool(agents),
        safety_ok=safety_ok,
    )
    closed = close_shell_handles(worktree, empty_shells)
    return empty_shells, closed, skipped_receipt, preserved, reasons


def prepare_worktree(args: argparse.Namespace) -> dict[str, Any]:
    worktree = Path(args.worktree).expanduser().resolve()
    if not worktree.is_dir():
        raise PrepError(f"워크트리 디렉터리가 없습니다: {worktree}")
    inside = _run(["git", "-C", str(worktree), "rev-parse", "--is-inside-work-tree"])
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        raise PrepError(f"Git 워크트리가 아닙니다: {worktree}")
    repo = resolve_main_repo(worktree, args.repo)

    capsule_names = collect_capsule_names(args)
    evidence_names = [validate_evidence_name(item) for item in (args.evidence or [])]
    capsule_sources, evidence_sources = validate_sources(repo, capsule_names, evidence_names)
    capsule_target, capsule_value = resolve_capsule_target(worktree, args, capsule_sources)

    capsules_copied, evidence_copied = copy_sources(worktree, capsule_sources, evidence_sources)
    if not capsule_target.exists():
        raise PrepError(f"Capsule 파일이 워크트리에 없습니다: {capsule_target}")
    set_worktree_capsule_config(worktree, capsule_value)

    empty_shells: list[str] = []
    closed_handles: list[str] = []
    skipped_receipt: list[str] = []
    preserved_handles: list[str] = []
    preserved_reasons: dict[str, str] = {}
    if not args.no_close_shells:
        (
            empty_shells,
            closed_handles,
            skipped_receipt,
            preserved_handles,
            preserved_reasons,
        ) = close_worktree_empty_shells(
            repo, worktree, list(args.keep_handle or []), list(args.shell_handle or [])
        )

    return {
        "ok": True,
        "worktree": str(worktree),
        "repo": str(repo),
        "capsules_copied": capsules_copied,
        "evidence_copied": evidence_copied,
        "capsule_path": str(capsule_target),
        "capsule_config_value": capsule_value,
        "capsule_config_scope": "worktree",
        "empty_shell_handles": empty_shells,
        "closed_handles": closed_handles,
        "skipped_receipt_handles": skipped_receipt,
        "preserved_handles": preserved_handles,
        "preserved_reasons": preserved_reasons,
    }


def resolve_capsule_target(
    worktree: Path, args: argparse.Namespace, capsule_sources: list[Path]
) -> tuple[Path, str]:
    """복사 전에 목표 Capsule 경로만 계산합니다(존재 검사는 복사 뒤)."""
    if args.capsule_path:
        provided = Path(args.capsule_path)
        target = (
            (worktree / provided).resolve() if not provided.is_absolute() else provided.resolve()
        )
        configured_value = str(args.capsule_path)
    else:
        if args.task_id:
            name = normalize_capsule_name(args.task_id, prefix_task=True)
        elif args.intent:
            name = normalize_capsule_name(args.intent, prefix_task=True)
        else:
            name = capsule_sources[0].name
        target = worktree / ".orca" / "capsules" / name / "capsule.yaml"
        configured_value = str(target)
    try:
        target.relative_to(worktree.resolve())
    except ValueError as exc:
        raise PrepError(f"Capsule 경로가 워크트리 밖입니다: {target}") from exc
    return target, configured_value


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="worker-start 전 Capsule·증거 복사, orca.capsule 설정, 빈 셸 닫기를 한 번에 수행합니다"
    )
    parser.add_argument("worktree", help="대상 워크트리 경로")
    parser.add_argument(
        "--repo", default=None, help="주 저장소 경로 (기본: git 공통 디렉터리에서 추론)"
    )
    parser.add_argument("--task-id", default=None, help="복사할 task_<id> Capsule 디렉터리")
    parser.add_argument("--intent", default=None, help="복사할 task_<intent> Capsule 디렉터리")
    parser.add_argument(
        "--capsule-name",
        action="append",
        default=[],
        help="추가로 복사할 .orca/capsules 아래 디렉터리 이름 (반복 가능)",
    )
    parser.add_argument(
        "--capsule-path",
        default=None,
        help="orca.capsule 로 설정할 Capsule 경로 (기본: 복사한 Capsule 의 capsule.yaml)",
    )
    parser.add_argument(
        "--evidence",
        action="append",
        default=[],
        help="복사할 .orca/evidence 아래 항목 이름 (반복 가능)",
    )
    parser.add_argument(
        "--no-close-shells",
        action="store_true",
        help="worktree create 가 만든 빈 셸 닫기를 생략합니다",
    )
    parser.add_argument(
        "--keep-handle",
        action="append",
        default=[],
        help="닫지 않을 터미널 핸들 (추가 안전 목록)",
    )
    parser.add_argument(
        "--shell-handle",
        action="append",
        default=[],
        help="worktree create 가 만든 빈 셸이라고 명시적으로 아는 핸들 (제목·프롬프트 확인 생략)",
    )
    parser.add_argument("--json", action="store_true", help="결과를 JSON 으로 출력합니다")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_arguments(argv)
    try:
        payload = prepare_worktree(args)
    except PrepError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"워크트리 준비 실패: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(
            f"워크트리 준비 완료: {payload['worktree']} "
            f"(capsule {payload['capsule_path']}, 빈 셸 닫기 {len(payload['closed_handles'])}건)"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
