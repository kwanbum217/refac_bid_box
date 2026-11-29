"""시간을 재는 측정 스크립트의 공용 무부하 검사기.

측정 스크립트는 결과를 내기 전에 이 모듈의 require_quiet_host 를 거칩니다.
pytest, mypy, 프런트 시험·빌드, Level 1/premerge 게이트, 판정 비교, 다른 측정이
같이 돌고 있으면 측정을 거부합니다. 2026-11-29 에 pytest 종료만 기다리고 측정해
다른 워크트리의 Level 1 게이트와 겹친 사례가 근거입니다.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess  # nosec B404 - 호스트 프로세스 목록 조회용으로만 씁니다
import sys
import time
from pathlib import Path
from typing import Any

# 부하로 보는 명령줄 부분 문자열. 대소문자를 구분하지 않고 비교합니다.
BUSY_PATTERNS: tuple[str, ...] = (
    "pytest",
    "mypy",
    "vitest",
    "vite build",
    "npm run build",
    "npm --prefix frontend run",
    "npm run build:css",
    "tailwindcss",
    "orca_level1_gate.py",
    "premerge_full_suite_gate.py",
    "judge_snapshot_diff.py",
    "benchmark_",
    "measure_",
)

# 측정 결과가 부하와 무관해 검사기를 붙이지 않는 스크립트와 그 사유.
QUIET_GUARD_EXEMPT: dict[str, str] = {
    "benchmark_provenance.py": "공용 계보 수집 모듈이며 자체 측정 진입점이 없습니다.",
    "measure_agent_bootstrap_cost.py": "문자 수만 세므로 호스트 부하와 무관합니다.",
    "measure_servc_split_variance.py": "분할별 정확도 분산만 재므로 호스트 부하와 무관합니다.",
    "measure_servc_tuning_noise.py": "하이퍼파라미터별 적중률 잡음만 재므로 부하와 무관합니다.",
    "measure_serving_model.py": "저장된 서빙 지표 파일만 읽고 쓰므로 부하와 무관합니다.",
}

_TARGET_GLOBS = ("benchmark_*.py", "measure_*.py", "run_*bench*.py")
_SETTINGS_MODULE = "_bench_worker_settings.py"


class ProcessListUnavailable(RuntimeError):
    """호스트 프로세스 목록을 얻지 못했을 때 올립니다."""


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _collect_process_rows() -> list[dict[str, Any]]:
    if os.name == "nt":
        command = [
            "powershell",
            "-NoProfile",
            "-Command",
            (
                "Get-CimInstance Win32_Process | "
                "Select-Object ProcessId,ParentProcessId,CommandLine | "
                "ConvertTo-Json -Compress"
            ),
        ]
        completed = subprocess.run(  # nosec B603 B607 - 고정 인자 목록과 표준 시스템 도구입니다
            command,
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode != 0:
            raise ProcessListUnavailable(completed.stderr.strip() or "powershell 실행 실패")
        raw = completed.stdout.strip()
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProcessListUnavailable(f"프로세스 JSON 해석 실패: {exc}") from exc
        entries = parsed if isinstance(parsed, list) else [parsed]
        rows: list[dict[str, Any]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            rows.append(
                {
                    "pid": _as_int(entry.get("ProcessId")),
                    "ppid": _as_int(entry.get("ParentProcessId")),
                    "command": entry.get("CommandLine") or "",
                }
            )
        return rows

    completed = subprocess.run(  # nosec B603 B607 - 고정 인자 목록과 표준 시스템 도구입니다
        ["ps", "-axo", "pid=,ppid=,command="],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise ProcessListUnavailable(completed.stderr.strip() or "ps 실행 실패")
    rows = []
    for line in completed.stdout.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3:
            continue
        pid = _as_int(parts[0])
        ppid = _as_int(parts[1])
        if pid is None:
            continue
        rows.append({"pid": pid, "ppid": ppid, "command": parts[2]})
    return rows


def _excluded_pids(rows: list[dict[str, Any]]) -> set[int]:
    """자기 자신과 조상 프로세스 pid 를 모읍니다."""
    parent_map: dict[int, int | None] = {}
    for row in rows:
        pid = _as_int(row.get("pid"))
        if pid is None:
            continue
        parent_map[pid] = _as_int(row.get("ppid"))

    excluded: set[int] = {os.getpid(), os.getppid()}
    current: int | None = os.getpid()
    seen: set[int] = set()
    while current is not None and current not in seen:
        seen.add(current)
        parent = parent_map.get(current)
        if parent is None and current == os.getpid():
            parent = os.getppid()
        if parent is None or parent <= 0:
            break
        excluded.add(parent)
        current = parent
    return excluded


def find_busy_processes(
    process_rows: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """부하로 보는 프로세스 목록을 돌려줍니다. 자기 자신과 조상은 제외합니다."""
    rows = _collect_process_rows() if process_rows is None else process_rows
    excluded = _excluded_pids(rows)
    patterns = [pattern.lower() for pattern in BUSY_PATTERNS]
    busy: list[dict[str, Any]] = []
    for row in rows:
        pid = _as_int(row.get("pid"))
        if pid is None or pid in excluded:
            continue
        command = str(row.get("command") or "")
        if not command:
            continue
        lowered = command.lower()
        if any(pattern in lowered for pattern in patterns):
            busy.append({"pid": pid, "ppid": _as_int(row.get("ppid")), "command": command})
    return busy


def _format_busy(busy: list[dict[str, Any]]) -> str:
    lines = ["부하로 보는 프로세스가 실행 중입니다."]
    for item in busy:
        lines.append(f"  pid={item.get('pid')} command={item.get('command')}")
    return "\n".join(lines)


def require_quiet_host(
    wait_seconds: float = 0,
    allow_concurrent: bool = False,
    poll_seconds: float = 15,
) -> dict[str, Any]:
    """호스트가 조용한지 확인하고 결과 상태를 돌려줍니다.

    조용하지 않고 기다려도 부하가 남으면 SystemExit(3) 으로 측정을 거부합니다.
    """
    wait_seconds = max(0.0, float(wait_seconds))
    poll_seconds = max(0.1, float(poll_seconds))
    started = time.monotonic()
    deadline = started + wait_seconds

    while True:
        try:
            busy = find_busy_processes()
        except Exception as exc:
            if allow_concurrent:
                print(
                    "경고: 호스트 프로세스 목록을 얻지 못했지만 --allow-concurrent-load 로 진행합니다.",
                    file=sys.stderr,
                )
                return {"status": "unknown_overridden", "busy": [], "error": str(exc)}
            print(
                "호스트 프로세스 목록을 얻지 못해 측정을 거부합니다. "
                "호스트에서 다시 실행하거나 --allow-concurrent-load 로 명시 우회하십시오.",
                file=sys.stderr,
            )
            raise SystemExit(3) from exc

        if not busy:
            if wait_seconds > 0:
                return {
                    "status": "waited",
                    "waited_seconds": round(time.monotonic() - started, 3),
                    "busy": [],
                }
            return {"status": "quiet", "busy": []}

        if allow_concurrent:
            print(
                "경고: 부하가 있는 상태에서 --allow-concurrent-load 로 측정을 진행합니다. "
                "이 결과는 정본 근거가 아닙니다.",
                file=sys.stderr,
            )
            print(_format_busy(busy), file=sys.stderr)
            return {
                "status": "overridden",
                "busy": busy,
                "waited_seconds": round(time.monotonic() - started, 3),
            }

        now = time.monotonic()
        if now >= deadline:
            print(_format_busy(busy), file=sys.stderr)
            print(
                "다른 검증 작업이 끝난 뒤 다시 측정하거나 --allow-concurrent-load 로 "
                "명시 우회하십시오.",
                file=sys.stderr,
            )
            raise SystemExit(3)

        time.sleep(min(poll_seconds, deadline - now))


def add_quiet_host_args(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """측정 스크립트 공통 인자를 붙입니다."""
    parser.add_argument(
        "--wait-quiet",
        type=float,
        default=0.0,
        metavar="SECONDS",
        help="호스트가 조용해질 때까지 기다릴 최대 시간(초). 기본 0",
    )
    parser.add_argument(
        "--allow-concurrent-load",
        action="store_true",
        default=False,
        help="다른 검증 작업과 겹쳐도 측정을 강제합니다. 정본 근거가 아니며 사유를 보고에 적어야 합니다",
    )
    return parser


def is_target_script(name: str) -> bool:
    """검사기 적용 대상 측정 스크립트 파일명인지 판정합니다."""
    if name == _SETTINGS_MODULE:
        return False
    return any(Path(name).match(pattern) for pattern in _TARGET_GLOBS)


def collect_target_scripts(scripts_dir: Path) -> list[Path]:
    """검사기 적용 대상 스크립트 경로를 정렬해 돌려줍니다."""
    found: dict[str, Path] = {}
    for pattern in _TARGET_GLOBS:
        for path in scripts_dir.glob(pattern):
            if path.is_file() and is_target_script(path.name):
                found[path.name] = path
    return [found[name] for name in sorted(found)]


def unguarded_scripts(scripts_dir: Path) -> list[str]:
    """검사기도 면제 사유도 없는 대상 스크립트 파일명을 돌려줍니다."""
    missing: list[str] = []
    for path in collect_target_scripts(scripts_dir):
        if path.name in QUIET_GUARD_EXEMPT:
            continue
        source = path.read_text(encoding="utf-8")
        if "require_quiet_host" not in source:
            missing.append(path.name)
    return missing
