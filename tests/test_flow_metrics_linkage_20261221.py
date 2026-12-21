import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GIT_EXECUTABLE = shutil.which("git")
_run_process = subprocess.run


def _run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
    kwargs.setdefault("encoding", "utf-8")
    return _run_process(command, **kwargs)


def _git(repo: Path, *args: str, when: str | None = None) -> str:
    assert GIT_EXECUTABLE is not None
    env = dict(os.environ)
    if when:
        env["GIT_AUTHOR_DATE"] = when
        env["GIT_COMMITTER_DATE"] = when
    result = _run(
        [GIT_EXECUTABLE, "-C", str(repo), *args], check=True, capture_output=True, env=env
    )
    return result.stdout.strip()


def _commit(repo: Path, filename: str, when: str, message: str) -> None:
    (repo / filename).write_text(filename, encoding="utf-8")
    _git(repo, "add", filename)
    _git(repo, "commit", "-m", message, when=when)


def _git_repo(path: Path) -> None:
    assert GIT_EXECUTABLE is not None
    _run(
        [GIT_EXECUTABLE, "init", "--initial-branch=main", str(path)],
        check=True,
        capture_output=True,
    )
    _run([GIT_EXECUTABLE, "-C", str(path), "config", "user.name", "Metrics Test"], check=True)
    _run(
        [GIT_EXECUTABLE, "-C", str(path), "config", "user.email", "metrics@example.test"],
        check=True,
    )
    _commit(path, "base.txt", "2026-10-01T09:00:00+00:00", "chore: 기준 커밋")


def _merge_branch(repo: Path, branch: str, filename: str, commit_when: str, merge_when: str) -> str:
    main_time = commit_when.replace("09:00", "08:50")
    _git(repo, "checkout", "main")
    _commit(repo, f"main-{filename}", main_time, f"chore: {filename} 기준 갱신")
    _git(repo, "checkout", "-b", branch)
    _commit(repo, filename, commit_when, f"feat: {filename} 구현")
    branch_commit = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "main")
    _git(repo, "merge", "--no-ff", "-m", f"merge: {filename} 병합", branch, when=merge_when)
    return branch_commit


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _write_capsule(repo: Path, task_id: str, body: str) -> None:
    capsule = repo / ".orca" / "capsules" / task_id / "capsule.yaml"
    capsule.parent.mkdir(parents=True, exist_ok=True)
    capsule.write_text(body, encoding="utf-8")


def _run_metrics(db: Path, repo: Path, tmp_path: Path) -> dict[str, object]:
    result = _run(
        [
            sys.executable,
            str(ROOT / "scripts/flow_metrics.py"),
            "--db",
            str(db),
            "--repo",
            str(repo),
            "--reports-dir",
            str(tmp_path / "reports"),
            "--ledger",
            str(tmp_path / "ledger.jsonl"),
            "--since",
            "2026-10-20",
            "--until",
            "2026-10-28",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.splitlines()[-1])


def test_linkage_methods_count_sha_subject_archive_db_and_unlinked(tmp_path):
    db = tmp_path / "orca.db"
    connection = sqlite3.connect(db)
    connection.executescript(
        """
        create table tasks(
            id text, task_title text, deps text, created_at text, completed_at text,
            result text, spec text
        );
        create table dispatch_contexts(
            id text, task_id text, dispatched_at text, completed_at text, status text
        );
        create table worker_dispatches(dispatch_id text, worktree_id text);
        create table messages(id text, type text, subject text, body text, payload text);
        """
    )
    task_rows = [
        ("task_sha", "SHA 연결", "2026-10-20T08:55:00Z", "2026-10-20T09:10:00Z", ""),
        ("task_arch", "보관 커밋 연결", "2026-10-21T08:55:00Z", "2026-10-21T09:10:00Z", ""),
        ("task_arch_b", "보관 브랜치 연결", "2026-10-22T08:55:00Z", "2026-10-22T09:10:00Z", ""),
        ("task_db", "DB 보고 연결", "2026-10-23T08:55:00Z", "2026-10-23T09:10:00Z", ""),
        ("task_dbtext", "DB 본문 연결", "2026-10-24T08:55:00Z", "2026-10-24T09:10:00Z", ""),
        ("task_subj", "제목 브랜치 연결", "2026-10-25T08:55:00Z", "2026-10-25T09:10:00Z", ""),
    ]
    connection.executemany("insert into tasks values (?, ?, '[]', ?, ?, ?, '')", task_rows)
    repo = tmp_path / "repo"
    repo.mkdir()
    _git_repo(repo)

    sha_commit = _merge_branch(
        repo,
        "kwanbum217/sha-one",
        "sha.txt",
        "2026-10-20T09:00:00+00:00",
        "2026-10-20T09:37:00+00:00",
    )
    _write_json(
        repo / ".orca" / "reports" / "sha_one.json",
        {"schema": "ORCA_WORKER_DONE_V2", "task_id": "task_sha", "commit": sha_commit[:8]},
    )

    arch_commit = _merge_branch(
        repo,
        "kwanbum217/arch-one",
        "arch.txt",
        "2026-10-21T09:00:00+00:00",
        "2026-10-21T09:37:00+00:00",
    )
    archive_root = repo / ".cache" / "worktree_archive_20261220"
    _write_json(
        archive_root / "arch-one" / ".orca" / "capsules" / "task_arch" / "worker_done.json",
        {"schema": "ORCA_WORKER_DONE_V2", "task_id": "task_arch", "commit": arch_commit},
    )

    _merge_branch(
        repo,
        "kwanbum217/arch-two",
        "arch2.txt",
        "2026-10-22T09:00:00+00:00",
        "2026-10-22T09:37:00+00:00",
    )
    arch_two_capsule = (
        archive_root / "arch-two" / ".orca" / "capsules" / "task_arch_b" / "capsule.yaml"
    )
    arch_two_capsule.parent.mkdir(parents=True, exist_ok=True)
    arch_two_capsule.write_text(
        'task_id: "task_arch_b"\nrole: "builder"\nobjective: >\n'
        "  브랜치 kwanbum217/arch-two 를 구현한다.\n",
        encoding="utf-8",
    )

    db_commit = _merge_branch(
        repo,
        "kwanbum217/db-one",
        "db.txt",
        "2026-10-23T09:00:00+00:00",
        "2026-10-23T09:37:00+00:00",
    )
    _write_json(repo / ".orca" / "reports" / "db_only.json", {"commit": db_commit})
    connection.execute(
        "insert into messages values (?, 'worker_done', '', '', ?)",
        (
            "msg_db",
            json.dumps(
                {"taskId": "task_db", "reportPath": ".orca/reports/db_only.json"},
                ensure_ascii=False,
            ),
        ),
    )
    connection.execute(
        "insert into messages values (?, 'worker_done', '', '', ?)",
        (
            "msg_dbtext",
            json.dumps({"taskId": "task_dbtext"}, ensure_ascii=False),
        ),
    )

    db_text_commit = _merge_branch(
        repo,
        "kwanbum217/db-text",
        "dbtext.txt",
        "2026-10-24T09:00:00+00:00",
        "2026-10-24T09:37:00+00:00",
    )
    connection.execute(
        "update tasks set result=? where id='task_dbtext'",
        (f"커밋 {db_text_commit[:8]} 로 완료했습니다.",),
    )

    _merge_branch(
        repo,
        "kwanbum217/subj-one",
        "subj.txt",
        "2026-10-25T09:00:00+00:00",
        "2026-10-25T09:37:00+00:00",
    )
    _write_capsule(
        repo,
        "task_subj",
        'task_id: "task_subj"\nrole: "builder"\nobjective: >\n'
        "  브랜치 kwanbum217/subj-one 을 구현한다.\n",
    )

    _merge_branch(
        repo,
        "kwanbum217/ghost",
        "ghost.txt",
        "2026-10-26T09:00:00+00:00",
        "2026-10-26T09:37:00+00:00",
    )
    connection.commit()
    connection.close()

    row = _run_metrics(db, repo, tmp_path)
    breakdown = row["speed"]["merge_wait_breakdown"]
    assert breakdown["linked_merges"] == 6, breakdown["linkage_methods"]
    assert breakdown["unlinked_merges"] == 1
    assert breakdown["linkage_methods"] == {
        "sha": 1,
        "subject": 1,
        "archive": 2,
        "db": 2,
        "unlinked": 1,
    }
    assert breakdown["linkage_counts"] == breakdown["linkage_methods"]


def test_rework_reports_and_reviewers_do_not_steal_builder_link(tmp_path):
    db = tmp_path / "orca.db"
    connection = sqlite3.connect(db)
    connection.executescript(
        """
        create table tasks(
            id text, task_title text, deps text, created_at text, completed_at text
        );
        create table dispatch_contexts(
            id text, task_id text, dispatched_at text, completed_at text, status text
        );
        create table worker_dispatches(dispatch_id text, worktree_id text);
        insert into tasks values (
            'task_builder', '기능 구현', '[]',
            '2026-10-20T08:55:00Z', '2026-10-20T09:08:00Z'
        );
        insert into tasks values (
            'task_rework', '후속 구현', '[]',
            '2026-10-20T09:09:00Z', '2026-10-20T09:20:00Z'
        );
        insert into tasks values (
            'task_rev', 'REVCODE', '["task_builder"]',
            '2026-10-20T09:09:00Z', '2026-10-20T09:15:00Z'
        );
        """
    )
    connection.commit()
    connection.close()

    repo = tmp_path / "repo"
    repo.mkdir()
    _git_repo(repo)
    branch_commit = _merge_branch(
        repo,
        "kwanbum217/rework",
        "rework.txt",
        "2026-10-20T09:00:00+00:00",
        "2026-10-20T09:37:00+00:00",
    )
    for index, task_id in enumerate(("task_rev", "task_builder", "task_rework")):
        _write_json(
            repo / ".orca" / "reports" / f"report_{index}.json",
            {"schema": "ORCA_WORKER_DONE_V2", "task_id": task_id, "commit": branch_commit},
        )
    _write_capsule(repo, "task_builder", 'task_id: "task_builder"\nrole: "builder"\n')
    _write_capsule(
        repo,
        "task_rework",
        'task_id: "task_rework"\nrole: "builder"\n',
    )
    _write_capsule(repo, "task_rev", 'task_id: "task_rev"\nrole: "reviewer"\n')

    row = _run_metrics(db, repo, tmp_path)
    breakdown = row["speed"]["merge_wait_breakdown"]
    assert breakdown["linked_merges"] == 1
    assert breakdown["linkage_methods"]["sha"] == 1
    stage_a = breakdown["stages"]["branch_last_commit_to_builder_done"]
    assert stage_a["count"] == 1
    assert stage_a["median_minutes"] == pytest.approx(8.0)
