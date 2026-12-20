#!/usr/bin/env python3
"""세션 종료 기록(NOTES) 초안을 만듭니다.

Orca Run 상태, main 최근 병합, 열린 워크트리, 미완료 Task 를 모아
docs/handoff/ 형식의 네 칸(목표·결정과 이유·실패한 시도·다음 할 일)
초안을 생성합니다. 사람이 채워야 하는 칸은 `(작성 필요)` 로 남깁니다.

사용 예:
    python3 scripts/session_notes.py --run run_cee81021662d
    python3 scripts/session_notes.py --date 2026-12-20 --json
"""

from __future__ import annotations

import argparse
import datetime
import json
import shutil
import subprocess  # nosec B404 - 쉘 없이 고정 인자 목록만 실행한다
import sys
from collections import Counter
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MERGE_LIMIT = 10
DONE_TASK_STATUSES = frozenset({"completed", "cancelled", "canceled", "archived"})
GIT_TIMEOUT_SECONDS = 30
ORCA_TIMEOUT_SECONDS = 30
PLACEHOLDER = "(작성 필요)"


class SessionNotesError(RuntimeError):
    """세션 노트 수집 또는 작성 실패."""


def _run(cmd: list[str], cwd: Path, timeout: int) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(  # nosec B603 - 쉘 없이 고정 인자 목록으로 실행한다
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise SessionNotesError(
            f"명령 실행 실패: {' '.join(str(part) for part in cmd[:3])}: {exc}"
        ) from exc


def _require_ok(proc: subprocess.CompletedProcess[str], label: str) -> str:
    if proc.returncode != 0:
        lines = (proc.stderr or proc.stdout).strip().splitlines()
        first = lines[0] if lines else f"exit {proc.returncode}"
        raise SessionNotesError(f"{label} 실패: {first}")
    return proc.stdout


def _orca_command(orca_bin: str) -> list[str]:
    value = orca_bin.strip()
    if not value:
        raise SessionNotesError("orca 실행 파일 경로가 비어 있다")
    if value.endswith(".py"):
        return [sys.executable, value]
    resolved = shutil.which(value)
    return [resolved] if resolved else [value]


def _orca_json(orca_bin: str, args: list[str], cwd: Path) -> dict[str, Any]:
    cmd = [*_orca_command(orca_bin), "orchestration", *args, "--json"]
    label = f"orca orchestration {' '.join(args)}"
    stdout = _require_ok(_run(cmd, cwd, ORCA_TIMEOUT_SECONDS), label)
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise SessionNotesError(f"{label} 응답 JSON 해석 실패: {exc}") from exc
    if not isinstance(payload, dict) or not payload.get("ok"):
        error = payload.get("error") if isinstance(payload, dict) else None
        message = error.get("message") if isinstance(error, dict) else stdout.strip()[:200]
        raise SessionNotesError(f"{label} 거부: {message}")
    result = payload.get("result")
    if not isinstance(result, dict):
        raise SessionNotesError(f"{label} 응답에 result 가 없다")
    return result


def resolve_run_id(orca_bin: str, run_id: str | None, cwd: Path) -> str:
    if run_id and run_id.strip():
        return run_id.strip()
    current = _orca_json(orca_bin, ["run-current"], cwd)
    current_id = current.get("runId")
    if not current_id:
        raise SessionNotesError("Run 이 바인딩되지 않았다. --run <run_id> 로 Run 을 지정한다.")
    return str(current_id)


def _parse_deps(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(item) for item in raw]
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return [text]
        if isinstance(parsed, list):
            return [str(item) for item in parsed]
        return [str(parsed)]
    return [str(raw)]


def fetch_run_status(orca_bin: str, run_id: str, cwd: Path) -> dict[str, Any]:
    show = _orca_json(orca_bin, ["run-show", "--id", run_id], cwd)
    task_list = _orca_json(orca_bin, ["task-list", "--run", run_id], cwd)
    raw_tasks = task_list.get("tasks")
    tasks: list[dict[str, Any]] = []
    if isinstance(raw_tasks, list):
        for item in raw_tasks:
            if not isinstance(item, dict):
                continue
            tasks.append(
                {
                    "id": str(item.get("id", "")),
                    "title": str(item.get("title", "")),
                    "status": str(item.get("status", "")),
                    "deps": _parse_deps(item.get("deps")),
                }
            )
    counts = Counter(task["status"] for task in tasks)
    return {
        "run_id": str(show.get("runId") or run_id),
        "objective": str(show.get("objective", "")).strip(),
        "tasks": tasks,
        "task_counts": dict(sorted(counts.items())),
    }


def fetch_main_merges(cwd: Path, limit: int) -> list[dict[str, str]]:
    fmt = "%h%x09%s"
    cmd = ["git", "log", "main", "--merges", "-n", str(limit), f"--format={fmt}"]
    stdout = _require_ok(_run(cmd, cwd, GIT_TIMEOUT_SECONDS), "git log main --merges")
    merges: list[dict[str, str]] = []
    for line in stdout.splitlines():
        if not line.strip():
            continue
        sha, _, subject = line.partition("\t")
        merges.append({"sha": sha.strip(), "subject": subject.strip()})
    return merges


def fetch_worktrees(cwd: Path) -> list[dict[str, str]]:
    cmd = ["git", "worktree", "list", "--porcelain"]
    stdout = _require_ok(_run(cmd, cwd, GIT_TIMEOUT_SECONDS), "git worktree list")
    worktrees: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in stdout.splitlines():
        if not line.strip():
            if current:
                worktrees.append(current)
                current = {}
            continue
        key, _, value = line.partition(" ")
        if key == "worktree":
            current["path"] = value
        elif key == "HEAD":
            current["head"] = value
        elif key == "branch":
            current["branch"] = value.removeprefix("refs/heads/")
        elif key == "detached":
            current["branch"] = ""
    if current:
        worktrees.append(current)
    return [
        {
            "path": item.get("path", ""),
            "branch": item.get("branch", ""),
            "head": item.get("head", ""),
        }
        for item in worktrees
    ]


def select_incomplete_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [task for task in tasks if task["status"] not in DONE_TASK_STATUSES]


def collect_session_data(
    cwd: Path, orca_bin: str, run_id: str | None, merge_limit: int
) -> dict[str, Any]:
    resolved_run_id = resolve_run_id(orca_bin, run_id, cwd)
    run = fetch_run_status(orca_bin, resolved_run_id, cwd)
    incomplete = select_incomplete_tasks(run["tasks"])
    return {
        "run": run,
        "main_merges": fetch_main_merges(cwd, merge_limit),
        "worktrees": fetch_worktrees(cwd),
        "incomplete_tasks": incomplete,
        "tasks_total": len(run["tasks"]),
        "tasks_completed": run["task_counts"].get("completed", 0),
    }


def _cell(value: Any) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    return text.replace("|", "\\|") or "-"


def render_notes(data: dict[str, Any], date_str: str) -> str:
    run = data["run"]
    run_id = run["run_id"]
    objective = run["objective"] or PLACEHOLDER
    incomplete = data["incomplete_tasks"]
    worktrees = data["worktrees"]
    merges = data["main_merges"]
    counts = run["task_counts"]
    status_summary = ", ".join(f"{status} {count}건" for status, count in counts.items()) or "0건"

    lines: list[str] = [
        f"# {date_str} 세션 종료 인수인계",
        "",
        f"> **작성일**: {date_str}",
        "> **작성자**: 세션 노트 자동 초안 (사람이 검토·보완한다)",
        f"> **Run**: `{run_id}`",
        f"> **생성**: `python3 scripts/session_notes.py --run {run_id}`",
        "",
        "---",
        "",
        "## 1. 목표",
        "",
        objective,
        "",
        f"- Run Task 현황: 전체 {data['tasks_total']}건 ({status_summary}), "
        f"미완료 {len(incomplete)}건",
        "",
        "---",
        "",
        "## 2. 결정과 이유",
        "",
        "| 결정 | 이유 | 근거 |",
        "| --- | --- | --- |",
        f"| {PLACEHOLDER} | {PLACEHOLDER} | {PLACEHOLDER} |",
        "",
        "---",
        "",
        "## 3. 실패한 시도",
        "",
        "| 사례 | 교훈 |",
        "| --- | --- |",
        f"| {PLACEHOLDER} | {PLACEHOLDER} |",
        "",
        "---",
        "",
        "## 4. 다음 할 일",
        "",
        f"### 미완료 Task ({len(incomplete)}건)",
        "",
    ]
    if incomplete:
        lines.extend(
            [
                "| Task | 이름 | 상태 | 선행 Task |",
                "| --- | --- | --- | --- |",
            ]
        )
        for task in incomplete:
            deps = ", ".join(task["deps"]) or "-"
            lines.append(
                f"| `{_cell(task['id'])}` | {_cell(task['title'])} | "
                f"{_cell(task['status'])} | {_cell(deps)} |"
            )
    else:
        lines.append("- (없음)")
    lines.extend(["", f"### 열린 워크트리 ({len(worktrees)}개)", ""])
    if worktrees:
        lines.extend(["| 브랜치 | 경로 |", "| --- | --- |"])
        for item in worktrees:
            branch = _cell(item["branch"]) if item["branch"] else "(분리 HEAD)"
            lines.append(f"| {branch} | `{_cell(item['path'])}` |")
    else:
        lines.append("- (없음)")
    lines.extend(
        [
            "",
            "---",
            "",
            f"## 부록: main 최근 병합 ({len(merges)}건)",
            "",
        ]
    )
    if merges:
        lines.extend(["| 병합 커밋 | 내용 |", "| --- | --- |"])
        for merge in merges:
            lines.append(f"| `{_cell(merge['sha'])}` | {_cell(merge['subject'])} |")
    else:
        lines.append("- (없음)")
    lines.append("")
    return "\n".join(lines)


def default_output_path(date_str: str) -> Path:
    return Path("docs") / "handoff" / f"handoff_{date_str.replace('-', '')}_notes_draft.md"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="세션 종료 NOTES 초안(목표·결정과 이유·실패한 시도·다음 할 일)을 만든다."
    )
    parser.add_argument(
        "--date",
        default=datetime.date.today().isoformat(),
        help="초안 작성일(YYYY-MM-DD). 기본값은 오늘",
    )
    parser.add_argument(
        "--run",
        default=None,
        help="Orca Run ID. 생략하면 orca orchestration run-current 로 찾는다",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="출력 경로. 기본값은 docs/handoff/handoff_<YYYYMMDD>_notes_draft.md",
    )
    parser.add_argument(
        "--merges",
        type=int,
        default=DEFAULT_MERGE_LIMIT,
        help=f"main 최근 병합 개수(기본 {DEFAULT_MERGE_LIMIT})",
    )
    parser.add_argument(
        "--orca-bin",
        default="orca",
        help="orca 실행 파일 경로. .py 이면 현재 파이썬으로 실행한다",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="수집 결과와 출력 경로를 JSON 으로 표준 출력에 찍는다",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    cwd = Path.cwd()
    try:
        data = collect_session_data(cwd, args.orca_bin, args.run, args.merges)
        notes = render_notes(data, args.date)
        out_path = Path(args.out).expanduser() if args.out else cwd / default_output_path(args.date)
        if not out_path.is_absolute():
            out_path = cwd / out_path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(notes, encoding="utf-8")
    except SessionNotesError as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 1
    if args.json:
        payload = {**data, "output_path": str(out_path), "notes": notes}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"NOTES 초안을 썼다: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
