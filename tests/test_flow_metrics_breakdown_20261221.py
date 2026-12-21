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


def _git(repo: Path, *args: str, when: str | None = None) -> None:
    assert GIT_EXECUTABLE is not None
    env = dict(os.environ)
    if when:
        env["GIT_AUTHOR_DATE"] = when
        env["GIT_COMMITTER_DATE"] = when
    _run([GIT_EXECUTABLE, "-C", str(repo), *args], check=True, capture_output=True, env=env)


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


def _merge_branch(repo: Path, branch: str, when: str) -> None:
    _git(repo, "merge", "--no-ff", branch, when=when)


def _write_capsule(repo: Path, task_id: str, body: str) -> None:
    capsule = repo / ".orca" / "capsules" / task_id / "capsule.yaml"
    capsule.parent.mkdir(parents=True, exist_ok=True)
    capsule.write_text(body, encoding="utf-8")


def test_merge_wait_breakdown_stages_from_synthetic_orca_data(tmp_path):
    db = tmp_path / "orca.db"
    connection = sqlite3.connect(db)
    connection.executescript(
        """
        create table tasks(id text, task_title text, deps text, created_at text, completed_at text);
        create table dispatch_contexts(
            id text, task_id text, dispatched_at text, completed_at text, status text
        );
        create table worker_dispatches(dispatch_id text, worktree_id text);
        insert into tasks values (
            'task_build', '기능 구현', '[]',
            '2026-10-20 08:55:00', '2026-10-20T09:10:00Z'
        );
        insert into tasks values (
            'task_review', 'Review 기능 구현', '["task_build"]',
            '2026-10-20 09:10:00', '2026-10-20T09:17:00Z'
        );
        insert into tasks values (
            'task_solo', '단독 작업', '[]',
            '2026-10-21 08:55:00', '2026-10-21T09:07:00Z'
        );
        insert into dispatch_contexts values (
            'ctx_build', 'task_build', '2026-10-20 08:55:00', '2026-10-20T09:10:00Z', 'completed'
        );
        insert into dispatch_contexts values (
            'ctx_review', 'task_review', '2026-10-20 09:12:00', '2026-10-20T09:17:00Z', 'completed'
        );
        insert into dispatch_contexts values (
            'ctx_solo', 'task_solo', '2026-10-21 08:55:00', '2026-10-21T09:07:00Z', 'completed'
        );
        insert into worker_dispatches values ('ctx_build', 'repo-1::/tmp/wt/demo');
        insert into worker_dispatches values ('ctx_review', 'repo-1::/tmp/wt/demo');
        insert into worker_dispatches values ('ctx_solo', 'repo-1::/tmp/wt/solo');
        """
    )
    connection.commit()
    connection.close()

    repo = tmp_path / "repo"
    repo.mkdir()
    _git_repo(repo)

    _git(repo, "checkout", "-b", "kwanbum217/pre")
    _commit(repo, "pre.txt", "2026-10-19T08:00:00+00:00", "feat: 기준 병합")
    _git(repo, "checkout", "main")
    _commit(repo, "main-pre.txt", "2026-10-19T08:30:00+00:00", "chore: 기준 갱신")
    _merge_branch(repo, "kwanbum217/pre", "2026-10-19T09:37:00+00:00")

    _git(repo, "checkout", "-b", "kwanbum217/demo")
    _commit(repo, "demo.txt", "2026-10-20T09:00:00+00:00", "feat: 데모 구현")
    _git(repo, "checkout", "main")
    _commit(repo, "main-demo.txt", "2026-10-20T08:50:00+00:00", "chore: 데모 기준 갱신")
    _merge_branch(repo, "kwanbum217/demo", "2026-10-20T09:37:00+00:00")

    _git(repo, "checkout", "-b", "kwanbum217/solo")
    _commit(repo, "solo.txt", "2026-10-21T09:00:00+00:00", "feat: 단독 구현")
    _git(repo, "checkout", "main")
    _commit(repo, "main-solo.txt", "2026-10-21T08:50:00+00:00", "chore: 단독 기준 갱신")
    _merge_branch(repo, "kwanbum217/solo", "2026-10-21T09:37:00+00:00")

    _git(repo, "checkout", "-b", "kwanbum217/ghost")
    _commit(repo, "ghost.txt", "2026-10-22T09:00:00+00:00", "feat: 연결 없는 구현")
    _git(repo, "checkout", "main")
    _commit(repo, "main-ghost.txt", "2026-10-22T09:10:00+00:00", "chore: 연결 없는 기준 갱신")
    _merge_branch(repo, "kwanbum217/ghost", "2026-10-22T09:30:00+00:00")

    _write_capsule(
        repo,
        "task_build",
        'task_id: "task_build"\nrole: "builder"\nobjective: >\n  기능을 구현한다.\n',
    )
    _write_capsule(
        repo,
        "task_review",
        'task_id: "task_review"\nrole: "reviewer"\n'
        'review_target_task_id: "task_build"\nobjective: >\n'
        "  브랜치 kwanbum217/demo 의 git diff 를 검토한다.\n",
    )
    _write_capsule(
        repo,
        "task_solo",
        'task_id: "task_solo"\nrole: "builder"\nobjective: >\n  단독 기능을 구현한다.\n',
    )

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
            "2026-10-23",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    row = json.loads(result.stdout)
    assert row["speed"]["branch_last_commit_to_main_merge"]["count"] == 3
    breakdown = row["speed"]["merge_wait_breakdown"]
    assert breakdown["linked_merges"] == 2
    assert breakdown["unlinked_merges"] == 1
    assert breakdown["reviewed_merges"] == 1
    assert breakdown["unreviewed_merges"] == 1
    assert breakdown["baseline_median_minutes"] == pytest.approx(37.0)

    stages = breakdown["stages"]
    stage_a = stages["branch_last_commit_to_builder_done"]
    assert stage_a["count"] == 2
    assert stage_a["median_minutes"] == pytest.approx(8.5)
    assert stage_a["p75_minutes"] == pytest.approx(9.25)
    assert stage_a["p90_minutes"] == pytest.approx(9.7)
    assert stage_a["share_of_total_median"] == pytest.approx(8.5 / 37.0)
    stage_b = stages["builder_done_to_review_dispatch"]
    assert stage_b["count"] == 1
    assert stage_b["median_minutes"] == pytest.approx(2.0)
    stage_c = stages["review_dispatch_to_review_done"]
    assert stage_c["count"] == 1
    assert stage_c["median_minutes"] == pytest.approx(5.0)
    stage_d = stages["last_done_to_main_merge"]
    assert stage_d["count"] == 2
    assert stage_d["median_minutes"] == pytest.approx(25.0)
    stage_e = stages["previous_merge_gap"]
    assert stage_e["count"] == 2
    assert stage_e["median_minutes"] == pytest.approx(1440.0)
