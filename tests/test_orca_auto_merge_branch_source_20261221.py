"""scripts/orca_auto_merge.py 후보 브랜치 출처·리뷰 후 커밋 시험.

임시 git 저장소와 합성 Orca SQLite DB, 합성 빌더·리뷰 보고로만 시험합니다.
후보 선택은 Capsule·제목·spec 문구가 아니라 빌더 worker_done 보고서의 branch 와
commit 필드만 사용해야 합니다.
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
REAL_BRANCH = "kwanbum217/verification-reuse-gate6"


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


def _make_branch(repo: Path, branch: str, subject: str) -> str:
    _git(repo, "checkout", "-b", branch)
    (repo / "src" / "app.py").write_text(f"print('{branch}')\n", encoding="utf-8")
    _git(repo, "add", "src/app.py")
    _git(repo, "commit", "-m", subject)
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "checkout", "main")
    return head


def _commit_on_branch(repo: Path, branch: str, subject: str) -> str:
    _git(repo, "checkout", branch)
    (repo / "src" / "app.py").write_text(f"print('{subject}')\n", encoding="utf-8")
    _git(repo, "add", "src/app.py")
    _git(repo, "commit", "-m", subject)
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "checkout", "main")
    return head


def _write_builder_capsule(
    repo: Path,
    builder_id: str,
    *,
    objective: str,
    report_rel: str | None = None,
) -> str:
    report_rel = report_rel or f".orca/reports/{builder_id}.json"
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
                *[f"  {line}" for line in objective.splitlines()],
                "",
            ]
        ),
        encoding="utf-8",
    )
    return report_rel


def _write_worker_report(
    repo: Path,
    rel: str,
    builder_id: str,
    *,
    branch: str | None,
    commit: str | None = None,
) -> None:
    data: dict[str, object] = {
        "schema": "ORCA_WORKER_DONE_V2",
        "version": "2.1.0",
        "task_id": builder_id,
        "status": "succeeded",
    }
    if branch is not None:
        data["branch"] = branch
    if commit is not None:
        data["commit"] = commit
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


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


def _write_pass_report(
    repo: Path, rel: str, review_id: str, reviewed_branch: str, reviewed_commit: str
) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema": "ORCA_REVIEW_DONE_V2",
                "version": "2",
                "task_id": review_id,
                "reviewed_branch": reviewed_branch,
                "reviewed_commit": reviewed_commit,
                "verdict": "pass",
                "checklist_results": [{"id": "C1", "answer": "no", "evidence": "통과"}],
                "blocking_issues": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _make_db(tmp_path: Path, builder_id: str, review_id: str) -> Path:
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


def _run(module, repo: Path, db_path: Path):
    args = module.parse_arguments(
        ["--repo", str(repo), "--orca-db", str(db_path), "--run-id", "run_test"]
    )
    return module.process_once(args)


def _install_merge_spy(module, monkeypatch, calls: list[str]) -> None:
    def fake_merge(repo_path, branch, **kwargs):
        calls.append(branch)
        return subprocess.CompletedProcess(["merge"], 0, "", "")

    monkeypatch.setattr(module, "run_merge_chain", fake_merge)


def test_report_branch_wins_over_tree_guess_in_capsule_text(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    head = _make_branch(repo, REAL_BRANCH, "feat: 보고서 브랜치")
    report_rel = _write_builder_capsule(
        repo,
        "task_builder1",
        objective="브랜치 tree 를 만든다.\nbranch: tree\n브랜치 tree 로 검증한다.",
    )
    _write_worker_report(repo, report_rel, "task_builder1", branch=REAL_BRANCH, commit=head)
    _write_pass_report(
        repo,
        _write_review_capsule(repo, "task_review1", "task_builder1"),
        "task_review1",
        REAL_BRANCH,
        head,
    )
    db_path = _make_db(tmp_path, "task_builder1", "task_review1")
    calls: list[str] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, exit_code = _run(clean_env, repo, db_path)

    assert exit_code == 0
    assert calls == [REAL_BRANCH]
    assert [item["branch"] for item in payload["merged"]] == [REAL_BRANCH]
    assert payload["candidates"][0]["branch"] == REAL_BRANCH


def test_missing_builder_report_is_branch_unresolved(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    _make_branch(repo, REAL_BRANCH, "feat: 보고서 없음")
    _write_builder_capsule(
        repo,
        "task_builder1",
        objective=f"브랜치 {REAL_BRANCH} 를 만든다.",
        report_rel=".orca/reports/missing.json",
    )
    _write_pass_report(
        repo,
        _write_review_capsule(repo, "task_review1", "task_builder1"),
        "task_review1",
        REAL_BRANCH,
        "a" * 40,
    )
    db_path = _make_db(tmp_path, "task_builder1", "task_review1")
    calls: list[str] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, exit_code = _run(clean_env, repo, db_path)

    assert exit_code == 0
    assert calls == []
    assert payload["merged"] == []
    assert payload["candidates"][0]["reason"] == "branch_unresolved"
    assert payload["skipped"][0]["reason"] == "branch_unresolved"


def test_empty_report_branch_is_branch_unresolved(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    _make_branch(repo, REAL_BRANCH, "feat: 빈 브랜치 필드")
    report_rel = _write_builder_capsule(
        repo,
        "task_builder1",
        objective=f"브랜치 {REAL_BRANCH} 를 만든다.",
    )
    _write_worker_report(repo, report_rel, "task_builder1", branch="")
    _write_pass_report(
        repo,
        _write_review_capsule(repo, "task_review1", "task_builder1"),
        "task_review1",
        REAL_BRANCH,
        "a" * 40,
    )
    db_path = _make_db(tmp_path, "task_builder1", "task_review1")
    calls: list[str] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, exit_code = _run(clean_env, repo, db_path)

    assert exit_code == 0
    assert calls == []
    assert payload["merged"] == []
    assert payload["candidates"][0]["reason"] == "branch_unresolved"


def test_branch_head_after_reviewed_commit_is_unreviewed_commits(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    reviewed_commit = _make_branch(repo, REAL_BRANCH, "feat: 리뷰된 커밋")
    _commit_on_branch(repo, REAL_BRANCH, "fix: 리뷰 뒤 추가 커밋")
    report_rel = _write_builder_capsule(
        repo,
        "task_builder1",
        objective=f"브랜치 {REAL_BRANCH} 를 만든다.",
    )
    _write_worker_report(
        repo, report_rel, "task_builder1", branch=REAL_BRANCH, commit=reviewed_commit
    )
    _write_pass_report(
        repo,
        _write_review_capsule(repo, "task_review1", "task_builder1"),
        "task_review1",
        REAL_BRANCH,
        reviewed_commit,
    )
    db_path = _make_db(tmp_path, "task_builder1", "task_review1")
    calls: list[str] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, exit_code = _run(clean_env, repo, db_path)

    assert exit_code == 0
    assert calls == []
    assert payload["merged"] == []
    assert payload["candidates"][0]["reason"] == "unreviewed_commits"
    assert payload["skipped"][0]["reason"] == "unreviewed_commits"


def test_missing_report_commit_is_excluded(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    head = _make_branch(repo, REAL_BRANCH, "feat: 커밋 필드 없음")
    report_rel = _write_builder_capsule(
        repo,
        "task_builder1",
        objective=f"브랜치 {REAL_BRANCH} 를 만든다.",
    )
    _write_worker_report(repo, report_rel, "task_builder1", branch=REAL_BRANCH, commit=None)
    _write_pass_report(
        repo,
        _write_review_capsule(repo, "task_review1", "task_builder1"),
        "task_review1",
        REAL_BRANCH,
        head,
    )
    db_path = _make_db(tmp_path, "task_builder1", "task_review1")
    calls: list[str] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, exit_code = _run(clean_env, repo, db_path)

    assert head
    assert exit_code == 0
    assert calls == []
    assert payload["merged"] == []
    assert payload["candidates"][0]["reason"] == "commit_unresolved"
    assert payload["skipped"][0]["reason"] == "commit_unresolved"


def test_rework_builder_report_branch_is_used(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    old_head = _make_branch(repo, "kwanbum217/old-base", "feat: 옛 브랜치")
    rework_head = _make_branch(repo, "kwanbum217/rework-branch", "feat: 재작업 브랜치")
    _write_worker_report(
        repo,
        _write_builder_capsule(
            repo,
            "task_builder1",
            objective="브랜치 kwanbum217/old-base 를 만든다.",
        ),
        "task_builder1",
        branch="kwanbum217/old-base",
        commit=old_head,
    )
    _write_worker_report(
        repo,
        _write_builder_capsule(
            repo,
            "task_builder1_rework",
            objective="브랜치 kwanbum217/old-base 를 다시 만든다.",
        ),
        "task_builder1_rework",
        branch="kwanbum217/rework-branch",
        commit=rework_head,
    )
    _write_pass_report(
        repo,
        _write_review_capsule(repo, "task_review1", "task_builder1"),
        "task_review1",
        "kwanbum217/old-base",
        old_head,
    )
    db_path = _make_db(tmp_path, "task_builder1", "task_review1")
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "task_builder2",
            "run_test",
            "재작업: task_builder1",
            "",
            "정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/task_builder1_rework/capsule.yaml 입니다.",
            "completed",
            "2026-12-21T00:40:00Z",
            "2026-12-21T00:35:00Z",
            "",
        ),
    )
    conn.commit()
    conn.close()
    calls: list[str] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, exit_code = _run(clean_env, repo, db_path)

    assert exit_code == 0
    assert calls == []
    assert payload["merged"] == []
    assert payload["candidates"][0]["builder_task_id"] is None
    assert payload["candidates"][0]["reason"] == "rework_unreviewed"
    assert payload["skipped"][0]["reason"] == "rework_unreviewed"
