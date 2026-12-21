"""주간 속도·품질 지표를 읽기 전용 입력에서 수집해 JSONL 원장에 기록합니다."""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import sqlite3
import subprocess  # nosec B404
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROW_SCHEMA = "FLOW_METRICS_ROW_1"
DEFAULT_DB = Path.home() / "Library/Application Support/orca/orchestration.db"
DEFAULT_LEDGER = Path("data/flow_metrics/ledger.jsonl")
GIT_EXECUTABLE = shutil.which("git")
_run_process = subprocess.run


def _date(value: str, *, end: bool = False) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    parsed = parsed.astimezone(UTC)
    if len(value) == 10 and end:
        parsed += timedelta(days=1) - timedelta(microseconds=1)
    return parsed


def _instant(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _in_window(value: str | None, start: datetime, end: datetime) -> bool:
    current = _instant(value)
    return current is not None and start <= current <= end


def _minutes(start: str | None, end: str | None) -> float | None:
    a, b = _instant(start), _instant(end)
    if a is None or b is None or b < a:
        return None
    return (b - a).total_seconds() / 60


def _stats(values: list[float]) -> dict[str, Any]:
    ordered = sorted(values)
    if not ordered:
        return {"count": 0, "median_minutes": None, "p75_minutes": None, "p90_minutes": None}

    def percentile(q: float) -> float:
        index = (len(ordered) - 1) * q
        low = math.floor(index)
        high = math.ceil(index)
        return ordered[low] + (ordered[high] - ordered[low]) * (index - low)

    return {
        "count": len(ordered),
        "median_minutes": statistics_median(ordered),
        "p75_minutes": percentile(0.75),
        "p90_minutes": percentile(0.90),
    }


def statistics_median(values: list[float]) -> float:
    size = len(values)
    middle = size // 2
    return values[middle] if size % 2 else (values[middle - 1] + values[middle]) / 2


def _read_db(
    db_path: Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, set[str]]]:
    uri = db_path.resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    try:
        tasks = [
            dict(row)
            for row in connection.execute(
                "select id, task_title, deps, created_at, completed_at from tasks"
            )
        ]
        dispatches = [
            dict(row)
            for row in connection.execute(
                "select task_id, dispatched_at, completed_at, status from dispatch_contexts"
            )
        ]
        worktrees: dict[str, set[str]] = {}
        try:
            rows = connection.execute(
                "select d.task_id, w.worktree_id from dispatch_contexts d "
                "join worker_dispatches w on w.dispatch_id = d.id "
                "where w.worktree_id is not null and w.worktree_id != ''"
            )
        except sqlite3.Error:
            rows = []
        for row in rows:
            worktree_name = str(row["worktree_id"]).rsplit("/", 1)[-1]
            if worktree_name:
                worktrees.setdefault(str(row["task_id"]), set()).add(worktree_name)
    finally:
        connection.close()
    return tasks, dispatches, worktrees


def _read_db_linkage(db_path: Path) -> dict[str, Any]:
    payloads: list[dict[str, str]] = []
    texts: dict[str, list[str]] = {}
    if not db_path.exists():
        return {"payloads": payloads, "task_texts": texts}
    uri = db_path.resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        try:
            rows = connection.execute(
                "select payload, body from messages where type='worker_done'"
            ).fetchall()
        except sqlite3.Error:
            try:
                rows = [
                    (row[0], None)
                    for row in connection.execute(
                        "select payload from messages where type='worker_done'"
                    ).fetchall()
                ]
            except sqlite3.Error:
                try:
                    rows = [
                        (row[0], None)
                        for row in connection.execute("select payload from messages").fetchall()
                    ]
                except sqlite3.Error:
                    rows = []
        for payload, body in rows:
            try:
                decoded = json.loads(payload or "{}")
            except (json.JSONDecodeError, TypeError):
                decoded = {}
            if not isinstance(decoded, dict):
                decoded = {}
            task_id = decoded.get("taskId") or decoded.get("task_id")
            if not task_id:
                continue
            task_key = str(task_id)
            if decoded.get("reportPath"):
                payloads.append(
                    {
                        "task_id": task_key,
                        "report_path": str(decoded.get("reportPath")),
                    }
                )
            if body:
                texts.setdefault(task_key, []).append(str(body))
        try:
            task_rows = connection.execute(
                "select id, result, spec, task_title from tasks"
            ).fetchall()
        except sqlite3.Error:
            try:
                task_rows = connection.execute("select id, result, spec from tasks").fetchall()
            except sqlite3.Error:
                try:
                    task_rows = connection.execute("select id, result from tasks").fetchall()
                except sqlite3.Error:
                    task_rows = []
        for row in task_rows:
            task_key = str(row[0])
            parts = [str(value) for value in row[1:] if value]
            if parts:
                texts.setdefault(task_key, []).extend(parts)
    finally:
        connection.close()
    return {"payloads": payloads, "task_texts": texts}


def _git(repo: Path, *args: str) -> str:
    if GIT_EXECUTABLE is None:
        raise FileNotFoundError("git 실행 파일을 찾지 못했습니다")
    return _run_process(
        [GIT_EXECUTABLE, "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout


def _git_data(repo: Path, start: datetime, end: datetime) -> dict[str, Any]:
    # git 은 날짜만 받으면 그날의 현재 시각으로 해석하므로 시각과 시간대까지 넘깁니다.
    after = start.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    before = end.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    merge_lines = _git(
        repo,
        "log",
        "--merges",
        "--first-parent",
        "main",
        f"--since={after}",
        f"--until={before}",
        "--format=%H%x1f%cI%x1f%P%x1f%s",
    ).splitlines()
    merges: list[dict[str, Any]] = []
    for line in merge_lines:
        parts = line.split("\x1f", 3)
        if len(parts) != 4:
            continue
        commit, merged_at, parents, subject = parts
        parent_ids = parents.split()
        if len(parent_ids) < 2:
            continue
        branch_at = _git(repo, "show", "-s", "--format=%cI", parent_ids[1]).strip()
        merges.append(
            {
                "commit": commit,
                "merged_at": merged_at,
                "branch_at": branch_at,
                "branch_commit": parent_ids[1],
                "subject": subject,
            }
        )

    followup_until = (end + timedelta(days=7)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    raw = _git(
        repo,
        "log",
        "--first-parent",
        "main",
        f"--since={after}",
        f"--until={followup_until}",
        "--format=%x1e%H%x1f%cI%x1f%s",
        "--name-only",
    )
    commits: list[dict[str, Any]] = []
    for block in raw.split("\x1e"):
        lines = [line for line in block.strip().splitlines() if line.strip()]
        if not lines:
            continue
        fields = lines[0].split("\x1f", 2)
        if len(fields) == 3:
            commits.append(
                {
                    "commit": fields[0],
                    "at": fields[1],
                    "subject": fields[2],
                    "files": set(lines[1:]),
                }
            )
    return {"merges": merges, "commits": commits}


def _ci_data(start: datetime, end: datetime) -> list[dict[str, Any]]:
    gh_executable = shutil.which("gh")
    if gh_executable is None:
        return []
    try:
        result = _run_process(
            [
                gh_executable,
                "run",
                "list",
                "--workflow",
                "ci.yml",
                "--branch",
                "main",
                "--limit",
                "1000",
                "--json",
                "conclusion,createdAt,status",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
    except OSError:
        return []
    if result.returncode:
        return []
    try:
        values = json.loads(result.stdout)
    except json.JSONDecodeError:
        return []
    return [
        item
        for item in values
        if isinstance(item, dict) and _in_window(item.get("createdAt"), start, end)
    ]


def _review_reports(path: Path, start: datetime, end: datetime) -> tuple[int, int]:
    total = failed = 0
    if not path.is_dir():
        return total, failed
    for report_path in path.glob("*review*.json"):
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(report, dict):
            continue
        timestamp = next(
            (
                report.get(key)
                for key in ("completed_at", "created_at", "timestamp")
                if report.get(key)
            ),
            None,
        )
        if timestamp and not _in_window(timestamp, start, end):
            continue
        verdict = report.get("effective_verdict", report.get("verdict"))
        if verdict is None:
            continue
        total += 1
        failed += str(verdict).lower() in {"fail", "failed", "반려", "blocked"}
    return total, failed


def _read_orca_report(report_path: Path) -> dict[str, Any] | None:
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return report if isinstance(report, dict) else None


def _index_report(
    report: dict[str, Any],
    task_id: str,
    source: str,
    branch_tasks: dict[str, set[str]],
    branch_sources: dict[str, set[str]],
    commit_tasks: dict[str, set[str]],
    commit_sources: dict[str, set[str]],
    commit_branch: dict[str, str],
) -> None:
    branch = report.get("branch")
    if branch:
        branch_tasks.setdefault(str(branch), set()).add(task_id)
        branch_sources.setdefault(str(branch), set()).add(source)
    commit = report.get("commit")
    if commit:
        commit_key = str(commit)
        commit_tasks.setdefault(commit_key, set()).add(task_id)
        commit_sources.setdefault(commit_key, set()).add(source)
        if branch and (source == "main" or commit_key not in commit_branch):
            commit_branch[commit_key] = str(branch)


def _capsule_links(repo: Path) -> dict[str, Any]:
    branch_tasks: dict[str, set[str]] = {}
    branch_sources: dict[str, set[str]] = {}
    commit_tasks: dict[str, set[str]] = {}
    commit_sources: dict[str, set[str]] = {}
    commit_branch: dict[str, str] = {}
    reflog_branch: dict[str, str] = {}
    roles: dict[str, str] = {}
    review_targets: dict[str, str] = {}

    def read_capsules(capsules_dir: Path, source: str) -> set[str]:
        local_tasks: set[str] = set()
        if not capsules_dir.is_dir():
            return local_tasks
        for capsule_path in sorted(capsules_dir.glob("*/capsule.yaml")):
            try:
                text = capsule_path.read_text(encoding="utf-8")
            except OSError:
                continue
            task_match = re.search(r'^task_id:\s*"?([^"\n]+)', text, re.M)
            task_id = task_match.group(1).strip() if task_match else capsule_path.parent.name
            role_match = re.search(r'^role:\s*"?([^"\n]+)', text, re.M)
            if role_match:
                roles.setdefault(task_id, role_match.group(1).strip())
            target_match = re.search(r'^review_target_task_id:\s*"?([^"\n]+)', text, re.M)
            if target_match:
                review_targets.setdefault(task_id, target_match.group(1).strip())
            branches = {
                match.group(1).rstrip(".,)")
                for match in re.finditer(r"브랜치\s+([A-Za-z0-9._/-]+)", text)
            }
            branches.update(
                match.group(1)
                for match in re.finditer(
                    r"^[A-Za-z0-9_-]*branch[A-Za-z0-9_-]*:\s*[\"']?([A-Za-z0-9._/-]+)",
                    text,
                    re.M,
                )
            )
            for branch in branches:
                branch_tasks.setdefault(branch, set()).add(task_id)
                branch_sources.setdefault(branch, set()).add(source)
            local_tasks.add(task_id)
        for report_path in sorted(capsules_dir.glob("*/worker_done.json")):
            report = _read_orca_report(report_path)
            if report is None:
                continue
            task_id = report.get("task_id") or report_path.parent.name
            local_tasks.add(str(task_id))
            _index_report(
                report,
                str(task_id),
                source,
                branch_tasks,
                branch_sources,
                commit_tasks,
                commit_sources,
                commit_branch,
            )
        return local_tasks

    def read_reports(reports_dir: Path, source: str) -> set[str]:
        local_tasks: set[str] = set()
        if not reports_dir.is_dir():
            return local_tasks
        for report_path in sorted(reports_dir.rglob("*.json")):
            report = _read_orca_report(report_path)
            if report is None:
                continue
            schema = report.get("schema")
            if schema not in (None, "ORCA_WORKER_DONE_V2"):
                continue
            task_id = report.get("task_id")
            if not task_id and report_path.name == "worker_done.json":
                task_id = report_path.parent.name
            if not task_id:
                continue
            local_tasks.add(str(task_id))
            _index_report(
                report,
                str(task_id),
                source,
                branch_tasks,
                branch_sources,
                commit_tasks,
                commit_sources,
                commit_branch,
            )
        return local_tasks

    read_capsules(repo / ".orca" / "capsules", "main")
    read_reports(repo / ".orca" / "reports", "main")
    evidence_dir = repo / ".orca" / "evidence"
    if evidence_dir.is_dir():
        for worktree in sorted(evidence_dir.glob("wt_*")):
            if not worktree.is_dir():
                continue
            local_tasks = read_reports(worktree / "reports", "main")
            local_tasks |= read_capsules(worktree / "capsules", "main")
            short_name = worktree.name.removeprefix("wt_")
            if local_tasks and short_name:
                branch_tasks.setdefault(short_name, set()).update(local_tasks)
                branch_sources.setdefault(short_name, set()).add("main")
    archives_root = repo / ".cache"
    if archives_root.is_dir():
        for archive_dir in sorted(archives_root.glob("worktree_archive_*")):
            if not archive_dir.is_dir():
                continue
            for worktree in sorted(archive_dir.iterdir()):
                if not worktree.is_dir():
                    continue
                orca_dir = worktree / ".orca"
                local_tasks = read_reports(orca_dir / "reports", "archive")
                local_tasks |= read_capsules(orca_dir / "capsules", "archive")
                if local_tasks:
                    branch_tasks.setdefault(worktree.name, set()).update(local_tasks)
                    branch_sources.setdefault(worktree.name, set()).add("archive")
    try:
        reflog = _git(repo, "reflog", "show", "main", "--format=%H%x1f%gs")
    except (OSError, subprocess.CalledProcessError):
        reflog = ""
    for line in reflog.splitlines():
        if "\x1f" not in line:
            continue
        commit, message = line.split("\x1f", 1)
        match = re.match(r"merge (.+?): ", message)
        if match:
            branch = match.group(1)
            reflog_branch[commit] = branch
            branch_tasks.setdefault(branch, set())
    return {
        "branch_tasks": branch_tasks,
        "branch_sources": branch_sources,
        "commit_tasks": commit_tasks,
        "commit_sources": commit_sources,
        "commit_branch": commit_branch,
        "reflog_branch": reflog_branch,
        "roles": roles,
        "review_targets": review_targets,
    }


def _task_deps(task: dict[str, Any]) -> list[str]:
    try:
        deps = json.loads(task.get("deps") or "[]")
    except (json.JSONDecodeError, TypeError):
        return []
    return deps if isinstance(deps, list) else []


def _branch_from_subject(subject: str) -> str | None:
    for pattern in (
        r"^merge\s+([^\s:]+):",
        r"^Merge (?:remote-tracking )?branch '([^']+)'",
    ):
        match = re.match(pattern, subject, re.I)
        if match:
            return match.group(1)
    return None


def _merge_wait_breakdown(
    *,
    repo: Path,
    merges: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    dispatches: list[dict[str, Any]],
    worktrees: dict[str, set[str]],
    links: dict[str, Any],
    merge_wait: list[float],
) -> dict[str, Any]:
    task_map = {task["id"]: task for task in tasks}
    dispatch_by_task: dict[str, list[dict[str, Any]]] = {}
    for dispatch in dispatches:
        dispatch_by_task.setdefault(dispatch["task_id"], []).append(dispatch)
    worktree_tasks: dict[str, set[str]] = {}
    for task_id, names in worktrees.items():
        for name in names:
            worktree_tasks.setdefault(name, set()).add(task_id)
    branch_tasks = {branch: set(ids) for branch, ids in links["branch_tasks"].items()}
    branch_sources = {
        branch: set(sources) for branch, sources in links.get("branch_sources", {}).items()
    }
    for branch in list(branch_tasks):
        short_name = branch.rsplit("/", 1)[-1]
        worktree_ids = worktree_tasks.get(short_name, set())
        if worktree_ids:
            branch_tasks[branch].update(worktree_ids)
            branch_sources.setdefault(branch, set()).add("main")
    roles = links["roles"]
    review_targets = links["review_targets"]
    commit_tasks = {commit: set(ids) for commit, ids in links.get("commit_tasks", {}).items()}
    commit_sources = {
        commit: set(sources) for commit, sources in links.get("commit_sources", {}).items()
    }
    if not commit_tasks:
        for commit, branch in links.get("commit_branch", {}).items():
            ids = links["branch_tasks"].get(branch, set())
            if ids:
                commit_tasks.setdefault(str(commit), set()).update(ids)
                commit_sources.setdefault(str(commit), set()).add("main")

    def is_review(task_id: str, task: dict[str, Any]) -> bool:
        role = roles.get(task_id)
        if role:
            return role == "reviewer"
        if task_id in review_targets:
            return True
        title = str(task.get("task_title") or "").lower()
        return any(word in title for word in ("review", "\ub9ac\ubdf0"))

    ordered_merges = sorted(
        merges, key=lambda item: _instant(item.get("merged_at")) or datetime.min.replace(tzinfo=UTC)
    )
    merge_branch_commits = {
        str(merge.get("branch_commit") or "").strip()
        for merge in ordered_merges
        if str(merge.get("branch_commit") or "").strip()
    }
    targets_by_prefix7: dict[str, set[str]] = {}
    for target in merge_branch_commits:
        targets_by_prefix7.setdefault(target[:7], set()).add(target)

    def commit_matches(read_value: object, target: str) -> bool:
        value = str(read_value or "").strip()
        if not value or not target:
            return False
        if value == target:
            return True
        if len(value) >= 7 and target.startswith(value):
            return sum(1 for candidate in merge_branch_commits if candidate.startswith(value)) <= 1
        if len(target) >= 7:
            return value.startswith(target)
        return False

    token_pattern = re.compile(r"(?<![0-9a-fA-F])[0-9a-f]{7,40}(?![0-9a-fA-F])")
    db_links = links.get("db_links") or {}
    db_text_tasks: dict[str, set[str]] = {}
    for task_id, texts in (db_links.get("task_texts") or {}).items():
        for text in texts:
            for token in token_pattern.findall(str(text or "")):
                if not any(character.isdigit() for character in token):
                    continue
                for target in targets_by_prefix7.get(token[:7], set()):
                    if commit_matches(token, target):
                        db_text_tasks.setdefault(target, set()).add(str(task_id))

    report_cache: dict[str, Any] = {}

    def resolve_db_report(report_path: str) -> Any:
        if report_path in report_cache:
            return report_cache[report_path]
        path = Path(report_path)
        candidates: list[Path] = []
        if path.is_absolute():
            candidates.append(path)
        else:
            candidates.append(repo / path)
            evidence_dir = repo / ".orca" / "evidence"
            if evidence_dir.is_dir():
                candidates.extend(worktree / path for worktree in sorted(evidence_dir.glob("wt_*")))
            archives_root = repo / ".cache"
            if archives_root.is_dir():
                for archive_dir in sorted(archives_root.glob("worktree_archive_*")):
                    if archive_dir.is_dir():
                        candidates.extend(
                            worktree / path
                            for worktree in sorted(archive_dir.iterdir())
                            if worktree.is_dir()
                        )
        result = None
        for candidate in candidates:
            if candidate.is_file():
                result = _read_orca_report(candidate)
                if result is not None:
                    break
        report_cache[report_path] = result
        return result

    db_payload_tasks: dict[str, set[str]] = {}
    db_payload_branch_tasks: dict[str, set[str]] = {}
    for payload in db_links.get("payloads") or []:
        if not isinstance(payload, dict):
            continue
        task_key = str(payload.get("task_id") or "")
        report_path = str(payload.get("report_path") or "")
        if not task_key or not report_path:
            continue
        report = resolve_db_report(report_path)
        if not isinstance(report, dict):
            continue
        commit = report.get("commit")
        if commit:
            for target in targets_by_prefix7.get(str(commit)[:7], set()):
                if commit_matches(commit, target):
                    db_payload_tasks.setdefault(target, set()).add(task_key)
        branch = report.get("branch")
        if branch:
            db_payload_branch_tasks.setdefault(str(branch), set()).add(task_key)

    def pick_builder(
        candidate_ids: set[str], merge: dict[str, Any], merge_time: datetime | None
    ) -> str | None:
        if merge_time is None:
            return None
        eligible = [
            task_id
            for task_id in candidate_ids
            if task_id in task_map
            and not is_review(task_id, task_map[task_id])
            and _instant(task_map[task_id].get("completed_at")) is not None
            and (_instant(task_map[task_id].get("completed_at")) or merge_time)
            <= merge_time + timedelta(minutes=1)
        ]
        if not eligible:
            return None
        branch_at_instant = _instant(merge.get("branch_at"))
        if branch_at_instant is not None:
            after = [
                task_id
                for task_id in eligible
                if (_instant(task_map[task_id].get("completed_at")) or branch_at_instant)
                >= branch_at_instant
            ]
            if after:
                return min(
                    after,
                    key=lambda task_id: (
                        _instant(task_map[task_id].get("completed_at")) or branch_at_instant
                    ),
                )
            return max(
                eligible,
                key=lambda task_id: (
                    _instant(task_map[task_id].get("completed_at")) or branch_at_instant
                ),
            )
        return max(
            eligible,
            key=lambda task_id: (
                _instant(task_map[task_id].get("completed_at")) or datetime.min.replace(tzinfo=UTC)
            ),
        )

    branch_refs: dict[str, list[str]] = {}
    try:
        refs_text = _git(
            repo, "for-each-ref", "--format=%(objectname)%x1f%(refname:short)", "refs/heads"
        )
    except (OSError, subprocess.CalledProcessError):
        refs_text = ""
    for line in refs_text.splitlines():
        if "\x1f" in line:
            ref_commit, ref_name = line.split("\x1f", 1)
            branch_refs.setdefault(ref_commit, []).append(ref_name)

    def merge_branch_candidates(merge: dict[str, Any]) -> list[str]:
        values: list[str | None] = [
            links["commit_branch"].get(str(merge.get("branch_commit") or "")),
            links["reflog_branch"].get(str(merge.get("commit") or "")),
            _branch_from_subject(str(merge.get("subject") or "")),
            *branch_refs.get(str(merge.get("branch_commit") or ""), []),
        ]
        branches: list[str] = []
        for value in values:
            if value and str(value) not in branches:
                branches.append(str(value))
        return branches

    def commit_link(
        merge: dict[str, Any], merge_time: datetime | None
    ) -> tuple[str | None, str | None]:
        target = str(merge.get("branch_commit") or "").strip()
        if not target:
            return None, None
        matched_commits: list[str] = []
        for commit in commit_tasks:
            if commit == target or (len(commit) >= 7 and target.startswith(commit)):
                if (
                    len(commit) < len(target)
                    and sum(1 for candidate in merge_branch_commits if candidate.startswith(commit))
                    > 1
                ):
                    continue
                matched_commits.append(commit)
            elif len(target) >= 7 and commit.startswith(target):
                matched_commits.append(commit)
        candidate_ids = {
            task_id for commit in matched_commits for task_id in commit_tasks.get(commit, set())
        }
        builder = pick_builder(candidate_ids, merge, merge_time)
        if builder is None:
            return None, None
        builder_sources: set[str] = set()
        for commit in matched_commits:
            if builder in commit_tasks.get(commit, set()):
                builder_sources.update(commit_sources.get(commit, {"main"}))
        method = "sha" if "main" in builder_sources or not builder_sources else "archive"
        return builder, method

    def branch_link(
        merge: dict[str, Any], merge_time: datetime | None, branches: list[str]
    ) -> tuple[str | None, str | None]:
        for branch in branches:
            short_name = branch.rsplit("/", 1)[-1]
            ids = branch_tasks.get(branch, set()) | branch_tasks.get(short_name, set())
            builder = pick_builder(ids, merge, merge_time)
            if builder is None:
                continue
            sources: set[str] = set()
            if builder in branch_tasks.get(branch, set()):
                sources.update(branch_sources.get(branch, set()))
            if builder in branch_tasks.get(short_name, set()):
                sources.update(branch_sources.get(short_name, set()))
            method = "archive" if sources and "main" not in sources else "subject"
            return builder, method
        return None, None

    def db_link(
        merge: dict[str, Any], merge_time: datetime | None, branches: list[str]
    ) -> str | None:
        target = str(merge.get("branch_commit") or "").strip()
        candidate_ids = set(db_text_tasks.get(target, set()))
        candidate_ids.update(db_payload_tasks.get(target, set()))
        builder = pick_builder(candidate_ids, merge, merge_time)
        if builder is not None:
            return builder
        branch_ids: set[str] = set()
        for branch in branches:
            branch_ids.update(db_payload_branch_tasks.get(branch, set()))
            branch_ids.update(db_payload_branch_tasks.get(branch.rsplit("/", 1)[-1], set()))
        return pick_builder(branch_ids, merge, merge_time)

    previous_merge_at: str | None = None
    if ordered_merges:
        try:
            previous_merge_at = _git(
                repo,
                "log",
                "--merges",
                "--first-parent",
                "-1",
                "--format=%cI",
                f"{ordered_merges[0]['commit']}^1",
            ).strip()
        except (OSError, subprocess.CalledProcessError):
            previous_merge_at = None

    values: dict[str, list[float]] = {
        "branch_last_commit_to_builder_done": [],
        "builder_done_to_review_dispatch": [],
        "review_dispatch_to_review_done": [],
        "last_done_to_main_merge": [],
        "previous_merge_gap": [],
    }
    linkage_methods = dict.fromkeys(("sha", "subject", "archive", "db", "unlinked"), 0)
    linked = reviewed = unreviewed = 0
    for merge in ordered_merges:
        merge_time = _instant(merge.get("merged_at"))
        branches = merge_branch_candidates(merge)
        builder, method = commit_link(merge, merge_time)
        if builder is None:
            builder, method = branch_link(merge, merge_time, branches)
        if builder is None:
            builder = db_link(merge, merge_time, branches)
            if builder is not None:
                method = "db"
        if builder is not None and method:
            linkage_methods[method] += 1
        else:
            linkage_methods["unlinked"] += 1
        gap = previous_merge_at
        if builder and merge_time is not None:
            linked += 1
            builder_done = task_map[builder].get("completed_at")
            stage_a = _minutes(merge.get("branch_at"), builder_done)
            if stage_a is not None:
                values["branch_last_commit_to_builder_done"].append(stage_a)
            review_ids = {
                review_id for review_id, target in review_targets.items() if target == builder
            }
            for task in tasks:
                if builder in _task_deps(task) and is_review(task["id"], task):
                    review_ids.add(task["id"])
            review_dispatches = [
                dispatch
                for review_id in review_ids
                for dispatch in dispatch_by_task.get(review_id, [])
                if _instant(dispatch.get("dispatched_at")) is not None
                and (_instant(dispatch.get("dispatched_at")) or merge_time)
                >= (_instant(builder_done) or merge_time) - timedelta(seconds=1)
                and (_instant(dispatch.get("dispatched_at")) or merge_time) <= merge_time
            ]
            last_done = builder_done
            if review_dispatches:
                reviewed += 1
                first_review = min(
                    review_dispatches,
                    key=lambda dispatch: (
                        _instant(dispatch.get("dispatched_at")) or datetime.min.replace(tzinfo=UTC)
                    ),
                )
                review_dispatch_at = first_review.get("dispatched_at")
                stage_b = _minutes(builder_done, review_dispatch_at)
                if stage_b is not None:
                    values["builder_done_to_review_dispatch"].append(stage_b)
                completed = [
                    dispatch.get("completed_at")
                    for dispatch in review_dispatches
                    if _instant(dispatch.get("completed_at")) is not None
                ]
                review_done_at = (
                    max(
                        completed,
                        key=lambda value: _instant(value) or datetime.min.replace(tzinfo=UTC),
                    )
                    if completed
                    else None
                )
                stage_c = _minutes(review_dispatch_at, review_done_at)
                if stage_c is not None:
                    values["review_dispatch_to_review_done"].append(stage_c)
                last_done = review_done_at
            else:
                unreviewed += 1
            stage_d = _minutes(last_done, merge.get("merged_at"))
            if stage_d is not None:
                values["last_done_to_main_merge"].append(stage_d)
            if gap:
                stage_e = _minutes(gap, merge.get("merged_at"))
                if stage_e is not None:
                    values["previous_merge_gap"].append(stage_e)
        previous_merge_at = merge.get("merged_at")

    baseline_median = statistics_median(sorted(merge_wait)) if merge_wait else None

    def stage_stats(stage_values: list[float]) -> dict[str, Any]:
        stats = _stats(stage_values)
        median = stats["median_minutes"]
        stats["share_of_total_median"] = (
            median / baseline_median
            if median is not None and baseline_median not in (None, 0)
            else None
        )
        return stats

    return {
        "linked_merges": linked,
        "unlinked_merges": len(ordered_merges) - linked,
        "reviewed_merges": reviewed,
        "unreviewed_merges": unreviewed,
        "baseline_median_minutes": baseline_median,
        "linkage_methods": linkage_methods,
        "linkage_counts": dict(linkage_methods),
        "stages": {name: stage_stats(stage_values) for name, stage_values in values.items()},
    }


def collect_metrics(
    *, db_path: Path, repo: Path, reports_dir: Path, since: str, until: str, now: str | None = None
) -> dict[str, Any]:
    start, end = _date(since), _date(until, end=True)
    current = _instant(now) if now else datetime.now(UTC)
    tasks, dispatches, worktrees = _read_db(db_path)
    in_scope_tasks = [task for task in tasks if _in_window(task.get("created_at"), start, end)]
    task_map = {task["id"]: task for task in tasks}
    dispatch_by_task: dict[str, list[dict[str, Any]]] = {}
    for dispatch in dispatches:
        if _in_window(dispatch.get("dispatched_at"), start, end):
            dispatch_by_task.setdefault(dispatch["task_id"], []).append(dispatch)

    judges, normal = [], []
    for task in in_scope_tasks:
        title = str(task.get("task_title") or "")
        if any(token in title.lower() for token in ("judge-vote", "judge vote", "판정 투표")):
            judges.append(task)
        else:
            normal.append(task)
    review_tasks = [
        task
        for task in normal
        if any(word in str(task.get("task_title") or "").lower() for word in ("review", "리뷰"))
    ]
    builder_tasks = [task for task in normal if task not in review_tasks]

    builder_durations: list[float] = []
    for task in builder_tasks:
        for dispatch in dispatch_by_task.get(task["id"], []):
            value = _minutes(dispatch.get("dispatched_at"), dispatch.get("completed_at"))
            if value is not None:
                builder_durations.append(value)

    review_durations: list[float] = []
    wait_durations: list[float] = []
    for review in review_tasks:
        for dispatch in dispatch_by_task.get(review["id"], []):
            value = _minutes(dispatch.get("dispatched_at"), dispatch.get("completed_at"))
            if value is not None:
                review_durations.append(value)
            try:
                deps = json.loads(review.get("deps") or "[]")
            except (json.JSONDecodeError, TypeError):
                deps = []
            for dependency in deps if isinstance(deps, list) else []:
                builder = task_map.get(dependency)
                if builder and builder not in review_tasks:
                    wait = _minutes(builder.get("completed_at"), dispatch.get("dispatched_at"))
                    if wait is not None:
                        wait_durations.append(wait)

    rework_count = sum(
        len(dispatch_by_task.get(task["id"], [])) >= 2
        or any(
            word in str(task.get("task_title") or "").lower()
            for word in ("rework", "redo", "재작업")
        )
        for task in normal
    )
    git_data = _git_data(repo, start, end)
    merges = git_data["merges"]
    merge_wait = [
        value
        for merge in merges
        if (value := _minutes(merge["branch_at"], merge["merged_at"])) is not None
    ]
    commits = git_data["commits"]
    revert_count = sum(
        "revert" in commit["subject"].lower() and _in_window(commit["at"], start, end)
        for commit in commits
    )
    fixed_merges = 0
    for merge in merges:
        merge_time = _instant(merge["merged_at"])
        if merge_time is None:
            continue
        merge_files = set(
            _git(
                repo, "diff-tree", "--no-commit-id", "--name-only", "-r", merge["commit"]
            ).splitlines()
        )
        if any(
            commit["subject"].lower().startswith("fix:")
            and merge_time
            < (_instant(commit["at"]) or merge_time)
            <= merge_time + timedelta(days=7)
            and merge_files.intersection(commit["files"])
            for commit in commits
        ):
            fixed_merges += 1

    report_total, report_failed = _review_reports(reports_dir, start, end)
    capsule_links = _capsule_links(repo)
    capsule_links["db_links"] = _read_db_linkage(db_path)
    breakdown = _merge_wait_breakdown(
        repo=repo,
        merges=merges,
        tasks=tasks,
        dispatches=dispatches,
        worktrees=worktrees,
        links=capsule_links,
        merge_wait=merge_wait,
    )
    ci_runs = _ci_data(start, end)
    completed_ci = [
        run for run in ci_runs if run.get("status") == "completed" and run.get("conclusion")
    ]
    all_success_runs = [
        run
        for run in ci_runs
        if run.get("status") == "completed"
        and run.get("conclusion") == "success"
        and _instant(run.get("createdAt"))
    ]
    last_success = max((_instant(run.get("createdAt")) for run in all_success_runs), default=None)

    return {
        "schema": ROW_SCHEMA,
        "period": {"since": since, "until": until},
        "speed": {
            "builder_dispatch_to_complete": _stats(builder_durations),
            "builder_complete_to_review_dispatch": _stats(wait_durations),
            "review_dispatch_to_complete": _stats(review_durations),
            "branch_last_commit_to_main_merge": _stats(merge_wait),
            "merge_wait_breakdown": breakdown,
            "weekly_main_merges": len(merges),
        },
        "quality": {
            "rework_rate": {
                "count": rework_count,
                "total": len(normal),
                "rate": rework_count / len(normal) if normal else None,
            },
            "review_fail_rate": {
                "count": report_failed,
                "total": report_total,
                "rate": report_failed / report_total if report_total else None,
            },
            "main_ci_green_rate": {
                "count": sum(run.get("conclusion") == "success" for run in completed_ci),
                "total": len(completed_ci),
                "rate": (
                    sum(run.get("conclusion") == "success" for run in completed_ci)
                    / len(completed_ci)
                    if completed_ci
                    else None
                ),
                "elapsed_minutes_since_last_success": (
                    (current - last_success).total_seconds() / 60 if last_success else None
                ),
            },
            "revert_commits": revert_count,
            "merges_with_same_file_fix_within_7d": {
                "count": fixed_merges,
                "total": len(merges),
                "rate": fixed_merges / len(merges) if merges else None,
            },
            "judge_vote_tasks": {
                "count": len(judges),
                "speed": _stats(
                    [
                        value
                        for task in judges
                        for dispatch in dispatch_by_task.get(task["id"], [])
                        if (
                            value := _minutes(
                                dispatch.get("dispatched_at"), dispatch.get("completed_at")
                            )
                        )
                        is not None
                    ]
                ),
            },
        },
        "sources": {
            "orca_db": str(db_path),
            "main_branch": "main",
            "ci_workflow": "ci.yml",
            "review_reports_dir": str(reports_dir),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="주간 속도·품질 지표 원장 수집")
    parser.add_argument("--since", help="집계 시작일(UTC, YYYY-MM-DD); 생략하면 최근 7일")
    parser.add_argument("--until", help="집계 종료일(UTC, YYYY-MM-DD); 생략하면 오늘")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--reports-dir", type=Path, default=Path(".orca/reports"))
    parser.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if bool(args.since) != bool(args.until):
        parser.error("--since와 --until은 함께 지정해야 합니다")
    end = datetime.now(UTC).date()
    until = args.until or end.isoformat()
    since = args.since or (end - timedelta(days=7)).isoformat()
    try:
        row = collect_metrics(
            db_path=args.db, repo=args.repo, reports_dir=args.reports_dir, since=since, until=until
        )
    except (OSError, sqlite3.Error, subprocess.CalledProcessError, ValueError) as exc:
        print(f"수집 실패: {exc}", file=sys.stderr)
        return 2
    encoded = json.dumps(row, ensure_ascii=False, separators=(",", ":"))
    print(encoded)
    if not args.dry_run:
        args.ledger.parent.mkdir(parents=True, exist_ok=True)
        with args.ledger.open("a", encoding="utf-8") as ledger:
            ledger.write(encoded + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
