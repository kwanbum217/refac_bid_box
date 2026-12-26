#!/usr/bin/env python3
"""
scripts/orca_auto_merge.py

리뷰 판정이 pass 이고 게이트 통과가 확인된 브랜치를 코디네이터 없이 병합합니다.

동작 요약:
1. Orca DB(읽기 전용)에서 이 Run 의 완료된 reviewer Task 와 리뷰 보고를 읽어
   실효 판정이 pass 인 리뷰만 고릅니다.
2. 리뷰 Capsule 의 review_target_task_id 로 빌더 Task·Capsule 을 찾고,
   재작업 계보가 있으면 최신 재작업 Task 를 사용합니다. 브랜치와 리뷰된 커밋은
   빌더의 worker_done 보고서(ORCA_WORKER_DONE_V2) branch·commit 필드만 씁니다.
3. 이미 병합된 브랜치, 없어진 브랜치, 같은 원 빌더의 더 최신 리뷰가 fail 인
   브랜치, 판정 승격 경로를 바꾸는 브랜치는 건너뜁니다.
4. 후보를 리뷰 완료 시각 순으로 하나씩 scripts/orca_merge_chain.py 로 병합합니다.
   종료 코드 0·3 은 성공으로 기록하고 다음 후보로 가며, 1 이면 그 자리에서
   멈추고 남은 후보를 처리하지 않습니다.
5. 실패한 브랜치 커밋은 상태 파일에 남겨 되풀이하지 않고, 화면 증거가 없는 화면
   변경 브랜치는 병합 체인을 부르기 전에 건너뜁니다.
   상세는 docs/ops/auto_merge_repeat_failure_20261226.md 를 봅니다.

사용 예:
    uv run python scripts/orca_auto_merge.py --run-id run_xxx --notify term_xxx --once
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import sqlite3
import subprocess  # nosec B404 - 고정 인자 목록으로 외부 명령을 실행합니다
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

try:
    from scripts.orca_contract import normalized_subprocess_env, parse_capsule_scalar
    from scripts.orca_merge_chain import derive_merge_message
    from scripts.premerge_frontend_verify_gate import resolve_evidence_path, verify_premerge_gate
    from scripts.validate_review_report import evaluate, parse_checklist
except (ModuleNotFoundError, ImportError):
    _repo_root = Path(__file__).resolve().parent.parent
    if str(_repo_root) not in sys.path:
        sys.path.insert(0, str(_repo_root))
    from scripts.orca_contract import normalized_subprocess_env, parse_capsule_scalar
    from scripts.orca_merge_chain import derive_merge_message
    from scripts.premerge_frontend_verify_gate import resolve_evidence_path, verify_premerge_gate
    from scripts.validate_review_report import evaluate, parse_checklist

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_CLEANUP_PENDING = 3
SUCCESS_EXIT_CODES = {EXIT_OK, EXIT_CLEANUP_PENDING}

DEFAULT_ORCA_DB = Path.home() / "Library" / "Application Support" / "orca" / "orchestration.db"
DEFAULT_VERIFY = "uv run mypy src"
RESULT_DIR = Path(".cache") / "orca_auto_merge"
LOCK_PATH = Path(".cache") / "orca_auto_merge.lock"
NOTIFY_STATE_FILENAME = "notify_state.json"
NOTIFY_STATE_SCHEMA = "ORCA_AUTO_MERGE_NOTIFY_STATE_V1"
# 결과 JSON(RESULT_DIR/*.json)과 섞이지 않게 하위 디렉터리에 둡니다.
FAILURE_STATE_RELATIVE = Path("state") / "failures.json"
FAILURE_STATE_SCHEMA = "ORCA_AUTO_MERGE_FAILURE_STATE_V1"
MAX_CONSECUTIVE_FAILURES = 3
TRANSIENT_RETRY_DELAY = timedelta(minutes=30)
TRANSIENT_SLOW_RETRY_DELAY = timedelta(hours=6)
FAILURE_FRONTEND_EVIDENCE = "frontend_evidence"
FAILURE_TRANSIENT = "transient"
FAILURE_DETERMINISTIC = "deterministic"
TRANSIENT_STEPS = frozenset({"push", "timeout"})
TRANSIENT_DETAIL_RE = re.compile(
    r"FullSuiteSlotTimeout|초 안에 (?:얻지|시작하지) 못했습니다|No space left on device|Errno 28"
    r"|Could not resolve host|unable to access|Connection (?:reset|timed out)"
    r"|Network is unreachable|timed out after|HEAD 가 바뀌어"
    # 저장소 상태(잠금 파일, 커밋되지 않은 변경) 때문에 난 실패입니다.
    r"|index\.lock'?: File exists|Another git process seems to be running"
    r"|would be overwritten by merge|작업 트리가 깨끗하지 않|worktree_clean 이 참이 아닙니다"
    r"|작업 트리가 dirty"
)
TEST_FAILURE_RE = re.compile(r"\b\d+ failed\b")
# 브랜치 자체의 실패가 아니라서 기억하지 않는 병합 제외 사유입니다.
UNRECORDED_SKIP_REASONS = frozenset({"branch_head_changed", "already_merged"})

PROMOTION_EVIDENCE_PREFIX = "artifacts/judge_promotion/"
JUDGE_RULE_PATHS = (
    "src/app/services/method_reclass_rules.py",
    "src/app/services/copilot/risk_scan.py",
)
JUDGE_RULE_PREFIXES = ("src/app/services/judge/",)

COMPLETED_STATUSES = {"completed", "done"}
IN_PROGRESS_STATUSES = {
    "ready",
    "pending",
    "dispatched",
    "blocked",
    "running",
    "in_progress",
    "in-progress",
    "queued",
}
CI_FAILURE_CONCLUSIONS = {"failure", "timed_out", "startup_failure"}
MERGE_CHAIN_TIMEOUT = 7200

HEAVY_OPERATION_TIMEZONE = ZoneInfo("Asia/Seoul")
HEAVY_OPERATION_LEAD_SECONDS = 15 * 60
HEAVY_OPERATION_SCHEDULES_KST: tuple[tuple[str, int | None, int, int], ...] = (
    ("core4_floor_retrain_task", None, 0, 30),
    ("development_data_refresh_task", None, 2, 0),
    ("nightly_schedule_task", None, 2, 0),
    ("weekly_retrain_task", 0, 3, 0),
    ("judge_daily_task", None, 3, 30),
    ("drift_monitor_task", None, 4, 0),
    ("ml_auto_promotion_task", None, 5, 30),
    ("core4_floor_coverage_monitor_task", None, 5, 37),
    ("judge_daily_task", None, 21, 40),
)
HEAVY_OPERATION_TASK_NAMES = frozenset(
    {
        "collect_bids_task",
        "update_kb_task",
        "manual_full_task",
        "refresh_data_task",
        "manual_retrain_task",
        "run_retrain_pipeline_task",
        "run_schedule_catchup_task",
        "run_weekly_retrain_catchup_task",
        "run_drift_monitor_catchup_task",
        "drift_retrain_task",
        "ml_auto_promotion_task",
        "core4_floor_retrain_task",
        "core4_floor_coverage_monitor_task",
        "development_data_refresh_task",
        "nightly_schedule_task",
        "weekly_retrain_task",
        "drift_monitor_task",
        "judge_daily_task",
    }
)
REDIS_IN_PROGRESS_PREFIX = "arq:in-progress:"
ARQ_JOB_PREFIX = "arq:job:"


class AutoMergeError(RuntimeError):
    """설정·저장소 접근처럼 복구할 수 없는 오류입니다."""


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _now_iso() -> str:
    return _now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")


def _git(repo: Path, *args: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(  # nosec B603 B607 - 고정 토큰 목록으로 git 을 실행합니다
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
            env=normalized_subprocess_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(["git", *args], 1, "", str(exc))


def current_branch(repo: Path) -> str:
    proc = _git(repo, "branch", "--show-current")
    if proc.returncode != 0:
        return ""
    return (proc.stdout or "").strip()


def worktree_dirty_entries(repo: Path) -> list[str]:
    proc = _git(repo, "status", "--porcelain", "--untracked-files=all")
    if proc.returncode != 0:
        return ["<git status failed>"]
    return [line.rstrip() for line in (proc.stdout or "").splitlines() if line.strip()]


def worktree_paths(repo: Path) -> list[Path]:
    """git worktree list 로 현재 저장소와 연결된 워크트리 경로를 찾습니다."""
    paths: list[Path] = [repo]
    proc = _git(repo, "worktree", "list", "--porcelain")
    if proc.returncode == 0:
        for line in (proc.stdout or "").splitlines():
            if not line.startswith("worktree "):
                continue
            raw = line[len("worktree ") :].strip()
            if not raw:
                continue
            path = Path(raw)
            if path not in paths:
                paths.append(path)
    return paths


def check_docker() -> bool:
    try:
        proc = subprocess.run(  # nosec B603 B607 - 고정 명령으로 도커 상태를 확인합니다
            ["docker", "info"],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


CONFLICTING_SCRIPTS = frozenset(
    {
        "orca_merge_chain.py",
        "orca_level1_gate.py",
        "premerge_full_suite_gate.py",
    }
)
CONFLICTING_MODULES = frozenset(
    {
        "orca_merge_chain",
        "orca_level1_gate",
        "premerge_full_suite_gate",
    }
)
SHELL_EXECUTABLES = frozenset(
    {
        "sh",
        "bash",
        "zsh",
        "dash",
        "fish",
        "ksh",
        "mksh",
        "ash",
        "csh",
        "tcsh",
        "yash",
        "nu",
        "xonsh",
        "elvish",
    }
)
PYTHON_OPTIONS_WITH_VALUE = frozenset({"-W", "-X", "-Q"})
UV_OPTIONS_WITH_VALUE = frozenset(
    {
        "--with",
        "--python",
        "--project",
        "--directory",
        "--env-file",
        "--extra",
        "--group",
        "--index",
        "--package",
        "--config-file",
        "--cache-dir",
    }
)


def _split_command(command: str) -> list[str]:
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def _command_basename(name: str) -> str:
    return name.replace("\\", "/").rsplit("/", 1)[-1].lower().lstrip("-")


def _strip_env_prefix(argv: list[str]) -> list[str]:
    index = 0
    while index < len(argv) and _command_basename(argv[index]) == "env":
        index += 1
        while index < len(argv) and (argv[index].startswith("-") or "=" in argv[index]):
            index += 1
    return argv[index:]


def _pytest_args_conflict(args: list[str]) -> bool:
    if any("::" in part for part in args):
        return False
    return not any(
        part.endswith(".py") or (part.startswith("tests/") and part != "tests/" and "/" in part[6:])
        for part in args
    )


def _python_invocation_conflicts(args: list[str]) -> bool:
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            index += 1
            if index >= len(args):
                return False
            return _command_basename(args[index]) in CONFLICTING_SCRIPTS
        if arg == "-c":
            return False
        if arg == "-m":
            module = args[index + 1] if index + 1 < len(args) else ""
            if module.rsplit(".", 1)[-1] == "pytest":
                return _pytest_args_conflict(args[index + 2 :])
            return module.rsplit(".", 1)[-1] in CONFLICTING_MODULES
        if arg in PYTHON_OPTIONS_WITH_VALUE:
            index += 2
            continue
        if arg.startswith("-") and arg != "-":
            index += 1
            continue
        return _command_basename(arg) in CONFLICTING_SCRIPTS
    return False


def _uv_invocation_conflicts(args: list[str]) -> bool:
    if "run" not in args:
        return False
    rest = args[args.index("run") + 1 :]
    index = 0
    while index < len(rest):
        arg = rest[index]
        if arg == "--":
            index += 1
            break
        if arg in UV_OPTIONS_WITH_VALUE:
            index += 2
            continue
        if arg.startswith("-"):
            index += 1
            continue
        break
    rest = rest[index:]
    if not rest:
        return False
    executable = _command_basename(rest[0])
    if executable.startswith("python"):
        return _python_invocation_conflicts(rest[1:])
    if executable == "pytest":
        return _pytest_args_conflict(rest[1:])
    return False


def _looks_like_conflicting_process(command: str) -> bool:
    argv = _strip_env_prefix(_split_command(command))
    if not argv:
        return False
    executable = _command_basename(argv[0])
    if executable in SHELL_EXECUTABLES:
        return False
    if executable.startswith("python"):
        return _python_invocation_conflicts(argv[1:])
    if executable == "uv":
        return _uv_invocation_conflicts(argv[1:])
    if executable == "pytest":
        return _pytest_args_conflict(argv[1:])
    return False


def _parse_process_rows(text: str) -> list[tuple[int, int, str]]:
    rows: list[tuple[int, int, str]] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parts = stripped.split(None, 2)
        if len(parts) < 2:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        if len(parts) == 2:
            rows.append((pid, 0, parts[1]))
            continue
        try:
            ppid = int(parts[1])
        except ValueError:
            rows.append((pid, 0, f"{parts[1]} {parts[2]}"))
            continue
        rows.append((pid, ppid, parts[2]))
    return rows


def _ancestor_pids(pid: int, parent_by_pid: dict[int, int]) -> set[int]:
    seen = {pid}
    current = pid
    while True:
        parent = parent_by_pid.get(current, 0)
        if parent <= 0 or parent in seen:
            break
        seen.add(parent)
        current = parent
    return seen


def find_busy_processes() -> list[str]:
    """다른 병합 체인·Level 1 게이트·전량 pytest 실행 중인 프로세스를 찾습니다.

    셸·편집기·grep 처럼 문자열을 인자로만 가진 프로세스와 자기 자신·조상 프로세스는
    실행 중으로 보지 않습니다.
    """
    try:
        proc = subprocess.run(  # nosec B603 B607 - 고정 명령으로 프로세스 목록을 읽습니다
            ["ps", "-Ao", "pid=,ppid=,command="],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    rows = _parse_process_rows(proc.stdout or "")
    parent_by_pid = {pid: ppid for pid, ppid, _command in rows}
    excluded = _ancestor_pids(os.getpid(), parent_by_pid)
    busy: list[str] = []
    for pid, _ppid, command in rows:
        if pid in excluded:
            continue
        if _looks_like_conflicting_process(command):
            busy.append(f"{pid}:{command}")
    return busy


def check_main_ci_failures(base: str = "main", workflow: str = "ci.yml") -> tuple[bool, str]:
    """main CI 가 최근 3회 연속 실패했는지 확인합니다. 확인 불가는 차단하지 않습니다."""
    try:
        proc = subprocess.run(  # nosec B603 B607 - 고정 인자로 gh 를 실행합니다
            [
                "gh",
                "run",
                "list",
                "--workflow",
                workflow,
                "--branch",
                base,
                "--limit",
                "3",
                "--json",
                "conclusion,createdAt",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False, "gh-unavailable"
    if proc.returncode != 0:
        return False, "gh-failed"
    try:
        rows = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        return False, "gh-parse-error"
    if not isinstance(rows, list):
        return False, "gh-unexpected"
    conclusions = [
        str(row.get("conclusion") or "").strip().lower() for row in rows if isinstance(row, dict)
    ]
    completed = [item for item in conclusions if item and item not in {"in_progress", "queued"}][:3]
    if len(completed) >= 3 and all(item in CI_FAILURE_CONCLUSIONS for item in completed):
        return True, ",".join(completed)
    return False, ""


def _as_aware_utc(moment: datetime | None) -> datetime:
    value = moment or datetime.now(UTC)
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _next_heavy_operation_start(
    current_kst: datetime, weekday: int | None, hour: int, minute: int
) -> datetime:
    candidate = current_kst.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if weekday is None:
        if candidate < current_kst:
            candidate += timedelta(days=1)
        return candidate
    candidate += timedelta(days=(weekday - current_kst.weekday()) % 7)
    if candidate < current_kst:
        candidate += timedelta(days=7)
    return candidate


def _upcoming_heavy_operation_failures(now: datetime) -> list[dict[str, str]]:
    current = now.astimezone(HEAVY_OPERATION_TIMEZONE)
    failures: list[dict[str, str]] = []
    for task_name, weekday, hour, minute in HEAVY_OPERATION_SCHEDULES_KST:
        start = _next_heavy_operation_start(current, weekday, hour, minute)
        seconds_until = (start - current).total_seconds()
        if 0 <= seconds_until <= HEAVY_OPERATION_LEAD_SECONDS:
            failures.append(
                {
                    "code": "heavy_operation_upcoming",
                    "detail": (
                        f"무거운 운영 작업 {task_name} 가 KST {start.strftime('%H:%M')} 에 "
                        f"시작합니다({int(seconds_until)}초 전)."
                    ),
                    "task": task_name,
                    "start_kst": start.isoformat(),
                    "seconds_until_start": str(int(seconds_until)),
                }
            )
    return failures


def _task_name_from_job_id(job_id: str) -> str | None:
    if job_id.startswith("cron:"):
        remainder = job_id[len("cron:") :]
        return remainder.rsplit(":", 1)[0] if ":" in remainder else remainder
    if job_id.startswith("judge_after_intraday:"):
        return "judge_daily_task"
    if job_id.startswith("drift-retrain-request:"):
        return "drift_retrain_task"
    if job_id == "schedule-catchup-startup":
        return "run_schedule_catchup_task"
    if job_id == "weekly-retrain-catchup-startup":
        return "run_weekly_retrain_catchup_task"
    if job_id == "drift-monitor-catchup-startup":
        return "run_drift_monitor_catchup_task"
    for task_name in sorted(HEAVY_OPERATION_TASK_NAMES, key=len, reverse=True):
        if task_name in job_id:
            return task_name
    return None


def _function_name_from_payload(payload: bytes) -> str | None:
    for task_name in sorted(HEAVY_OPERATION_TASK_NAMES, key=len, reverse=True):
        if task_name.encode("utf-8") in payload:
            return task_name
    return None


def _redis_client() -> Any:
    import redis

    url = os.environ.get("ORCA_AUTO_MERGE_REDIS_URL") or "redis://127.0.0.1:6379/0"
    return redis.Redis.from_url(
        url,
        socket_connect_timeout=1.0,
        socket_timeout=1.0,
        decode_responses=False,
    )


def list_running_heavy_operations() -> list[dict[str, str]]:
    client = _redis_client()
    try:
        raw_keys = client.scan_iter(match=REDIS_IN_PROGRESS_PREFIX + "*", count=100)
        job_ids = sorted(
            (key.decode("utf-8", "replace") if isinstance(key, bytes) else str(key))[
                len(REDIS_IN_PROGRESS_PREFIX) :
            ]
            for key in raw_keys
        )
        running: list[dict[str, str]] = []
        for job_id in job_ids:
            task_name = _task_name_from_job_id(job_id)
            if task_name is None:
                payload = client.get(ARQ_JOB_PREFIX + job_id)
                if not payload:
                    continue
                if isinstance(payload, str):
                    payload = payload.encode("utf-8")
                task_name = _function_name_from_payload(payload)
            if task_name in HEAVY_OPERATION_TASK_NAMES:
                running.append(
                    {
                        "task": task_name,
                        "job_id": job_id,
                        "key": REDIS_IN_PROGRESS_PREFIX + job_id,
                    }
                )
        return running
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()


def check_heavy_operation_conflicts(now: datetime | None = None) -> list[dict[str, str]]:
    moment = _as_aware_utc(now)
    failures = _upcoming_heavy_operation_failures(moment)
    try:
        running = list_running_heavy_operations()
    except Exception as exc:
        failures.append(
            {
                "code": "heavy_operation_status_unavailable",
                "detail": (
                    f"Redis 의 arq:in-progress:* 키를 확인할 수 없습니다({type(exc).__name__})."
                ),
            }
        )
        return failures
    for item in running:
        failures.append(
            {
                "code": "heavy_operation_running",
                "detail": (
                    f"무거운 운영 작업 {item['task']} 가 실행 중입니다(job_id={item['job_id']})."
                ),
                "task": item["task"],
                "job_id": item["job_id"],
            }
        )
    return failures


HEAVY_OPERATION_AVOIDANCE_CODES = frozenset({"heavy_operation_running", "heavy_operation_upcoming"})


def _heavy_operation_only_failures(failures: list[dict[str, Any]]) -> bool:
    return bool(failures) and all(
        str(item.get("code") or "") in HEAVY_OPERATION_AVOIDANCE_CODES for item in failures
    )


def gather_preconditions(repo: Path, base: str) -> dict[str, Any]:
    failures: list[dict[str, str]] = []
    branch = current_branch(repo)
    if branch != base:
        failures.append(
            {
                "code": "not_on_base",
                "detail": f"현재 브랜치가 {base} 가 아닙니다: {branch or '(detached)'}",
            }
        )
    dirty = worktree_dirty_entries(repo)
    if dirty:
        failures.append(
            {
                "code": "dirty_worktree",
                "detail": "작업 트리가 dirty 합니다: " + "; ".join(dirty[:5]),
            }
        )
    if not check_docker():
        failures.append({"code": "docker_unavailable", "detail": "Docker 가 기동되지 않았습니다."})
    busy = find_busy_processes()
    if busy:
        failures.append(
            {
                "code": "conflicting_process",
                "detail": "다른 병합 체인·게이트·전량 pytest 실행 중: " + "; ".join(busy[:3]),
            }
        )
    ci_failed, ci_detail = check_main_ci_failures(base)
    if ci_failed:
        failures.append(
            {
                "code": "main_ci_failing",
                "detail": f"main CI 최근 3회 연속 실패: {ci_detail}",
            }
        )
    failures.extend(check_heavy_operation_conflicts())
    return {"ok": not failures, "failures": failures}


def _lock_nonblocking(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise BlockingIOError(str(exc)) from exc
        return
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_UN)


def acquire_lock(repo: Path) -> Any | None:
    path = repo / LOCK_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+", encoding="utf-8")
    try:
        _lock_nonblocking(handle.fileno())
    except OSError:
        handle.close()
        return None
    info = path.with_name(path.name + ".info")
    info.write_text(f"pid={os.getpid()} started={_now_iso()}\n", encoding="utf-8")
    return handle


def release_lock(handle: Any | None) -> None:
    if handle is None:
        return
    try:
        _unlock(handle.fileno())
    finally:
        handle.close()


def _tasks(db_path: Path, run_id: str) -> list[dict[str, Any]]:
    if not db_path.exists():
        raise AutoMergeError(f"Orca DB 가 없습니다: {db_path}")
    uri = f"file:{db_path}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        raise AutoMergeError(f"Orca DB 를 읽기 전용으로 열 수 없습니다: {exc}") from exc
    try:
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute("SELECT * FROM tasks WHERE run_id = ?", (run_id,)).fetchall()
        except sqlite3.Error as exc:
            raise AutoMergeError(f"Orca tasks 조회 실패: {exc}") from exc
    finally:
        conn.close()
    return [dict(row) for row in rows]


def _completed_tasks(db_path: Path, run_id: str) -> list[dict[str, Any]]:
    tasks: list[dict[str, Any]] = []
    for task in _tasks(db_path, run_id):
        status = str(task.get("status") or "").strip().lower()
        if status not in COMPLETED_STATUSES:
            continue
        tasks.append(task)
    return tasks


def _parse_ts(raw: Any) -> float:
    text = str(raw or "").strip()
    if not text:
        return 0.0
    normalized = text.replace(" ", "T")
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return 0.0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def _task_sort_key(task: dict[str, Any]) -> tuple[float, str]:
    stamp = _parse_ts(task.get("completed_at") or task.get("created_at"))
    return (stamp, str(task.get("id") or ""))


def _capsule_dirs_from_spec(spec: str) -> list[str]:
    found: list[str] = []
    for match in re.finditer(r"(\.orca/capsules/[^\s'\"`]+/capsule\.yaml)", spec or ""):
        value = match.group(1).rstrip(".,;)")
        if value not in found:
            found.append(value)
    return found


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def find_capsule_file(
    repo: Path,
    task: dict[str, Any],
    worktrees: list[Path] | None = None,
) -> Path | None:
    task_id = str(task.get("id") or "")
    spec = str(task.get("spec") or "")
    bases = worktrees or [repo]
    candidates: list[Path] = []
    for base in bases:
        if task_id:
            candidates.append(base / ".orca" / "capsules" / task_id / "capsule.yaml")
        for rel in _capsule_dirs_from_spec(spec):
            candidates.append(base / rel)
    for candidate in candidates:
        if candidate.is_file():
            return candidate

    scan_roots: list[Path] = []
    for base in bases:
        scan_roots.extend(
            [
                base / ".orca" / "capsules",
                base / ".orca" / "evidence",
            ]
        )
    scan_roots.append(repo / ".orca" / "evidence")
    seen: set[Path] = set()
    for root in scan_roots:
        if not root.is_dir():
            continue
        patterns = (
            "*/capsule.yaml",
            "*/*/capsule.yaml",
            "wt_*/capsules/*/capsule.yaml",
            "wt_*/capsules/*.yaml",
        )
        found_files: list[Path] = []
        for pattern in patterns:
            found_files.extend(root.glob(pattern))
        for path in found_files:
            resolved = path.resolve()
            if resolved in seen or not path.is_file():
                continue
            seen.add(resolved)
            text = _read_text(path)
            capsule_task_id = (parse_capsule_scalar(text, "task_id") or "").strip()
            if task_id and capsule_task_id == task_id:
                return path
            if task_id and path.parent.name == task_id:
                return path
    return None


def find_report_file(repo: Path, report_path: str, worktrees: list[Path]) -> Path | None:
    raw = (report_path or "").strip().strip("\"'")
    if not raw:
        return None
    rel = Path(raw)
    if rel.is_absolute():
        return rel if rel.is_file() else None
    for base in worktrees:
        candidate = base / rel
        if candidate.is_file():
            return candidate
    if raw.startswith(".orca/"):
        stripped = raw[len(".orca/") :]
        for evidence in sorted((repo / ".orca" / "evidence").glob("wt_*")):
            for candidate in (evidence / stripped, evidence / raw):
                if candidate.is_file():
                    return candidate
    basename = rel.name
    if basename:
        glob_roots = [base / rel.parent for base in worktrees]
        for evidence in sorted((repo / ".orca" / "evidence").glob("wt_*")):
            glob_roots.extend(
                [evidence / rel.parent, evidence / "reports", evidence / Path(".orca") / rel.parent]
            )
        for directory in glob_roots:
            if not directory.is_dir():
                continue
            for candidate in sorted(directory.glob(basename)):
                if candidate.is_file():
                    return candidate
    return None


def evaluate_review(capsule_text: str, report: Any) -> tuple[str, list[str]]:
    if not isinstance(report, dict):
        return "unknown", ["리뷰 보고 JSON 이 없거나 객체가 아닙니다."]
    text = capsule_text or ""
    if not re.search(r"^review_checklist\s*:", text, re.MULTILINE):
        return "unverifiable", [
            "리뷰 Capsule 에 review_checklist 가 없어 실효 판정을 계산할 수 없습니다."
        ]
    try:
        checklist = parse_checklist(text)
    except Exception as exc:
        return "invalid", [f"리뷰 체크리스트 파싱 실패: {exc}"]
    if not isinstance(checklist, list) or not checklist:
        return "unverifiable", ["리뷰 체크리스트가 비어 있어 실효 판정을 계산할 수 없습니다."]
    try:
        verdict = evaluate(checklist, report, require_reviewed_ref=False)
    except Exception as exc:  # 손상된 보고는 pass 로 취급하지 않습니다.
        return "invalid", [f"리뷰 보고 판정 실패: {exc}"]
    effective = str(verdict.get("effective_verdict") or "").strip().lower()
    violations = [str(item) for item in (verdict.get("violations") or [])]
    if effective == "pass" and violations:
        return "invalid", violations
    if effective not in {"pass", "fail"}:
        return effective or "unknown", violations or ["실효 판정을 계산할 수 없습니다."]
    return effective, violations


def review_skip_reason(verdict: str, violations: list[str]) -> str:
    joined = " ".join(violations)
    if "review_checklist 가 없" in joined:
        return "review_checklist_missing"
    if "체크리스트가 비어" in joined:
        return "review_checklist_empty"
    if "체크리스트 파싱 실패" in joined:
        return "review_checklist_parse_failed"
    return f"review_verdict_{verdict or 'unknown'}"


def _task_deps(task: dict[str, Any]) -> list[str]:
    raw = task.get("deps")
    if raw is None:
        return []
    if isinstance(raw, list):
        items = raw
    else:
        text = str(raw).strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = [part for part in re.split(r"[,\s]+", text) if part]
        items = parsed if isinstance(parsed, list) else [parsed]
    deps: list[str] = []
    for item in items:
        value = str(item or "").strip()
        if value.startswith("task_") and value not in deps:
            deps.append(value)
    return deps


def _capsule_has_rejection_record(capsule_text: str) -> bool:
    return bool(re.search(r"반려|reject(?:ed|ion)", capsule_text, re.IGNORECASE))


def _resolve_parent_task(
    task: dict[str, Any],
    role: str = "",
    capsule_text: str = "",
) -> tuple[str | None, bool, set[str]]:
    task_id = str(task.get("id") or "")
    title = str(task.get("task_title") or task.get("display_name") or "")
    spec = str(task.get("spec") or "")
    explicit: set[str] = set()
    for source in (title, spec):
        for match in re.finditer(
            r"(?:재작업|rework)\s*(?::|\uff1a|=)?\s*\(?\s*(task_[A-Za-z0-9]+)",
            source,
            re.IGNORECASE,
        ):
            explicit.add(match.group(1))
    for rel in _capsule_dirs_from_spec(spec):
        match = re.search(r"/capsules/(task_[A-Za-z0-9]+)_rework/capsule\.yaml$", rel)
        if match:
            explicit.add(match.group(1))
    if capsule_text and _capsule_has_rejection_record(capsule_text):
        for match in re.finditer(
            r"이전\s*시도\s*\(\s*(?:task_id\s*:\s*)?(task_[A-Za-z0-9]+)\s*\)",
            capsule_text,
        ):
            explicit.add(match.group(1))
    explicit.discard(task_id)
    deps = [dep for dep in _task_deps(task) if dep != task_id]
    if role == "reviewer":
        return None, False, set()
    if explicit:
        if len(explicit) != 1:
            return None, True, explicit | set(deps)
        parent = next(iter(explicit))
        if deps and set(deps) != {parent}:
            return None, True, explicit | set(deps)
        return parent, False, set()
    return None, False, set()


def parent_task_id(task: dict[str, Any]) -> str | None:
    parent, _, _ = _resolve_parent_task(task)
    return parent


def _task_meta(
    repo: Path,
    tasks: list[dict[str, Any]],
    worktrees: list[Path],
) -> dict[str, dict[str, Any]]:
    meta: dict[str, dict[str, Any]] = {}
    for task in tasks:
        task_id = str(task.get("id") or "")
        if not task_id:
            continue
        capsule_file = find_capsule_file(repo, task, worktrees)
        capsule_text = _read_text(capsule_file) if capsule_file else ""
        role = (parse_capsule_scalar(capsule_text, "role") or "").strip().lower()
        target = (parse_capsule_scalar(capsule_text, "review_target_task_id") or "").strip()
        if not role and target:
            role = "reviewer"
        meta[task_id] = {
            "role": role,
            "review_target_task_id": target or None,
            "capsule_file": capsule_file,
            "capsule_text": capsule_text,
        }
    return meta


def _lineage_maps(
    tasks_by_id: dict[str, dict[str, Any]],
    meta: dict[str, dict[str, Any]],
    branch_lookup: Any | None = None,
    warnings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    parents: dict[str, str | None] = {}
    ambiguous: dict[str, set[str]] = {}
    unresolved: set[str] = set()
    for task_id, task in tasks_by_id.items():
        info = meta.get(task_id) or {}
        role = str(info.get("role") or "")
        parent, is_ambiguous, candidates = _resolve_parent_task(
            task,
            role,
            str(info.get("capsule_text") or ""),
        )
        if is_ambiguous:
            ambiguous[task_id] = set(candidates)
            parents[task_id] = None
            unresolved.add(task_id)
            continue
        if parent and parent not in tasks_by_id:
            ambiguous[task_id] = {parent}
            parents[task_id] = None
            unresolved.add(task_id)
            continue
        if parent is not None or role == "reviewer":
            parents[task_id] = parent
            continue
        deps = [
            dep
            for dep in _task_deps(task)
            if dep != task_id
            and dep in tasks_by_id
            and str((meta.get(dep) or {}).get("role") or "") != "reviewer"
        ]
        if not deps:
            parents[task_id] = None
            continue
        self_branch = branch_lookup(task_id) if branch_lookup is not None else None
        same_branch_deps: list[str] = []
        for dep in deps:
            dep_branch = branch_lookup(dep) if branch_lookup is not None else None
            if self_branch and dep_branch:
                if self_branch == dep_branch:
                    same_branch_deps.append(dep)
                continue
            if warnings is not None:
                warnings.append(
                    {
                        "reason": "lineage_branch_unknown",
                        "task_id": task_id,
                        "dep_task_id": dep,
                        "detail": (
                            f"{task_id} 와 의존성 {dep} 의 브랜치를 확인할 수 없어 "
                            "별개 과업으로 간주했습니다."
                        ),
                    }
                )
        if len(same_branch_deps) > 1:
            ambiguous[task_id] = set(same_branch_deps)
            parents[task_id] = None
            unresolved.add(task_id)
            continue
        parents[task_id] = same_branch_deps[0] if same_branch_deps else None
    roots: dict[str, str] = {}
    for task_id in tasks_by_id:
        current: str | None = task_id
        seen: set[str] = set()
        root: str | None = None
        bad = False
        while current:
            if current in seen or current in ambiguous:
                bad = True
                break
            seen.add(current)
            parent = parents.get(current)
            if not parent:
                root = current
                break
            if parent not in tasks_by_id:
                bad = True
                break
            current = parent
        if bad or root is None:
            unresolved.add(task_id)
        else:
            roots[task_id] = root
    return {
        "parents": parents,
        "ambiguous": ambiguous,
        "roots": roots,
        "unresolved": unresolved,
    }


def _is_in_progress(task: dict[str, Any]) -> bool:
    status = str(task.get("status") or "").strip().lower()
    return status in IN_PROGRESS_STATUSES


def _lineage_review_status(
    task_id: str,
    tasks_by_id: dict[str, dict[str, Any]],
    meta: dict[str, dict[str, Any]],
    maps: dict[str, Any],
) -> dict[str, Any]:
    roots = maps["roots"]
    unresolved = maps["unresolved"]
    ambiguous = maps["ambiguous"]
    root_id = roots.get(task_id)
    if not root_id or task_id in unresolved:
        return {"reason": "lineage_unresolved", "root_id": None, "lineage_ids": set()}
    lineage_ids = {tid for tid, root in roots.items() if root == root_id}
    if any(tid in unresolved for tid in lineage_ids):
        return {"reason": "lineage_unresolved", "root_id": root_id, "lineage_ids": lineage_ids}
    for candidates in ambiguous.values():
        if candidates & lineage_ids:
            return {"reason": "lineage_unresolved", "root_id": root_id, "lineage_ids": lineage_ids}
    if any(_is_in_progress(tasks_by_id[tid]) for tid in lineage_ids):
        return {"reason": "rework_in_progress", "root_id": root_id, "lineage_ids": lineage_ids}
    completed = [
        tasks_by_id[tid]
        for tid in lineage_ids
        if str(tasks_by_id[tid].get("status") or "").strip().lower() in COMPLETED_STATUSES
    ]
    if not completed:
        return {"reason": "builder_task_missing", "root_id": root_id, "lineage_ids": lineage_ids}
    latest = max(completed, key=_task_sort_key)
    latest_id = str(latest.get("id") or "")
    if latest_id != task_id:
        return {
            "reason": "rework_unreviewed",
            "root_id": root_id,
            "lineage_ids": lineage_ids,
            "latest_builder_id": latest_id,
        }
    for other_id, other in tasks_by_id.items():
        if not _is_in_progress(other):
            continue
        info = meta.get(other_id) or {}
        role = str(info.get("role") or "")
        target = str(info.get("review_target_task_id") or "")
        if role != "reviewer" and not target:
            continue
        if target and (target in lineage_ids or roots.get(target) == root_id):
            return {"reason": "review_in_progress", "root_id": root_id, "lineage_ids": lineage_ids}
        if not target:
            deps = set(_task_deps(other))
            if deps & lineage_ids:
                return {
                    "reason": "review_in_progress",
                    "root_id": root_id,
                    "lineage_ids": lineage_ids,
                }
    return {
        "reason": None,
        "root_id": root_id,
        "lineage_ids": lineage_ids,
        "latest_builder_id": latest_id,
    }


def root_builder_id(tasks_by_id: dict[str, dict[str, Any]], task_id: str) -> str:
    current = task_id
    seen: set[str] = set()
    while current and current not in seen:
        seen.add(current)
        task = tasks_by_id.get(current)
        if task is None:
            break
        parent = parent_task_id(task)
        if not parent or parent not in tasks_by_id:
            break
        current = parent
    return current or task_id


def latest_lineage_task(tasks_by_id: dict[str, dict[str, Any]], start_id: str) -> str:
    current = start_id
    seen: set[str] = set()
    while current and current not in seen:
        seen.add(current)
        children = [
            task
            for task in tasks_by_id.values()
            if str(task.get("id") or "") != current and parent_task_id(task) == current
        ]
        if not children:
            break
        current = str(max(children, key=_task_sort_key).get("id") or current)
    return current


BRANCH_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{7,64}$")
FULL_COMMIT_SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


def _builder_report(
    repo: Path,
    builder_task: dict[str, Any],
    worktrees: list[Path],
) -> tuple[dict[str, Any] | None, Path | None, str | None]:
    capsule_file = find_capsule_file(repo, builder_task, worktrees)
    if capsule_file is None:
        return None, None, "builder_capsule_missing"
    capsule_text = _read_text(capsule_file)
    report_path = (parse_capsule_scalar(capsule_text, "report_path") or "").strip()
    if not report_path:
        return None, capsule_file, "branch_unresolved"
    report_file = find_report_file(repo, report_path, worktrees)
    if report_file is None:
        return None, capsule_file, "branch_unresolved"
    try:
        report = json.loads(report_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, capsule_file, "branch_unresolved"
    if not isinstance(report, dict):
        return None, capsule_file, "branch_unresolved"
    return report, capsule_file, None


def _valid_branch_name(raw: Any, base: str) -> str | None:
    if not isinstance(raw, str):
        return None
    branch = raw.strip()
    if not branch or branch == base:
        return None
    if not BRANCH_NAME_RE.fullmatch(branch):
        return None
    if branch.startswith("-") or branch.endswith("/") or ".." in branch:
        return None
    return branch


def _report_branch(report: dict[str, Any], base: str) -> str | None:
    return _valid_branch_name(report.get("branch"), base)


def _reviewed_branch(report: Any, base: str) -> str | None:
    if not isinstance(report, dict):
        return None
    raw = report.get("reviewed_branch")
    if not isinstance(raw, str) or raw != raw.strip():
        return None
    return _valid_branch_name(raw, base)


def _full_reviewed_commit(report: Any) -> str | None:
    if not isinstance(report, dict):
        return None
    value = report.get("reviewed_commit")
    if not isinstance(value, str) or not FULL_COMMIT_SHA_RE.fullmatch(value):
        return None
    return value


def _worktree_branch_map(repo: Path) -> dict[str, str]:
    proc = _git(repo, "worktree", "list", "--porcelain")
    mapping: dict[str, str] = {}
    if proc.returncode != 0:
        return mapping
    current = ""
    for line in (proc.stdout or "").splitlines():
        if line.startswith("worktree "):
            current = line[len("worktree ") :].strip()
            mapping.setdefault(current, "")
        elif line.startswith("branch ") and current:
            ref = line[len("branch ") :].strip()
            if ref.startswith("refs/heads/"):
                mapping[current] = ref[len("refs/heads/") :]
    return mapping


def _branch_for_worktree_path(path: str, worktree_branches: dict[str, str]) -> str | None:
    if worktree_branches.get(path):
        return worktree_branches[path]
    candidate = Path(path)
    if not candidate.is_dir():
        return None
    proc = _git(candidate, "branch", "--show-current")
    if proc.returncode != 0:
        return None
    return (proc.stdout or "").strip() or None


def _dispatch_worktree_paths(db_path: Path, task_ids: set[str]) -> dict[str, list[str]]:
    if not db_path.exists() or not task_ids:
        return {}
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except sqlite3.Error:
        return {}

    def _extract(raw: str) -> str:
        value = raw.strip()
        if "::" in value:
            value = value.split("::", 1)[1]
        if value.startswith("path:"):
            value = value[len("path:") :]
        return value

    paths: dict[str, set[str]] = {}
    try:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT dc.task_id AS task_id, wd.worktree_id AS worktree_id, "
            "wd.start_options AS start_options "
            "FROM dispatch_contexts dc JOIN worker_dispatches wd ON wd.dispatch_id = dc.id"
        ).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        conn.close()
    for row in rows:
        task_id = str(row["task_id"] or "")
        if task_id not in task_ids:
            continue
        candidates: list[str] = [str(row["worktree_id"] or "")]
        options_text = row["start_options"]
        if options_text:
            try:
                options = json.loads(str(options_text))
            except json.JSONDecodeError:
                options = {}
            if isinstance(options, dict):
                for key in ("worktree", "resolvedWorktreeId"):
                    value = options.get(key)
                    if isinstance(value, str) and value:
                        candidates.append(value)
                        break
        for raw in candidates:
            value = _extract(raw)
            if value:
                paths.setdefault(task_id, set()).add(value)
    return {task_id: sorted(values) for task_id, values in paths.items()}


def _task_branch_resolver(
    repo: Path,
    db_path: Path,
    worktrees: list[Path],
    tasks_by_id: dict[str, dict[str, Any]],
    base: str,
) -> Any:
    worktree_branches = _worktree_branch_map(repo)
    dispatch_paths = _dispatch_worktree_paths(db_path, set(tasks_by_id))
    cache: dict[str, str | None] = {}

    def resolve(task_id: str) -> str | None:
        if task_id in cache:
            return cache[task_id]
        task = tasks_by_id.get(task_id)
        if task is None:
            cache[task_id] = None
            return None
        branches: set[str] = set()
        report, _, _ = _builder_report(repo, task, worktrees)
        if report is not None:
            report_branch = _report_branch(report, base)
            if report_branch:
                branches.add(report_branch)
        for raw_path in dispatch_paths.get(task_id, []):
            branch = _valid_branch_name(
                _branch_for_worktree_path(raw_path, worktree_branches), base
            )
            if branch:
                branches.add(branch)
        result = next(iter(branches)) if len(branches) == 1 else None
        cache[task_id] = result
        return result

    return resolve


def _reviewed_commit(report: dict[str, Any]) -> str:
    raw = report.get("commit")
    if not isinstance(raw, str):
        return ""
    commit = raw.strip().lower()
    if not COMMIT_SHA_RE.fullmatch(commit):
        return ""
    return commit


def _branch_head_commit(repo: Path, branch: str) -> str:
    proc = _git(repo, "rev-parse", "--verify", f"refs/heads/{branch}")
    if proc.returncode != 0:
        return ""
    return (proc.stdout or "").strip().lower()


def _commit_matches_review(head: str, reviewed: str) -> bool:
    if not head or not reviewed:
        return False
    if head == reviewed:
        return True
    return head.startswith(reviewed)


def branch_exists(repo: Path, branch: str) -> bool:
    proc = _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
    return proc.returncode == 0


def branch_merged(repo: Path, base: str, branch: str) -> bool:
    proc = _git(repo, "merge-base", "--is-ancestor", branch, base)
    return proc.returncode == 0


def changed_paths(repo: Path, base: str, branch: str) -> list[str] | None:
    proc = _git(repo, "diff", "--name-only", f"{base}...{branch}")
    if proc.returncode != 0:
        return None
    return [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]


def is_promotion_path(path: str) -> bool:
    if path.startswith(PROMOTION_EVIDENCE_PREFIX):
        return True
    if path in JUDGE_RULE_PATHS:
        return True
    return any(path.startswith(prefix) for prefix in JUDGE_RULE_PREFIXES)


def _run_batch_merge_chain_step(
    repo: Path,
    branch: str,
    batch_plan: dict[str, Any],
    *,
    base: str = "main",
    remote: str = "origin",
    verify_commands: tuple[str, ...] = (DEFAULT_VERIFY,),
    archive_cache: bool = True,
    expected_head: str | None = None,
) -> subprocess.CompletedProcess[str]:
    if not batch_plan.get("executed"):
        candidates = batch_plan.get("candidates") or []
        branches = [str(item["branch"]) for item in candidates]
        script = repo / "scripts" / "orca_merge_chain.py"
        argv = [
            sys.executable,
            str(script),
            "--batch",
            *branches,
            "--repo",
            str(repo),
            "--base",
            base,
            "--remote",
            remote,
            "--json",
        ]
        for item in candidates:
            capsule = item.get("capsule")
            if capsule:
                argv.extend(["--batch-capsule", f"{item['branch']}={capsule}"])
            expected_head = item.get("expected_head")
            if expected_head:
                argv.extend(["--expected-head", f"{item['branch']}={expected_head}"])
            message = item.get("message")
            if message:
                argv.extend(["--batch-message", f"{item['branch']}={message}"])
        for command in verify_commands:
            argv.extend(["--verify", command])
        if archive_cache:
            argv.append("--archive-cache")
        try:
            proc = subprocess.run(  # nosec B603 - 고정 토큰 목록으로 묶음 병합 체인을 실행합니다
                argv,
                cwd=str(repo),
                capture_output=True,
                text=True,
                check=False,
                timeout=MERGE_CHAIN_TIMEOUT,
                env=normalized_subprocess_env(),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            proc = subprocess.CompletedProcess(argv, EXIT_FAILURE, "", str(exc))
        batch_plan["executed"] = True
        batch_plan["argv"] = argv
        batch_plan["returncode"] = int(proc.returncode)
        payload: dict[str, Any] = {}
        try:
            parsed = json.loads(proc.stdout or "{}")
            if isinstance(parsed, dict):
                payload = parsed
        except json.JSONDecodeError:
            payload = {}
        batch_plan["payload"] = payload
        branch_results: dict[str, dict[str, Any]] = {}
        for item in candidates:
            branch_results[str(item["branch"])] = {
                "exit_code": 1,
                "detail": (proc.stderr or proc.stdout or "").strip()[-800:],
            }
        merged = payload.get("merged") if isinstance(payload, dict) else None
        cleanup_pending = payload.get("cleanup_pending") if isinstance(payload, dict) else None
        pending_branches = {
            str(entry.get("branch")) for entry in cleanup_pending or [] if isinstance(entry, dict)
        }
        if isinstance(merged, list):
            for name in merged:
                branch_results[str(name)] = {
                    "exit_code": 3 if str(name) in pending_branches else 0,
                    "detail": "",
                }
        stopped = payload.get("stopped") if isinstance(payload, dict) else None
        for skipped in (payload.get("skipped") if isinstance(payload, dict) else None) or []:
            if not isinstance(skipped, dict):
                continue
            name = str(skipped.get("branch") or "")
            if not name or name not in branch_results:
                continue
            if branch_results[name]["exit_code"] in SUCCESS_EXIT_CODES:
                continue
            detail = str(skipped.get("detail") or skipped.get("reason") or "")
            reason = str(skipped.get("reason") or "")
            branch_results[name] = {
                "exit_code": 1,
                "detail": detail or "묶음 병합 제외",
                "skipped_reason": reason or None,
            }
        if isinstance(stopped, dict):
            name = str(stopped.get("branch") or "")
            detail = str(stopped.get("detail") or "")
            if name and name in branch_results:
                if branch_results[name]["exit_code"] not in SUCCESS_EXIT_CODES:
                    branch_results[name] = {"exit_code": 1, "detail": detail or "묶음 병합 실패"}
            elif not merged and proc.returncode != 0:
                for key in branch_results:
                    if not detail:
                        continue
                    branch_results[key] = {"exit_code": 1, "detail": detail}
        batch_plan["branch_results"] = branch_results
    argv = batch_plan.get("argv") or ["orca_merge_chain.py", "--batch"]
    results = batch_plan.get("branch_results") or {}
    result = results.get(branch) or {
        "exit_code": int(batch_plan.get("returncode", 1)),
        "detail": "",
    }
    code = int(result.get("exit_code", 1))
    detail = str(result.get("detail", ""))
    proc = subprocess.CompletedProcess(
        argv, code, detail if code not in SUCCESS_EXIT_CODES else "", detail
    )
    batch_payload = batch_plan.get("payload")
    if isinstance(batch_payload, dict) and "container_code_check" in batch_payload:
        proc.container_code_check = batch_payload.get("container_code_check")
    skipped_reason = result.get("skipped_reason")
    if skipped_reason:
        proc.merge_skipped_reason = str(skipped_reason)
        proc.merge_skipped_detail = detail
    return proc


def container_code_warning_line(proc: subprocess.CompletedProcess[str]) -> str | None:
    """merge_chain 결과의 컨테이너 코드 확인 경고를 완료 알림 한 줄로 만듭니다."""
    check = getattr(proc, "container_code_check", None)
    if check is None:
        try:
            parsed = json.loads(proc.stdout or "{}")
        except (json.JSONDecodeError, TypeError):
            parsed = {}
        if isinstance(parsed, dict):
            check = parsed.get("container_code_check")
    if not isinstance(check, dict):
        return None
    status = str(check.get("status") or "")
    if not status or status == "match":
        return None
    summary = " ".join(str(check.get("summary") or "").split())
    if not summary:
        summary = f"컨테이너 코드 확인 상태: {status}"
    return f"컨테이너 코드 확인 경고: {summary}"


def merge_completion_body(
    branch: str, review_id: Any, proc: subprocess.CompletedProcess[str]
) -> str:
    """병합 완료 알림 본문을 만듭니다. 컨테이너 코드 확인 경고는 한 줄 덧붙입니다."""
    body = f"브랜치 {branch} 병합 완료 (review {review_id}, exit {proc.returncode})"
    warning = container_code_warning_line(proc)
    if warning:
        body = f"{body}\n{warning}"
    return body


def run_merge_chain(
    repo: Path,
    branch: str,
    *,
    base: str = "main",
    remote: str = "origin",
    message: str | None = None,
    verify_commands: tuple[str, ...] = (DEFAULT_VERIFY,),
    archive_cache: bool = True,
    capsule: str | None = None,
    batch_plan: dict[str, Any] | None = None,
    expected_head: str | None = None,
) -> subprocess.CompletedProcess[str]:
    if batch_plan is not None:
        return _run_batch_merge_chain_step(
            repo,
            branch,
            batch_plan,
            base=base,
            remote=remote,
            verify_commands=verify_commands,
            archive_cache=archive_cache,
            expected_head=expected_head,
        )
    script = repo / "scripts" / "orca_merge_chain.py"
    argv = [
        sys.executable,
        str(script),
        branch,
        "--repo",
        str(repo),
        "--base",
        base,
        "--remote",
        remote,
        "--json",
    ]
    if capsule:
        argv.extend(["--capsule", str(capsule)])
    for command in verify_commands:
        argv.extend(["--verify", command])
    if archive_cache:
        argv.append("--archive-cache")
    if message:
        argv.extend(["--message", message])
    if expected_head:
        argv.extend(["--expected-head", f"{branch}={expected_head}"])
    try:
        proc = subprocess.run(  # nosec B603 - 고정 토큰 목록으로 병합 체인을 실행합니다
            argv,
            cwd=str(repo),
            capture_output=True,
            text=True,
            check=False,
            timeout=MERGE_CHAIN_TIMEOUT,
            env=normalized_subprocess_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(argv, EXIT_FAILURE, "", str(exc))
    if proc.returncode in SUCCESS_EXIT_CODES:
        try:
            parsed = json.loads(proc.stdout or "{}")
        except json.JSONDecodeError:
            parsed = {}
        if isinstance(parsed, dict):
            if "container_code_check" in parsed:
                proc.container_code_check = parsed.get("container_code_check")
            for entry in parsed.get("skipped") or []:
                if not isinstance(entry, dict) or entry.get("branch") != branch:
                    continue
                reason = str(entry.get("reason") or "")
                if reason:
                    proc.merge_skipped_reason = reason
                    proc.merge_skipped_detail = str(entry.get("detail") or "")
                    break
    return proc


def merge_chain_capsule(candidate: dict[str, Any]) -> str | None:
    """후보의 원 빌더 Capsule 경로를 병합 체인에 명시적으로 넘깁니다.

    리뷰어 Task 가 같은 워크트리에서 실행되면 워크트리 orca.capsule 이 리뷰 Capsule
    로 덮일 수 있습니다. 병합 체인이 워크트리 설정을 읽지 않도록 여기서 고정합니다.
    """
    raw = candidate.get("builder_capsule")
    if isinstance(raw, str) and raw.strip():
        return raw
    return None


def send_notification(
    notify: str | None,
    subject: str,
    body: str,
    run_id: str | None = None,
) -> dict[str, Any] | None:
    if not notify:
        return None
    binary = os.environ.get("ORCA_BIN") or "orca"
    argv = [
        binary,
        "orchestration",
        "send",
        "--to",
        notify,
        "--type",
        "status",
        "--subject",
        subject,
        "--body",
        body,
    ]
    if run_id:
        argv.extend(["--run", run_id])
    try:
        proc = subprocess.run(  # nosec B603 - 고정 토큰 목록으로 상태를 알립니다
            argv,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        return {"ok": proc.returncode == 0, "body": body, "error": (proc.stderr or "").strip()}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "body": body, "error": str(exc)}


def notify_state_path(repo: Path) -> Path:
    """직전 회차의 알림 판정 상태 파일 경로를 반환합니다."""
    return repo / RESULT_DIR / NOTIFY_STATE_FILENAME


def compute_notify_state(payload: dict[str, Any]) -> str:
    """결과 payload 를 알림 중복 판정용 상태 문자열로 요약합니다."""
    failures = payload.get("failures") or []
    if payload.get("status") == "failed" or failures:
        reasons: set[str] = set()
        for item in failures:
            if isinstance(item, dict):
                reason = item.get("reason") or item.get("code")
                if reason:
                    reasons.add(str(reason))
        for candidate in payload.get("candidates") or []:
            if isinstance(candidate, dict) and candidate.get("decision") == "failed":
                reasons.add(str(candidate.get("reason") or "merge_chain_failed"))
        if not reasons:
            reasons.add("failed")
        return "failed:" + ",".join(sorted(reasons))
    if payload.get("status") == "skipped" and payload.get("reason") == "lock_held":
        return "skipped:lock_held"
    preconditions = payload.get("preconditions") or {}
    codes = sorted(
        {
            str(item.get("code"))
            for item in preconditions.get("failures") or []
            if isinstance(item, dict) and item.get("code")
        }
    )
    if codes:
        return "preconditions_failed:" + ",".join(codes)
    return "ok"


def load_notify_state(repo: Path) -> tuple[str | None, str]:
    """직전 상태를 읽습니다. 반환값은 (상태, 상태) 이며 두 번째는 ok/missing/corrupt 입니다."""
    path = notify_state_path(repo)
    if not path.exists():
        return None, "missing"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None, "corrupt"
    if (
        not isinstance(data, dict)
        or data.get("schema") != NOTIFY_STATE_SCHEMA
        or not isinstance(data.get("state"), str)
        or not data["state"].strip()
    ):
        return None, "corrupt"
    return data["state"].strip(), "ok"


def save_notify_state(repo: Path, state: str, payload: dict[str, Any]) -> Path:
    """이번 회차 상태를 원자적으로 기록합니다."""
    path = notify_state_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "schema": NOTIFY_STATE_SCHEMA,
        "state": state,
        "status": payload.get("status"),
        "updated_at": _now_iso(),
    }
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def should_notify_result(
    payload: dict[str, Any],
    previous_state: str | None,
    state_condition: str,
) -> tuple[bool, str, str]:
    """알림 여부·사유·현재 상태를 돌려줍니다.

    병합 성공과 병합 실패는 항상 알립니다. 그 밖에는 상태 파일이 없거나 손상됐으면
    fail-open 으로 알리고, 직전 상태와 달라졌을 때만 알립니다.
    """
    current_state = compute_notify_state(payload)
    if payload.get("merged"):
        return True, "merged", current_state
    if payload.get("status") == "failed" or payload.get("failures"):
        return True, "failed", current_state
    if state_condition != "ok" or previous_state is None:
        return True, f"state_{state_condition}", current_state
    if current_state != previous_state:
        return True, "state_changed", current_state
    return False, "unchanged", current_state


def _send_state_notification(
    repo: Path,
    notify: str,
    run_id: str | None,
    payload: dict[str, Any],
    previous_state: str | None,
    state_condition: str,
    subject: str,
    body: str,
) -> list[dict[str, Any]]:
    """상태 변화 규칙에 따라 필요할 때만 알림을 보내고 상태 파일을 갱신합니다."""
    should_notify, reason, current_state = should_notify_result(
        payload, previous_state, state_condition
    )
    if not should_notify:
        return []
    text = body.replace("\n", " ").strip()
    if reason == "state_changed":
        text = f"{text} (직전 상태: {previous_state})"
    elif reason == "state_missing":
        text = f"{text} (직전 상태 파일 없음)"
    elif reason == "state_corrupt":
        text = f"{text} (직전 상태 파일 손상)"
    notice = send_notification(notify, subject, text, run_id)
    if notice is None or notice.get("ok", False):
        save_notify_state(repo, current_state, payload)
    return [notice] if notice is not None else []


def _collect_review_entries(
    repo: Path,
    tasks: list[dict[str, Any]],
    worktrees: list[Path],
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for task in tasks:
        task_id = str(task.get("id") or "")
        capsule_file = find_capsule_file(repo, task, worktrees)
        capsule_text = _read_text(capsule_file) if capsule_file is not None else ""
        role = ""
        if capsule_text:
            role = (parse_capsule_scalar(capsule_text, "role") or "").strip().lower()
        report_path = (
            (parse_capsule_scalar(capsule_text, "report_path") or "").strip()
            if capsule_text
            else ""
        )
        target_id = (
            (parse_capsule_scalar(capsule_text, "review_target_task_id") or "").strip()
            if capsule_text
            else ""
        )
        if role and role != "reviewer":
            continue
        if not role and not target_id:
            continue
        report_data: Any = None
        report_file = find_report_file(repo, report_path, worktrees) if report_path else None
        if report_file is not None:
            try:
                report_data = json.loads(report_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                report_data = None
        status = str(task.get("status") or "").strip().lower()
        completed = status in COMPLETED_STATUSES
        if completed:
            verdict, violations = evaluate_review(capsule_text, report_data)
            state = "completed"
        elif _is_in_progress(task):
            verdict, violations = "in_progress", []
            state = "in_progress"
        else:
            verdict, violations = "stopped", []
            state = "stopped"
        created_at = str(task.get("created_at") or "")
        raw_completed_at = str(task.get("completed_at") or "")
        completed_at = raw_completed_at or created_at
        entries.append(
            {
                "task_id": task_id,
                "status": status or None,
                "state": state,
                "completed": completed,
                "created_at": created_at,
                "raw_completed_at": raw_completed_at,
                "completed_at": completed_at,
                "sort_key": (_parse_ts(completed_at), task_id),
                "capsule_file": str(capsule_file) if capsule_file else None,
                "report_path": report_path or None,
                "report_file": str(report_file) if report_file else None,
                "target_task_id": target_id or None,
                "verdict": verdict,
                "violations": violations,
                "capsule_text": capsule_text,
                "report_data": report_data,
            }
        )
    return entries


def _collect_reviews(
    repo: Path,
    tasks: list[dict[str, Any]],
    worktrees: list[Path],
) -> list[dict[str, Any]]:
    reviews = [
        entry for entry in _collect_review_entries(repo, tasks, worktrees) if entry["completed"]
    ]
    reviews.sort(key=lambda item: (item["sort_key"], item["task_id"]))
    return reviews


def _review_branch_key(
    repo: Path,
    review: dict[str, Any],
    tasks_by_id: dict[str, dict[str, Any]],
    worktrees: list[Path],
    branch_lookup: Any,
    base: str,
) -> str | None:
    target_id = str(review.get("target_task_id") or "")
    branch = None
    if target_id:
        target = tasks_by_id.get(target_id)
        if target is not None:
            report, _, _ = _builder_report(repo, target, worktrees)
            if report is not None:
                branch = _report_branch(report, base)
        if not branch:
            branch = branch_lookup(target_id)
    if not branch:
        branch = _reviewed_branch(review.get("report_data"), base)
    return branch or None


def _newest_review(entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    if len(entries) <= 1:
        return entries[0] if entries else None
    created = [_parse_ts(entry.get("created_at")) for entry in entries]
    completed = [_parse_ts(entry.get("raw_completed_at")) for entry in entries]
    if all(value > 0 for value in created):
        if len(set(created)) == len(entries):
            return entries[max(range(len(entries)), key=lambda index: created[index])]
        if all(value > 0 for value in completed):
            keys = list(zip(created, completed, strict=True))
            if len(set(keys)) == len(entries):
                return entries[max(range(len(entries)), key=lambda index: keys[index])]
        return None
    if all(value > 0 for value in completed) and len(set(completed)) == len(entries):
        return entries[max(range(len(entries)), key=lambda index: completed[index])]
    return None


def _displaced_review_reason(latest: dict[str, Any]) -> str:
    state = latest.get("state")
    if state == "in_progress":
        return "newer_review_in_progress"
    if state == "stopped":
        return "newer_review_stopped"
    verdict = str(latest.get("verdict") or "")
    if verdict == "pass":
        return "newer_review_pass"
    if verdict == "fail":
        return "newer_review_fail"
    if verdict == "unknown" or latest.get("report_data") is None:
        return "newer_review_report_missing"
    return f"newer_review_{verdict or 'unknown'}"


def _latest_review_decisions(entries: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    by_branch: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        branch = entry.get("branch_key")
        if not branch:
            continue
        by_branch.setdefault(str(branch), []).append(entry)
    decisions: dict[str, dict[str, Any]] = {}
    for group in by_branch.values():
        if len(group) == 1:
            entry = group[0]
            decisions[entry["task_id"]] = {
                "status": "latest",
                "latest_task_id": entry["task_id"],
                "latest_state": entry.get("state"),
                "latest_verdict": entry.get("verdict"),
            }
            continue
        latest = _newest_review(group)
        if latest is None:
            for entry in group:
                decisions[entry["task_id"]] = {
                    "status": "undetermined",
                    "latest_task_id": None,
                    "latest_state": "undetermined",
                    "latest_verdict": None,
                }
            continue
        displaced_reason = _displaced_review_reason(latest)
        for entry in group:
            if entry is latest:
                decisions[entry["task_id"]] = {
                    "status": "latest",
                    "latest_task_id": entry["task_id"],
                    "latest_state": entry.get("state"),
                    "latest_verdict": entry.get("verdict"),
                }
            else:
                decisions[entry["task_id"]] = {
                    "status": "displaced",
                    "latest_task_id": latest["task_id"],
                    "latest_state": latest.get("state"),
                    "latest_verdict": latest.get("verdict"),
                    "displaced_reason": displaced_reason,
                }
    return decisions


def failure_state_path(repo: Path) -> Path:
    return repo / RESULT_DIR / FAILURE_STATE_RELATIVE


def load_failure_state(repo: Path) -> dict[str, dict[str, Any]]:
    """실패 기록을 읽습니다. 파일이 없거나 깨졌으면 기록이 없는 것으로 봅니다."""
    state: dict[str, dict[str, Any]] = {"branches": {}, "notified": {}}
    try:
        data = json.loads(failure_state_path(repo).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return state
    if not isinstance(data, dict) or data.get("schema") != FAILURE_STATE_SCHEMA:
        return state
    branches = data.get("branches")
    if isinstance(branches, dict):
        state["branches"] = {
            name: entry
            for name, entry in branches.items()
            if isinstance(entry, dict) and isinstance(entry.get("count"), int)
        }
    notified = data.get("notified")
    if isinstance(notified, dict):
        state["notified"] = dict(notified)
    return state


def save_failure_state(repo: Path, state: dict[str, dict[str, Any]]) -> None:
    path = failure_state_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    data = {"schema": FAILURE_STATE_SCHEMA, **state}
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def classify_failure(step: str, detail: str) -> str:
    """병합 체인 실패를 분류합니다. 분류할 수 없으면 결정적 실패입니다."""
    if "premerge-frontend-verify" in detail:
        return FAILURE_FRONTEND_EVIDENCE
    if step in TRANSIENT_STEPS:
        return FAILURE_TRANSIENT
    if not TEST_FAILURE_RE.search(detail) and TRANSIENT_DETAIL_RE.search(detail):
        return FAILURE_TRANSIENT
    return FAILURE_DETERMINISTIC


def _failure_step_and_detail(
    proc: subprocess.CompletedProcess[str],
    branch: str,
    batch_plan: dict[str, Any] | None,
) -> tuple[str, str] | None:
    """실패 단계와 사유를 돌려줍니다. 이 브랜치 탓이 아닌 실패면 None 입니다."""
    tail = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    skipped_reason = getattr(proc, "merge_skipped_reason", None)
    if skipped_reason:
        if skipped_reason in UNRECORDED_SKIP_REASONS:
            return None
        return str(skipped_reason), str(getattr(proc, "merge_skipped_detail", ""))
    if batch_plan is not None:
        payload = batch_plan.get("payload") or {}
    else:
        try:
            payload = json.loads(proc.stdout or "{}")
        except (json.JSONDecodeError, TypeError):
            payload = {}
    stopped = payload.get("stopped") if isinstance(payload, dict) else None
    if not isinstance(stopped, dict):
        return "", tail
    # 묶음에서 다른 브랜치가 멈춘 것이면 이 브랜치는 시도되지 않았습니다.
    if batch_plan is not None and stopped.get("branch") not in (None, "", branch):
        return None
    return str(stopped.get("step") or ""), f"{stopped.get('detail') or ''}\n{tail}"


def _interaction_bystander(branch: str, batch_plan: dict[str, Any] | None) -> bool:
    """묶음 상호작용 실패는 순서상 마지막 브랜치만 기억해 나머지가 먼저 병합되게 합니다."""
    results = (batch_plan or {}).get("branch_results") or {}
    involved = [
        name
        for name, result in results.items()
        if result.get("skipped_reason") == "batch_full_suite_interaction"
    ]
    return branch in involved and branch != involved[-1]


def check_frontend_evidence(repo: Path, base: str, commit: str) -> tuple[bool | None, str]:
    """병합 전 화면 증거 훅과 같은 판정을 돌립니다.

    돌려주는 값은 (판정, 증거 파일 지문) 입니다. 판정이 None 이면 불확실하다는 뜻이며
    호출부는 건너뛰지 않고 원래 병합 경로로 보내 훅이 판단하게 합니다.
    """
    git_failed: list[bool] = []

    def runner(cmd: Any) -> subprocess.CompletedProcess[str]:
        proc = _git(repo, *list(cmd)[1:])
        git_failed.append(proc.returncode != 0)
        return proc

    try:
        # 훅은 저장소 루트에서 돌므로 상대 경로는 저장소 기준입니다.
        evidence_path = repo / resolve_evidence_path(None, runner)
        signature = (
            hashlib.sha256(evidence_path.read_bytes()).hexdigest()
            if evidence_path.is_file()
            else "missing"
        )
        code, _message = verify_premerge_gate(
            target_branch=base,
            evidence_path=evidence_path,
            source_commit=commit,
            runner=runner,
        )
    except Exception:
        return None, "unknown"
    if any(git_failed):
        return None, signature
    return code == 0, signature


def failure_hold_release(
    repo: Path,
    base: str,
    entry: dict[str, Any] | None,
    head: str,
) -> str | None:
    """보류 중이면 풀리는 조건 설명을, 다시 시도해도 되면 None 을 돌려줍니다."""
    if not entry or entry.get("head") != head:
        return None
    count = int(entry.get("count") or 0)
    kind = entry.get("kind")
    if kind == FAILURE_TRANSIENT:
        delay = (
            TRANSIENT_SLOW_RETRY_DELAY
            if count >= MAX_CONSECUTIVE_FAILURES
            else TRANSIENT_RETRY_DELAY
        )
        try:
            failed_at = datetime.fromisoformat(str(entry.get("failed_at")))
            retry_at = _as_aware_utc(failed_at) + delay
        except ValueError:
            return None
        if _now_utc() >= retry_at:
            return None
        return f"{retry_at.strftime('%Y-%m-%dT%H:%M:%SZ')} 이후 재시도, 새 커밋 또는 --retry-branch"
    hard_count = int(entry.get("hard_count", count) or 0)
    if hard_count >= MAX_CONSECUTIVE_FAILURES:
        return f"같은 커밋이 {hard_count}회 실패: 새 커밋 또는 --retry-branch"
    if kind == FAILURE_FRONTEND_EVIDENCE:
        valid, signature = check_frontend_evidence(repo, base, head)
        # 불확실하면 보류하지 않고 훅이 판단하게 합니다. 끝없는 반복은 위의 상한이 막습니다.
        if valid is None or (valid and signature != entry.get("evidence_signature")):
            return None
        return "이 브랜치 트리에 맞는 화면 증거 갱신, 새 커밋 또는 --retry-branch"
    if _branch_head_commit(repo, base) != entry.get("base_commit"):
        return None
    return "기준 브랜치 커밋 변경, 새 커밋 또는 --retry-branch"


def record_failure(
    repo: Path,
    base: str,
    state: dict[str, dict[str, Any]],
    branch: str,
    head: str,
    step: str,
    detail: str,
) -> None:
    previous = state["branches"].get(branch) or {}
    if previous.get("head") != head:
        previous = {}
    count = int(previous.get("count") or 0)
    hard_count = int(previous.get("hard_count", count) or 0)
    kind = classify_failure(step, detail)
    entry: dict[str, Any] = {
        "branch": branch,
        "head": head,
        "base_commit": _branch_head_commit(repo, base),
        "kind": kind,
        "failed_at": _now_iso(),
        "count": count + 1,
        # 일시 실패는 영구 보류 상한에 넣지 않습니다.
        "hard_count": hard_count + (kind != FAILURE_TRANSIENT),
    }
    if kind == FAILURE_FRONTEND_EVIDENCE:
        entry["evidence_signature"] = check_frontend_evidence(repo, base, head)[1]
    state["branches"][branch] = entry
    save_failure_state(repo, state)


def _hold_candidate(
    args: argparse.Namespace,
    repo: Path,
    state: dict[str, dict[str, Any]],
    payload: dict[str, Any],
    candidate: dict[str, Any],
    reason: str,
    release: str,
) -> None:
    """후보를 건너뛰고, 같은 브랜치 커밋의 보류는 한 번만 알립니다."""
    branch = candidate["branch"]
    head = candidate["branch_head"]
    candidate["reason"] = reason
    payload["skipped"].append(
        {
            "review_task_id": candidate["review_task_id"],
            "branch": branch,
            "reason": reason,
            "release_condition": release,
            "expected_head": head,
        }
    )
    if args.dry_run or not args.notify or state["notified"].get(branch) == head:
        return
    notice = send_notification(
        args.notify,
        f"auto_merge 보류: {branch}",
        f"브랜치 {branch} 병합 보류 ({reason}). 풀리는 조건: {release}",
        args.run_id,
    )
    if notice:
        payload["notifications"].append(notice)
        if notice.get("ok", False):
            state["notified"][branch] = head
            save_failure_state(repo, state)


def _result_path(repo: Path) -> Path:
    directory = repo / RESULT_DIR
    directory.mkdir(parents=True, exist_ok=True)
    stamp = _now_utc().strftime("%Y%m%dT%H%M%SZ")
    candidate = directory / f"{stamp}.json"
    suffix = 2
    while candidate.exists():
        candidate = directory / f"{stamp}-{suffix}.json"
        suffix += 1
    return candidate


def _write_result(repo: Path, payload: dict[str, Any]) -> Path:
    path = _result_path(repo)
    payload["result_path"] = str(path.relative_to(repo))
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def process_once(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    repo = Path(args.repo).expanduser().resolve()
    started_at = _now_iso()
    payload: dict[str, Any] = {
        "schema": "ORCA_AUTO_MERGE_RESULT_V1",
        "run_id": args.run_id,
        "repo": str(repo),
        "base": args.base,
        "dry_run": bool(args.dry_run),
        "once": bool(args.once),
        "started_at": started_at,
        "finished_at": None,
        "status": "noop",
        "preconditions": {"ok": True, "failures": []},
        "reviews": [],
        "candidates": [],
        "merged": [],
        "skipped": [],
        "failures": [],
        "notifications": [],
        "warnings": [],
    }
    lock_handle = acquire_lock(repo)
    notify_enabled = bool(args.notify) and not args.dry_run
    if lock_handle is None:
        payload["status"] = "skipped"
        payload["reason"] = "lock_held"
        payload["preconditions"] = {
            "ok": False,
            "failures": [
                {
                    "code": "lock_held",
                    "detail": "다른 orca_auto_merge 실행기가 잠금을 보유 중입니다.",
                }
            ],
        }
        payload["finished_at"] = _now_iso()
        if notify_enabled:
            previous_state, state_condition = load_notify_state(repo)
            payload["notifications"].extend(
                _send_state_notification(
                    repo,
                    args.notify,
                    args.run_id,
                    payload,
                    previous_state,
                    state_condition,
                    "auto_merge 중단: 잠금 보유",
                    "다른 orca_auto_merge 실행기가 잠금을 보유 중이라 병합을 실행하지 않았습니다.",
                )
            )
        _write_result(repo, payload)
        return payload, EXIT_OK

    exit_code = EXIT_OK
    try:
        if not args.run_id:
            payload["status"] = "noop"
            payload["preconditions"] = {
                "ok": False,
                "failures": [{"code": "run_id_missing", "detail": "--run-id 가 필요합니다."}],
            }
            payload["finished_at"] = _now_iso()
            if notify_enabled:
                previous_state, state_condition = load_notify_state(repo)
                payload["notifications"].extend(
                    _send_state_notification(
                        repo,
                        args.notify,
                        args.run_id,
                        payload,
                        previous_state,
                        state_condition,
                        "auto_merge 중단: 사전 조건 미충족",
                        "사전 조건 미충족으로 병합을 실행하지 않았습니다: run_id_missing",
                    )
                )
            _write_result(repo, payload)
            return payload, EXIT_OK

        preconditions = gather_preconditions(repo, args.base)
        payload["preconditions"] = preconditions
        if not preconditions["ok"]:
            payload["status"] = "noop"
            heavy_only = _heavy_operation_only_failures(preconditions["failures"])
            if heavy_only:
                payload["heavy_operation_avoided"] = True
            payload["finished_at"] = _now_iso()
            if notify_enabled and not heavy_only:
                codes = ",".join(item["code"] for item in preconditions["failures"])
                previous_state, state_condition = load_notify_state(repo)
                payload["notifications"].extend(
                    _send_state_notification(
                        repo,
                        args.notify,
                        args.run_id,
                        payload,
                        previous_state,
                        state_condition,
                        "auto_merge 중단: 사전 조건 미충족",
                        f"사전 조건 미충족으로 병합을 실행하지 않았습니다: {codes}",
                    )
                )
            _write_result(repo, payload)
            return payload, EXIT_OK

        db_path = Path(args.orca_db).expanduser()
        all_tasks = _tasks(db_path, args.run_id)
        tasks_by_id = {str(task.get("id") or ""): task for task in all_tasks}
        worktrees = worktree_paths(repo)
        meta = _task_meta(repo, all_tasks, worktrees)
        branch_lookup = _task_branch_resolver(repo, db_path, worktrees, tasks_by_id, args.base)
        warnings: list[dict[str, Any]] = []
        lineage_maps = _lineage_maps(tasks_by_id, meta, branch_lookup, warnings)
        payload["warnings"] = warnings
        all_reviews = _collect_review_entries(repo, all_tasks, worktrees)
        for review in all_reviews:
            target_id = review.get("target_task_id") or ""
            root_id = lineage_maps["roots"].get(target_id, "") if target_id else ""
            review["root_builder_task_id"] = root_id or None
            review["branch_key"] = _review_branch_key(
                repo, review, tasks_by_id, worktrees, branch_lookup, args.base
            )
        reviews = sorted(
            [review for review in all_reviews if review["completed"]],
            key=lambda item: (item["sort_key"], item["task_id"]),
        )
        review_decisions = _latest_review_decisions(all_reviews)

        review_rows: list[dict[str, Any]] = []
        for review in reviews:
            review_rows.append(
                {
                    "task_id": review["task_id"],
                    "completed_at": review["completed_at"],
                    "target_task_id": review["target_task_id"],
                    "root_builder_task_id": review["root_builder_task_id"],
                    "verdict": review["verdict"],
                    "violations": review["violations"],
                }
            )
        payload["reviews"] = review_rows

        for review in all_reviews:
            if review["completed"]:
                continue
            decision = review_decisions.get(review["task_id"]) or {}
            if decision.get("status") != "latest":
                continue
            reason = "review_in_progress" if review["state"] == "in_progress" else "review_stopped"
            payload["skipped"].append(
                {
                    "review_task_id": review["task_id"],
                    "branch": review.get("branch_key"),
                    "reason": reason,
                    "detail": f"최신 리뷰 상태: {review.get('status') or 'unknown'}",
                }
            )

        attempted_merge = False
        stopped_on_failure = False
        pending_merges: list[dict[str, Any]] = []
        failure_state = load_failure_state(repo)
        retry_branches = list(args.retry_branch or [])
        for name in retry_branches:
            failure_state["branches"].pop(name, None)
            failure_state["notified"].pop(name, None)
        if retry_branches and not args.dry_run:
            save_failure_state(repo, failure_state)
        for review in reviews:
            decision = review_decisions.get(review["task_id"]) or {}
            decision_status = decision.get("status")
            if decision_status == "undetermined" and review["verdict"] == "pass":
                payload["skipped"].append(
                    {
                        "review_task_id": review["task_id"],
                        "branch": review.get("branch_key"),
                        "reason": "review_recency_undetermined",
                        "detail": (
                            "같은 브랜치 리뷰의 최신 순서를 기록된 시각으로 "
                            "정할 수 없어 병합하지 않습니다."
                        ),
                    }
                )
                continue
            if decision_status == "displaced" and review["verdict"] == "pass":
                payload["skipped"].append(
                    {
                        "review_task_id": review["task_id"],
                        "branch": review.get("branch_key"),
                        "reason": decision.get("displaced_reason") or "newer_review",
                        "latest_review_task_id": decision.get("latest_task_id"),
                    }
                )
                continue
            if review["verdict"] != "pass":
                skipped_entry: dict[str, Any] = {
                    "review_task_id": review["task_id"],
                    "branch": None,
                    "reason": review_skip_reason(review["verdict"], review["violations"]),
                    "detail": review["violations"][0] if review["violations"] else None,
                }
                if decision_status == "displaced":
                    skipped_entry["latest_review_task_id"] = decision.get("latest_task_id")
                    skipped_entry["superseded_by_newer_review"] = True
                elif decision_status == "undetermined":
                    skipped_entry["review_recency_undetermined"] = True
                payload["skipped"].append(skipped_entry)
                continue
            review_id = review["task_id"]
            target_id = review.get("target_task_id") or ""
            root_id = review.get("root_builder_task_id") or ""
            candidate: dict[str, Any] = {
                "review_task_id": review_id,
                "review_completed_at": review["completed_at"],
                "root_builder_task_id": root_id or None,
                "review_verdict": review["verdict"],
                "builder_task_id": None,
                "branch": None,
                "decision": "skipped",
                "reason": None,
                "merge_exit_code": None,
            }
            payload["candidates"].append(candidate)

            review_stamp = _parse_ts(review["completed_at"])
            newer_fail = [
                other
                for other in reviews
                if other["task_id"] != review_id
                and other.get("root_builder_task_id") == root_id
                and other["verdict"] == "fail"
                and review_stamp > 0
                and _parse_ts(other["completed_at"]) > review_stamp
            ]
            if newer_fail:
                candidate["reason"] = "newer_review_fail"
                payload["skipped"].append(
                    {
                        "review_task_id": review_id,
                        "branch": review.get("branch_key"),
                        "reason": "newer_review_fail",
                        "newer_review_task_id": newer_fail[-1]["task_id"],
                        "latest_review_task_id": newer_fail[-1]["task_id"],
                    }
                )
                continue

            if not target_id:
                candidate["reason"] = "review_target_missing"
                payload["skipped"].append(
                    {"review_task_id": review_id, "branch": None, "reason": "review_target_missing"}
                )
                continue

            if target_id not in tasks_by_id:
                candidate["reason"] = "builder_task_missing"
                payload["skipped"].append(
                    {
                        "review_task_id": review_id,
                        "branch": None,
                        "reason": "builder_task_missing",
                    }
                )
                continue

            lineage_status = _lineage_review_status(target_id, tasks_by_id, meta, lineage_maps)
            lineage_reason = lineage_status.get("reason")
            if lineage_reason:
                candidate["reason"] = lineage_reason
                payload["skipped"].append(
                    {
                        "review_task_id": review_id,
                        "branch": None,
                        "reason": lineage_reason,
                        "review_target_task_id": target_id,
                    }
                )
                continue

            latest_builder_id = str(lineage_status.get("latest_builder_id") or target_id)
            builder_task = tasks_by_id.get(latest_builder_id) or tasks_by_id.get(target_id)
            if builder_task is None:
                candidate["reason"] = "builder_task_missing"
                payload["skipped"].append(
                    {
                        "review_task_id": review_id,
                        "branch": None,
                        "reason": "builder_task_missing",
                    }
                )
                continue
            candidate["builder_task_id"] = str(builder_task.get("id") or latest_builder_id)

            report, capsule_file, report_reason = _builder_report(repo, builder_task, worktrees)
            candidate["builder_capsule"] = str(capsule_file) if capsule_file else None
            if report is None:
                reason = report_reason or "branch_unresolved"
                candidate["reason"] = reason
                payload["skipped"].append(
                    {"review_task_id": review_id, "branch": None, "reason": reason}
                )
                continue
            branch = _report_branch(report, args.base)
            if not branch:
                candidate["reason"] = "branch_unresolved"
                payload["skipped"].append(
                    {
                        "review_task_id": review_id,
                        "branch": None,
                        "reason": "branch_unresolved",
                    }
                )
                continue
            candidate["branch"] = branch

            if branch == args.base or not branch_exists(repo, branch):
                candidate["reason"] = "branch_missing"
                payload["skipped"].append(
                    {"review_task_id": review_id, "branch": branch, "reason": "branch_missing"}
                )
                continue
            reviewed_commit = _reviewed_commit(report)
            if not reviewed_commit:
                candidate["reason"] = "commit_unresolved"
                payload["skipped"].append(
                    {
                        "review_task_id": review_id,
                        "branch": branch,
                        "reason": "commit_unresolved",
                    }
                )
                continue
            review_report = review.get("report_data")
            reviewed_branch = _reviewed_branch(review_report, args.base)
            if not reviewed_branch:
                candidate["reason"] = "reviewed_branch_unresolved"
                payload["skipped"].append(
                    {
                        "review_task_id": review_id,
                        "branch": branch,
                        "reason": "reviewed_branch_unresolved",
                    }
                )
                continue
            review_commit = _full_reviewed_commit(review_report)
            if not review_commit:
                candidate["reason"] = "reviewed_commit_unresolved"
                payload["skipped"].append(
                    {
                        "review_task_id": review_id,
                        "branch": branch,
                        "reason": "reviewed_commit_unresolved",
                    }
                )
                continue
            if reviewed_branch != branch:
                candidate["reason"] = "reviewed_branch_mismatch"
                candidate["reviewed_branch"] = reviewed_branch
                payload["skipped"].append(
                    {
                        "review_task_id": review_id,
                        "branch": branch,
                        "reason": "reviewed_branch_mismatch",
                        "reviewed_branch": reviewed_branch,
                    }
                )
                continue
            if review_commit != reviewed_commit:
                candidate["reason"] = "reviewed_commit_mismatch"
                candidate["reviewed_commit"] = review_commit
                payload["skipped"].append(
                    {
                        "review_task_id": review_id,
                        "branch": branch,
                        "reason": "reviewed_commit_mismatch",
                        "reviewed_commit": review_commit,
                    }
                )
                continue
            reviewed_commit = review_commit
            head_commit = _branch_head_commit(repo, branch)
            if not _commit_matches_review(head_commit, reviewed_commit):
                candidate["reason"] = "unreviewed_commits"
                candidate["reviewed_commit"] = reviewed_commit
                candidate["branch_head"] = head_commit or None
                payload["skipped"].append(
                    {
                        "review_task_id": review_id,
                        "branch": branch,
                        "reason": "unreviewed_commits",
                        "reviewed_commit": reviewed_commit,
                        "branch_head": head_commit or None,
                    }
                )
                continue
            candidate["reviewed_commit"] = reviewed_commit
            candidate["branch_head"] = head_commit
            if branch_merged(repo, args.base, branch):
                candidate["reason"] = "already_merged"
                payload["skipped"].append(
                    {"review_task_id": review_id, "branch": branch, "reason": "already_merged"}
                )
                continue
            paths = changed_paths(repo, args.base, branch)
            if paths is None:
                candidate["reason"] = "diff_failed"
                payload["skipped"].append(
                    {"review_task_id": review_id, "branch": branch, "reason": "diff_failed"}
                )
                continue
            promotion_paths = [item for item in paths if is_promotion_path(item)]
            if promotion_paths:
                candidate["reason"] = "promotion_path_excluded"
                candidate["promotion_paths"] = promotion_paths
                payload["skipped"].append(
                    {
                        "review_task_id": review_id,
                        "branch": branch,
                        "reason": "promotion_path_excluded",
                        "paths": promotion_paths,
                    }
                )
                continue

            release = failure_hold_release(
                repo, args.base, failure_state["branches"].get(branch), head_commit
            )
            if release:
                _hold_candidate(
                    args,
                    repo,
                    failure_state,
                    payload,
                    candidate,
                    "repeat_failure_held",
                    release,
                )
                continue
            if check_frontend_evidence(repo, args.base, head_commit)[0] is False:
                _hold_candidate(
                    args,
                    repo,
                    failure_state,
                    payload,
                    candidate,
                    "frontend_evidence_missing",
                    "이 브랜치 트리에 맞는 화면 증거 기록(scripts/frontend_verify.py --record)",
                )
                continue

            if args.dry_run:
                candidate["decision"] = "planned_merge"
                candidate["reason"] = "dry_run"
                continue

            message = derive_merge_message(repo, branch, None, base=args.base)
            pending_merges.append(
                {
                    "candidate": candidate,
                    "review_id": review_id,
                    "branch": branch,
                    "message": message,
                }
            )

        batch_plan: dict[str, Any] | None = None
        if len(pending_merges) >= 2:
            batch_plan = {
                "candidates": [
                    {
                        "branch": item["branch"],
                        "message": item["message"],
                        "capsule": merge_chain_capsule(item["candidate"]),
                        "expected_head": item["candidate"].get("branch_head"),
                    }
                    for item in pending_merges
                ],
                "executed": False,
            }

        for item in pending_merges:
            candidate = item["candidate"]
            review_id = item["review_id"]
            branch = item["branch"]
            message = item["message"]
            batch_already_executed = bool(batch_plan and batch_plan.get("executed"))
            heavy_conflicts = [] if batch_already_executed else check_heavy_operation_conflicts()
            if heavy_conflicts:
                first = heavy_conflicts[0]
                reason = str(first.get("code") or "heavy_operation_running")
                detail = str(first.get("detail") or "")
                candidate["decision"] = "skipped"
                candidate["reason"] = reason
                candidate["heavy_operation_detail"] = detail
                payload["skipped"].append(
                    {
                        "review_task_id": review_id,
                        "branch": branch,
                        "reason": reason,
                        "detail": detail,
                        "expected_head": candidate.get("branch_head"),
                    }
                )
                if _heavy_operation_only_failures(heavy_conflicts):
                    payload["heavy_operation_avoided"] = True
                    payload.setdefault("heavy_operation_avoidances", []).append(
                        {
                            "review_task_id": review_id,
                            "branch": branch,
                            "reason": reason,
                            "detail": detail,
                        }
                    )
                else:
                    preconditions = payload.setdefault(
                        "preconditions", {"ok": True, "failures": []}
                    )
                    preconditions["ok"] = False
                    preconditions.setdefault("failures", []).extend(heavy_conflicts)
                break
            merge_kwargs: dict[str, Any] = {
                "base": args.base,
                "remote": args.remote,
                "message": message,
                "verify_commands": (DEFAULT_VERIFY,),
                "archive_cache": True,
                "capsule": merge_chain_capsule(candidate),
                "expected_head": candidate.get("branch_head"),
            }
            if batch_plan is not None:
                merge_kwargs["batch_plan"] = batch_plan
            proc = run_merge_chain(
                repo,
                branch,
                **merge_kwargs,
            )
            candidate["merge_exit_code"] = int(proc.returncode)
            candidate["merge_message"] = message
            attempted_merge = True
            skipped_reason = getattr(proc, "merge_skipped_reason", None)
            if skipped_reason or int(proc.returncode) not in SUCCESS_EXIT_CODES:
                failure = _failure_step_and_detail(proc, branch, batch_plan)
                if failure and not _interaction_bystander(branch, batch_plan):
                    record_failure(
                        repo,
                        args.base,
                        failure_state,
                        branch,
                        candidate["branch_head"],
                        *failure,
                    )
            elif failure_state["branches"].pop(branch, None):
                failure_state["notified"].pop(branch, None)
                save_failure_state(repo, failure_state)
            if skipped_reason:
                candidate["decision"] = "skipped"
                candidate["reason"] = str(skipped_reason)
                payload["skipped"].append(
                    {
                        "review_task_id": review_id,
                        "branch": branch,
                        "reason": str(skipped_reason),
                        "detail": getattr(proc, "merge_skipped_detail", ""),
                        "expected_head": candidate.get("branch_head"),
                    }
                )
            elif int(proc.returncode) in SUCCESS_EXIT_CODES:
                candidate["decision"] = "merged"
                candidate["cleanup_pending"] = int(proc.returncode) == EXIT_CLEANUP_PENDING
                payload["merged"].append(
                    {
                        "branch": branch,
                        "builder_task_id": candidate["builder_task_id"],
                        "review_task_id": review_id,
                        "exit_code": int(proc.returncode),
                        "cleanup_pending": int(proc.returncode) == EXIT_CLEANUP_PENDING,
                    }
                )
                if args.notify:
                    notice = send_notification(
                        args.notify,
                        f"auto_merge 병합 완료: {branch}",
                        merge_completion_body(branch, review_id, proc),
                        args.run_id,
                    )
                    if notice:
                        payload["notifications"].append(notice)
            else:
                tail = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-800:]
                candidate["decision"] = "failed"
                candidate["reason"] = "merge_chain_failed"
                candidate["merge_output_tail"] = tail
                payload["failures"].append(
                    {
                        "branch": branch,
                        "builder_task_id": candidate["builder_task_id"],
                        "review_task_id": review_id,
                        "exit_code": int(proc.returncode),
                        "detail": tail,
                    }
                )
                exit_code = EXIT_FAILURE
                stopped_on_failure = True
                if args.notify:
                    notice = send_notification(
                        args.notify,
                        f"auto_merge 병합 실패: {branch}",
                        f"브랜치 {branch} 병합 실패 (review {review_id}, exit {proc.returncode})",
                        args.run_id,
                    )
                    if notice:
                        payload["notifications"].append(notice)
            batch_executed = bool(batch_plan and batch_plan.get("executed"))
            if args.once and attempted_merge and not batch_executed:
                break
            if stopped_on_failure and not batch_executed:
                break

        if exit_code == EXIT_FAILURE:
            payload["status"] = "failed"
        elif args.dry_run:
            payload["status"] = "dry_run"
        elif payload["merged"]:
            payload["status"] = "completed"
        else:
            payload["status"] = "noop"
        payload["finished_at"] = _now_iso()
        heavy_avoided_only = (
            bool(payload.get("heavy_operation_avoided"))
            and not payload["merged"]
            and not payload["failures"]
        )
        precondition_failures = (payload.get("preconditions") or {}).get("failures") or []
        if notify_enabled:
            previous_state, state_condition = load_notify_state(repo)
            if precondition_failures and not heavy_avoided_only and not payload["merged"]:
                codes = ",".join(str(item.get("code") or "") for item in precondition_failures)
                payload["notifications"].extend(
                    _send_state_notification(
                        repo,
                        args.notify,
                        args.run_id,
                        payload,
                        previous_state,
                        state_condition,
                        "auto_merge 중단: 사전 조건 미충족",
                        f"사전 조건 미충족으로 병합을 실행하지 않았습니다: {codes}",
                    )
                )
            elif not payload["merged"] and not payload["failures"] and not heavy_avoided_only:
                current_state = compute_notify_state(payload)
                body = f"자동 병합 결과 상태가 정상입니다 (현재 상태: {current_state})."
                payload["notifications"].extend(
                    _send_state_notification(
                        repo,
                        args.notify,
                        args.run_id,
                        payload,
                        previous_state,
                        state_condition,
                        "auto_merge 상태 변경: 정상",
                        body,
                    )
                )
            if not heavy_avoided_only and not any(
                not item.get("ok", False) for item in payload["notifications"]
            ):
                save_notify_state(repo, compute_notify_state(payload), payload)
        _write_result(repo, payload)
        return payload, exit_code
    except AutoMergeError as exc:
        payload["status"] = "failed"
        payload["error"] = str(exc)
        payload["failures"].append({"reason": "orca_db_error", "detail": str(exc)})
        payload["finished_at"] = _now_iso()
        if notify_enabled:
            save_notify_state(repo, compute_notify_state(payload), payload)
        _write_result(repo, payload)
        return payload, EXIT_FAILURE
    finally:
        release_lock(lock_handle)


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="리뷰 pass 브랜치를 코디네이터 없이 병합 체인으로 자동 병합합니다."
    )
    parser.add_argument("--repo", default=".", help="주 저장소 경로 (기본: 현재 디렉터리)")
    parser.add_argument(
        "--run-id",
        default=os.environ.get("ORCA_RUN_ID") or None,
        help="Orca Run ID (기본: ORCA_RUN_ID 환경변수)",
    )
    parser.add_argument(
        "--orca-db",
        "--db",
        dest="orca_db",
        default=str(DEFAULT_ORCA_DB),
        help="Orca SQLite DB 경로 (읽기 전용으로 엽니다)",
    )
    parser.add_argument("--base", default="main", help="병합 대상 기준 브랜치 (기본: main)")
    parser.add_argument("--remote", default="origin", help="푸시 원격 (기본: origin)")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="후보와 판정만 출력하고 실제 병합·알림을 하지 않습니다",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="한 번의 실행에서 최대 한 건의 병합만 시도합니다",
    )
    parser.add_argument(
        "--notify",
        default=None,
        help="병합·실패 결과를 orca orchestration send --type status 로 알릴 코디네이터 핸들",
    )
    parser.add_argument(
        "--retry-branch",
        action="append",
        default=[],
        help="실패 기록으로 보류된 브랜치의 기록을 지우고 다시 시도합니다(반복 지정 가능)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_arguments(argv)
    payload, exit_code = process_once(args)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
