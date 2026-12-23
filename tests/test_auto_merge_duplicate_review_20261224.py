"""같은 브랜치의 완료된 리뷰가 여러 건일 때 최신 리뷰만 병합 후보로 쓰는 시험."""

from __future__ import annotations

import importlib
import json
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

_GIT = shutil.which("git") or "git"


def _module():
    return importlib.import_module("scripts.orca_auto_merge")


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - 시험용 고정 git 인자
        [_GIT, "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test Worker")
    (repo / ".gitignore").write_text(".orca/\n.cache/\n.venv/\n__pycache__/\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("print('base')\n", encoding="utf-8")
    _git(repo, "add", ".gitignore", "src/app.py")
    _git(repo, "commit", "-m", "chore: 초기 기준")
    return repo


def _make_branch(repo: Path, branch: str, subject: str) -> None:
    _git(repo, "checkout", "-b", branch)
    path = repo / "src" / "app.py"
    path.write_text(f"print('{branch}')\n", encoding="utf-8")
    _git(repo, "add", "src/app.py")
    _git(repo, "commit", "-m", subject)
    _git(repo, "checkout", "main")


def _branch_head(repo: Path, branch: str) -> str:
    proc = subprocess.run(  # noqa: S603 - 시험용 고정 git 인자
        [_GIT, "-C", str(repo), "rev-parse", "--verify", f"refs/heads/{branch}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return (proc.stdout or "").strip() if proc.returncode == 0 else ""


def _write_report(repo: Path, rel: str, data: dict) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _builder_task(builder_id: str, capsule_rel: str) -> dict:
    return {
        "id": builder_id,
        "task_title": f"빌더 {builder_id}",
        "spec": f"정본 사양(Capsule): 현재 작업 디렉터리의 {capsule_rel} 입니다.",
        "status": "completed",
        "completed_at": "2026-12-21T00:30:00Z",
        "created_at": "2026-12-21T00:10:00Z",
    }


def _review_task(
    review_id: str,
    *,
    created_at: str = "2026-12-21T00:20:00Z",
    completed_at: str = "2026-12-21T01:00:00Z",
    status: str = "completed",
) -> dict:
    return {
        "id": review_id,
        "task_title": f"리뷰 {review_id}",
        "spec": f"정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/{review_id}/capsule.yaml 입니다.",
        "status": status,
        "completed_at": completed_at,
        "created_at": created_at,
    }


def _write_builder_capsule(repo: Path, builder_id: str, branch: str) -> Path:
    path = repo / ".orca" / "capsules" / builder_id / "capsule.yaml"
    report_rel = f".orca/reports/{builder_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                "version: 2",
                f"task_id: {builder_id}",
                "role: builder",
                f"report_path: {report_rel}",
                "objective: >",
                f"  브랜치 {branch} 를 만든다.",
                "",
            ]
        ),
        encoding="utf-8",
    )
    _write_report(
        repo,
        report_rel,
        {
            "schema": "ORCA_WORKER_DONE_V2",
            "version": "2.1.0",
            "task_id": builder_id,
            "status": "succeeded",
            "branch": branch,
            "commit": _branch_head(repo, branch),
        },
    )
    return path


def _write_review_capsule(repo: Path, review_id: str, target_id: str) -> str:
    report_rel = f".orca/reports/{review_id}.json"
    path = repo / ".orca" / "capsules" / review_id / "capsule.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                "version: 2",
                f"task_id: {review_id}",
                "role: reviewer",
                f"review_target_task_id: {target_id}",
                f"report_path: {report_rel}",
                "objective: >",
                "  브랜치 리뷰를 판정한다.",
                "review_checklist:",
                "  - id: C1",
                "    question: 결함이 있는가?",
                "    defect_when: yes",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return report_rel


def _pass_report(review_id: str, branch: str, commit: str) -> dict:
    return {
        "schema": "ORCA_REVIEW_DONE_V2",
        "version": "2",
        "task_id": review_id,
        "reviewed_branch": branch,
        "reviewed_commit": commit,
        "verdict": "pass",
        "checklist_results": [{"id": "C1", "answer": "no", "evidence": "검증 명령 통과"}],
        "blocking_issues": [],
    }


def _fail_report(review_id: str, branch: str, commit: str) -> dict:
    return {
        "schema": "ORCA_REVIEW_DONE_V2",
        "version": "2",
        "task_id": review_id,
        "reviewed_branch": branch,
        "reviewed_commit": commit,
        "verdict": "fail",
        "checklist_results": [{"id": "C1", "answer": "yes", "evidence": "결함 재현"}],
        "blocking_issues": [{"id": "C1", "detail": "결함"}],
    }


def _make_db(tmp_path: Path, tasks: list[dict]) -> Path:
    db_path = tmp_path / "orca.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            run_id TEXT,
            task_title TEXT,
            display_name TEXT,
            spec TEXT,
            status TEXT,
            completed_at TEXT,
            created_at TEXT,
            result TEXT
        )
        """
    )
    for task in tasks:
        conn.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                task["id"],
                task.get("run_id", "run_test"),
                task.get("task_title", task["id"]),
                task.get("display_name", ""),
                task.get("spec", ""),
                task.get("status", "completed"),
                task.get("completed_at", "2026-12-21T01:00:00Z"),
                task.get("created_at", "2026-12-21T00:00:00Z"),
                task.get("result", ""),
            ),
        )
    conn.commit()
    conn.close()
    return db_path


@pytest.fixture
def clean_env(monkeypatch):
    module = _module()
    monkeypatch.setattr(module, "check_docker", lambda: True)
    monkeypatch.setattr(module, "find_busy_processes", lambda: [])
    if hasattr(module, "check_heavy_operation_conflicts"):
        monkeypatch.setattr(module, "check_heavy_operation_conflicts", lambda now=None: [])
    monkeypatch.setattr(
        module, "check_main_ci_failures", lambda base="main", workflow="ci.yml": (False, "")
    )
    return module


def _run(module, repo: Path, db_path: Path, *extra: str, run_id: str = "run_test"):
    args = module.parse_arguments(
        ["--repo", str(repo), "--orca-db", str(db_path), "--run-id", run_id, *extra]
    )
    return module.process_once(args)


def _setup_reviews(
    tmp_path: Path,
    clean_env,
    monkeypatch,
    *,
    review_specs: list[dict],
) -> tuple[Path, Path, list[str]]:
    repo = _init_repo(tmp_path)
    branch = "kwanbum217/dup-review"
    _make_branch(repo, branch, "fix: 중복 리뷰 시험")
    head = _branch_head(repo, branch)
    _write_builder_capsule(repo, "task_builder1", branch)
    rows = [_builder_task("task_builder1", ".orca/capsules/task_builder1/capsule.yaml")]
    for spec in review_specs:
        report_rel = _write_review_capsule(repo, spec["id"], "task_builder1")
        report_kind = spec.get("report")
        if report_kind == "pass":
            _write_report(repo, report_rel, _pass_report(spec["id"], branch, head))
        elif report_kind == "fail":
            _write_report(repo, report_rel, _fail_report(spec["id"], branch, head))
        rows.append(
            _review_task(
                spec["id"],
                created_at=spec.get("created_at", "2026-12-21T00:20:00Z"),
                completed_at=spec.get("completed_at", "2026-12-21T01:00:00Z"),
                status=spec.get("status", "completed"),
            )
        )
    db_path = _make_db(tmp_path, rows)
    calls: list[str] = []

    def fake_merge(repo_path, branch_arg, **kwargs):
        calls.append(branch_arg)
        return subprocess.CompletedProcess(["merge"], 0, '{"ok": true}', "")

    monkeypatch.setattr(clean_env, "run_merge_chain", fake_merge)
    return repo, db_path, calls


def test_two_pass_reviews_same_branch_merge_once(tmp_path, clean_env, monkeypatch):
    repo, db_path, calls = _setup_reviews(
        tmp_path,
        clean_env,
        monkeypatch,
        review_specs=[
            {
                "id": "task_review1",
                "report": "pass",
                "created_at": "2026-12-21T00:20:00Z",
                "completed_at": "2026-12-21T01:00:00Z",
            },
            {
                "id": "task_review2",
                "report": "pass",
                "created_at": "2026-12-21T00:40:00Z",
                "completed_at": "2026-12-21T02:00:00Z",
            },
        ],
    )

    payload, exit_code = _run(clean_env, repo, db_path)

    assert exit_code == 0
    assert calls == ["kwanbum217/dup-review"]
    assert [item["review_task_id"] for item in payload["merged"]] == ["task_review2"]
    assert [item["review_task_id"] for item in payload["candidates"]] == ["task_review2"]
    displaced = [
        item for item in payload["skipped"] if item.get("review_task_id") == "task_review1"
    ]
    assert any(
        item.get("reason") == "newer_review_pass"
        and item.get("latest_review_task_id") == "task_review2"
        for item in displaced
    )


def test_latest_fail_blocks_older_pass_same_branch(tmp_path, clean_env, monkeypatch):
    repo, db_path, calls = _setup_reviews(
        tmp_path,
        clean_env,
        monkeypatch,
        review_specs=[
            {
                "id": "task_review1",
                "report": "pass",
                "created_at": "2026-12-21T00:20:00Z",
                "completed_at": "2026-12-21T01:00:00Z",
            },
            {
                "id": "task_review2",
                "report": "fail",
                "created_at": "2026-12-21T00:40:00Z",
                "completed_at": "2026-12-21T02:00:00Z",
            },
        ],
    )

    payload, _ = _run(clean_env, repo, db_path)

    assert calls == []
    assert payload["merged"] == []
    assert any(
        item.get("review_task_id") == "task_review1"
        and item.get("reason") == "newer_review_fail"
        and item.get("latest_review_task_id") == "task_review2"
        for item in payload["skipped"]
    )


def test_older_fail_latest_pass_merges_once(tmp_path, clean_env, monkeypatch):
    repo, db_path, calls = _setup_reviews(
        tmp_path,
        clean_env,
        monkeypatch,
        review_specs=[
            {
                "id": "task_review1",
                "report": "fail",
                "created_at": "2026-12-21T00:20:00Z",
                "completed_at": "2026-12-21T01:00:00Z",
            },
            {
                "id": "task_review2",
                "report": "pass",
                "created_at": "2026-12-21T00:40:00Z",
                "completed_at": "2026-12-21T02:00:00Z",
            },
        ],
    )

    payload, _ = _run(clean_env, repo, db_path)

    assert calls == ["kwanbum217/dup-review"]
    assert [item["review_task_id"] for item in payload["merged"]] == ["task_review2"]
    assert any(
        item.get("review_task_id") == "task_review1" and item.get("reason") == "review_verdict_fail"
        for item in payload["skipped"]
    )


def test_latest_in_progress_review_blocks_older_pass(tmp_path, clean_env, monkeypatch):
    repo, db_path, calls = _setup_reviews(
        tmp_path,
        clean_env,
        monkeypatch,
        review_specs=[
            {
                "id": "task_review1",
                "report": "pass",
                "created_at": "2026-12-21T00:20:00Z",
                "completed_at": "2026-12-21T01:00:00Z",
            },
            {
                "id": "task_review2",
                "report": None,
                "status": "dispatched",
                "created_at": "2026-12-21T01:10:00Z",
                "completed_at": "",
            },
        ],
    )

    payload, _ = _run(clean_env, repo, db_path)

    assert calls == []
    assert payload["merged"] == []
    assert any(
        item.get("review_task_id") == "task_review1"
        and item.get("reason") == "newer_review_in_progress"
        and item.get("latest_review_task_id") == "task_review2"
        for item in payload["skipped"]
    )
    assert any(
        item.get("review_task_id") == "task_review2" and item.get("reason") == "review_in_progress"
        for item in payload["skipped"]
    )


def test_latest_stopped_review_blocks_older_pass(tmp_path, clean_env, monkeypatch):
    repo, db_path, calls = _setup_reviews(
        tmp_path,
        clean_env,
        monkeypatch,
        review_specs=[
            {
                "id": "task_review1",
                "report": "pass",
                "created_at": "2026-12-21T00:20:00Z",
                "completed_at": "2026-12-21T01:00:00Z",
            },
            {
                "id": "task_review2",
                "report": None,
                "status": "stopped",
                "created_at": "2026-12-21T01:10:00Z",
                "completed_at": "",
            },
        ],
    )

    payload, _ = _run(clean_env, repo, db_path)

    assert calls == []
    assert payload["merged"] == []
    assert any(
        item.get("review_task_id") == "task_review1"
        and item.get("reason") == "newer_review_stopped"
        and item.get("latest_review_task_id") == "task_review2"
        for item in payload["skipped"]
    )
    assert any(
        item.get("review_task_id") == "task_review2" and item.get("reason") == "review_stopped"
        for item in payload["skipped"]
    )


def test_latest_completed_without_report_blocks_older_pass(tmp_path, clean_env, monkeypatch):
    repo, db_path, calls = _setup_reviews(
        tmp_path,
        clean_env,
        monkeypatch,
        review_specs=[
            {
                "id": "task_review1",
                "report": "pass",
                "created_at": "2026-12-21T00:20:00Z",
                "completed_at": "2026-12-21T01:00:00Z",
            },
            {
                "id": "task_review2",
                "report": None,
                "created_at": "2026-12-21T00:40:00Z",
                "completed_at": "2026-12-21T02:00:00Z",
            },
        ],
    )

    payload, _ = _run(clean_env, repo, db_path)

    assert calls == []
    assert payload["merged"] == []
    assert any(
        item.get("review_task_id") == "task_review1"
        and item.get("reason") == "newer_review_report_missing"
        and item.get("latest_review_task_id") == "task_review2"
        for item in payload["skipped"]
    )


def test_same_branch_review_order_uses_recorded_time_not_task_id(tmp_path, clean_env, monkeypatch):
    repo, db_path, calls = _setup_reviews(
        tmp_path,
        clean_env,
        monkeypatch,
        review_specs=[
            {
                "id": "task_review_a",
                "report": "pass",
                "created_at": "2026-12-21T00:20:00Z",
                "completed_at": "2026-12-21T01:00:00Z",
            },
            {
                "id": "task_review_z",
                "report": "pass",
                "created_at": "2026-12-21T00:20:00Z",
                "completed_at": "2026-12-21T01:00:00Z",
            },
        ],
    )

    payload, _ = _run(clean_env, repo, db_path)

    assert calls == []
    assert payload["merged"] == []
    assert payload["candidates"] == []
    for review_id in ("task_review_a", "task_review_z"):
        assert any(
            item.get("review_task_id") == review_id
            and item.get("reason") == "review_recency_undetermined"
            for item in payload["skipped"]
        )


def test_different_branches_each_merge_once(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    branches = ["kwanbum217/dup-a", "kwanbum217/dup-b"]
    rows = []
    for index, branch in enumerate(branches, start=1):
        _make_branch(repo, branch, f"feat: 브랜치 {index}")
        builder_id = f"task_builder{index}"
        review_id = f"task_review{index}"
        _write_builder_capsule(repo, builder_id, branch)
        report_rel = _write_review_capsule(repo, review_id, builder_id)
        _write_report(repo, report_rel, _pass_report(review_id, branch, _branch_head(repo, branch)))
        rows.append(_builder_task(builder_id, f".orca/capsules/{builder_id}/capsule.yaml"))
        rows.append(
            _review_task(
                review_id,
                created_at=f"2026-12-21T00:2{index}:00Z",
                completed_at=f"2026-12-21T01:0{index}:00Z",
            )
        )
    db_path = _make_db(tmp_path, rows)
    calls: list[str] = []

    def fake_merge(repo_path, branch_arg, **kwargs):
        calls.append(branch_arg)
        return subprocess.CompletedProcess(["merge"], 0, '{"ok": true}', "")

    monkeypatch.setattr(clean_env, "run_merge_chain", fake_merge)

    payload, _ = _run(clean_env, repo, db_path)

    assert sorted(calls) == sorted(branches)
    assert len(payload["merged"]) == 2
