"""자동 병합기 병합 제목 유도 회귀 시험.

브랜치 끝이 영문 병합 커밋이어도 자동 병합기는 병합 아닌 마지막 커밋의
한국어 제목으로 `merge: ...` 를 만들고, 단건과 묶음 경로에 같은 제목을 넘긴다.
"""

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
    (repo / ".gitignore").write_text(".orca/\n.cache/\n__pycache__/\n", encoding="utf-8")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".gitignore", "base.txt")
    _git(repo, "commit", "-m", "chore: 초기 기준")
    return repo


def _branch_head(repo: Path, branch: str) -> str:
    proc = subprocess.run(  # noqa: S603 - 시험용 고정 git 인자
        [_GIT, "-C", str(repo), "rev-parse", "--verify", f"refs/heads/{branch}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return (proc.stdout or "").strip() if proc.returncode == 0 else ""


def _make_main_merge_tip_branch(repo: Path, branch: str, subject: str) -> None:
    _git(repo, "checkout", "-b", branch)
    (repo / "feature.txt").write_text("feature\n", encoding="utf-8")
    _git(repo, "add", "feature.txt")
    _git(repo, "commit", "-m", subject)
    _git(repo, "checkout", "main")
    (repo / "main_change.txt").write_text("main\n", encoding="utf-8")
    _git(repo, "add", "main_change.txt")
    _git(repo, "commit", "-m", "chore: 메인 기준 변경")
    _git(repo, "checkout", branch)
    _git(repo, "merge", "--no-edit", "main")
    _git(repo, "checkout", "main")
    tip_subject = _git(repo, "log", "-1", "--format=%s", branch).stdout.strip()
    assert tip_subject.startswith("Merge branch 'main' into ")


def _write_report(repo: Path, rel: str, data: dict) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _write_builder_capsule(repo: Path, builder_id: str, branch: str) -> None:
    report_rel = f".orca/reports/{builder_id}.json"
    path = repo / ".orca" / "capsules" / builder_id / "capsule.yaml"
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


def _write_review_capsule(
    repo: Path, review_id: str, target_id: str, branch: str, commit: str
) -> None:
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
    _write_report(
        repo,
        report_rel,
        {
            "schema": "ORCA_REVIEW_DONE_V2",
            "version": "2",
            "task_id": review_id,
            "reviewed_branch": branch,
            "reviewed_commit": commit,
            "verdict": "pass",
            "checklist_results": [{"id": "C1", "answer": "no", "evidence": "검증 명령 통과"}],
            "blocking_issues": [],
        },
    )


def _write_db(tmp_path: Path, builder_id: str, review_id: str) -> Path:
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
    rows = [
        (
            builder_id,
            "run_test",
            f"빌더 {builder_id}",
            "",
            f"정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/{builder_id}/capsule.yaml 입니다.",
            "completed",
            "2026-12-21T00:30:00Z",
            "2026-12-21T00:10:00Z",
            "",
        ),
        (
            review_id,
            "run_test",
            f"리뷰 {review_id}",
            "",
            f"정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/{review_id}/capsule.yaml 입니다.",
            "completed",
            "2026-12-21T01:00:00Z",
            "2026-12-21T00:20:00Z",
            "",
        ),
    ]
    conn.executemany("INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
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


def test_auto_merge_uses_last_non_merge_korean_title_for_main_merge_tip(
    tmp_path: Path, clean_env, monkeypatch
) -> None:
    from scripts.validate_commit_message import validate_commit_message

    repo = _init_repo(tmp_path)
    branch = "kwanbum217/auto-merge-subject"
    _make_main_merge_tip_branch(repo, branch, "fix: 낙찰가 예측 보정")
    _write_builder_capsule(repo, "task_builder1", branch)
    _write_review_capsule(repo, "task_review1", "task_builder1", branch, _branch_head(repo, branch))
    db_path = _write_db(tmp_path, "task_builder1", "task_review1")
    calls = []

    def fake_merge(repo_path, branch_name, **kwargs):
        calls.append((repo_path, branch_name, kwargs))
        return subprocess.CompletedProcess(["merge"], 0, '{"ok": true}', "")

    monkeypatch.setattr(clean_env, "run_merge_chain", fake_merge)
    args = clean_env.parse_arguments(
        ["--repo", str(repo), "--orca-db", str(db_path), "--run-id", "run_test"]
    )
    payload, exit_code = clean_env.process_once(args)

    assert exit_code == 0, payload
    assert [item["branch"] for item in payload["merged"]] == [branch]
    assert len(calls) == 1
    message = calls[0][2]["message"]
    assert message == "merge: 낙찰가 예측 보정"
    assert "Merge branch" not in message
    ok, reason = validate_commit_message(message)
    assert ok, reason
    assert clean_env.derive_merge_message(repo, branch, None, base="main") == message


def test_auto_merge_batch_passes_per_branch_messages(
    tmp_path: Path, clean_env, monkeypatch
) -> None:
    module = _module()
    repo = tmp_path / "repo"
    repo.mkdir()
    plan = {
        "executed": False,
        "candidates": [
            {"branch": "feat/one", "message": "merge: 첫 번째 기능"},
            {"branch": "feat/two", "message": "merge: 두 번째 기능"},
        ],
    }
    captured: dict[str, object] = {}

    def fake_run(argv, **kwargs):
        captured["argv"] = list(argv)
        return subprocess.CompletedProcess(
            argv, 0, json.dumps({"merged": ["feat/one", "feat/two"]}), ""
        )

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    proc = module._run_batch_merge_chain_step(
        repo,
        "feat/one",
        plan,
        base="main",
        verify_commands=(),
        archive_cache=False,
    )

    assert proc.returncode == 0
    argv = captured["argv"]
    pairs = [argv[i + 1] for i, arg in enumerate(argv) if arg == "--batch-message"]
    assert pairs == [
        "feat/one=merge: 첫 번째 기능",
        "feat/two=merge: 두 번째 기능",
    ]


def test_merge_chain_batch_accepts_per_branch_messages() -> None:
    from scripts import orca_merge_chain as chain

    try:
        args = chain.parse_arguments(
            [
                "--batch",
                "feat/one",
                "feat/two",
                "--repo",
                ".",
                "--batch-message",
                "feat/one=merge: 첫 번째 기능",
                "--batch-message",
                "feat/two=merge: 두 번째 기능",
            ]
        )
    except SystemExit:
        args = None
    assert args is not None
    assert hasattr(chain, "_batch_message_map")
    assert chain._batch_message_map(args.batch_message) == {
        "feat/one": "merge: 첫 번째 기능",
        "feat/two": "merge: 두 번째 기능",
    }
