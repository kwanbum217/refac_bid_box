"""자동 병합기의 리뷰 대상·계보·HEAD 바인딩 시험."""

from __future__ import annotations

import importlib
import json
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

_GIT = shutil.which("git") or "git"


def _auto_module():
    return importlib.import_module("scripts.orca_auto_merge")


def _chain_module():
    return importlib.import_module("scripts.orca_merge_chain")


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


def _write_builder_capsule(repo: Path, builder_id: str, branch: str) -> str:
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
    return report_rel


def _write_worker_report(
    repo: Path,
    rel: str,
    builder_id: str,
    branch: str,
    commit: str,
) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema": "ORCA_WORKER_DONE_V2",
                "version": "2.1.0",
                "task_id": builder_id,
                "status": "succeeded",
                "branch": branch,
                "commit": commit,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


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
    repo: Path,
    rel: str,
    review_id: str,
    reviewed_branch: str | None = None,
    reviewed_commit: str | None = None,
) -> None:
    payload: dict[str, object] = {
        "schema": "ORCA_REVIEW_DONE_V2",
        "version": "2",
        "task_id": review_id,
        "verdict": "pass",
        "checklist_results": [{"id": "C1", "answer": "no", "evidence": "통과"}],
        "blocking_issues": [],
    }
    if reviewed_branch is not None:
        payload["reviewed_branch"] = reviewed_branch
    if reviewed_commit is not None:
        payload["reviewed_commit"] = reviewed_commit
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _task_row(
    task_id: str,
    title: str,
    spec: str,
    status: str,
    created_at: str,
    completed_at: str,
    deps: str = "[]",
) -> tuple:
    return (
        task_id,
        "run_test",
        title,
        "",
        spec,
        status,
        completed_at,
        created_at,
        deps,
        "",
    )


def _make_db(tmp_path: Path, rows: list[tuple]) -> Path:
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
            deps TEXT,
            result TEXT
        )
        """
    )
    conn.executemany("INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    conn.close()
    return db_path


@pytest.fixture
def clean_env(monkeypatch):
    module = _auto_module()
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


def _install_merge_spy(module, monkeypatch, calls: list[tuple[str, dict]]):
    def fake_merge(repo_path, branch, **kwargs):
        calls.append((branch, kwargs))
        return subprocess.CompletedProcess(["merge"], 0, "", "")

    monkeypatch.setattr(module, "run_merge_chain", fake_merge)


def _rework_setup(tmp_path: Path, status: str, *, deps: str = '["task_builder1"]'):
    repo = _init_repo(tmp_path)
    old_head = _make_branch(repo, "kwanbum217/old-base", "feat: 옛 브랜치")
    rework_head = _make_branch(repo, "kwanbum217/rework-branch", "feat: 재작업 브랜치")
    _write_worker_report(
        repo,
        _write_builder_capsule(repo, "task_builder1", "kwanbum217/old-base"),
        "task_builder1",
        "kwanbum217/old-base",
        old_head,
    )
    _write_worker_report(
        repo,
        _write_builder_capsule(
            repo,
            "task_builder1_rework",
            "kwanbum217/rework-branch",
        ),
        "task_builder1_rework",
        "kwanbum217/rework-branch",
        rework_head,
    )
    _write_pass_report(
        repo,
        _write_review_capsule(repo, "task_review1", "task_builder1"),
        "task_review1",
        "kwanbum217/old-base",
        old_head,
    )
    rows = [
        _task_row(
            "task_builder1",
            "빌더 1",
            "정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/task_builder1/capsule.yaml 입니다.",
            "completed",
            "2026-12-21T00:10:00Z",
            "2026-12-21T00:30:00Z",
        ),
        _task_row(
            "task_builder2",
            "ml-promo-fix",
            "정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/task_builder1_rework/capsule.yaml 입니다.",
            status,
            "2026-12-21T00:40:00Z",
            "2026-12-21T00:55:00Z" if status in {"completed", "done", "failed"} else "",
            deps=deps,
        ),
        _task_row(
            "task_review1",
            "리뷰 1",
            "정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/task_review1/capsule.yaml 입니다.",
            "completed",
            "2026-12-21T00:20:00Z",
            "2026-12-21T01:00:00Z",
        ),
    ]
    return repo, _make_db(tmp_path, rows), old_head, rework_head


def test_old_pass_after_completed_rework_is_skipped(tmp_path, clean_env, monkeypatch):
    repo, db_path, _old_head, _rework_head = _rework_setup(tmp_path, "completed")
    calls: list[tuple[str, dict]] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, _ = _run(clean_env, repo, db_path)

    assert calls == []
    assert payload["merged"] == []
    assert any(item["reason"] == "rework_unreviewed" for item in payload["skipped"])


def test_review_of_latest_rework_passes_expected_head(tmp_path, clean_env, monkeypatch):
    repo, db_path, _old_head, rework_head = _rework_setup(tmp_path, "completed")
    _write_pass_report(
        repo,
        _write_review_capsule(repo, "task_review2", "task_builder2"),
        "task_review2",
        "kwanbum217/rework-branch",
        rework_head,
    )
    # 리뷰 2 를 완료 상태로 추가한다.
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        _task_row(
            "task_review2",
            "리뷰 2",
            "정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/task_review2/capsule.yaml 입니다.",
            "completed",
            "2026-12-21T01:10:00Z",
            "2026-12-21T01:20:00Z",
        ),
    )
    conn.commit()
    conn.close()
    calls: list[tuple[str, dict]] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, _ = _run(clean_env, repo, db_path)

    assert [branch for branch, _ in calls] == ["kwanbum217/rework-branch"]
    assert calls[0][1].get("expected_head") == rework_head
    assert payload["merged"][0]["branch"] == "kwanbum217/rework-branch"


def test_in_progress_rework_blocks_merge(tmp_path, clean_env, monkeypatch):
    repo, db_path, _old_head, _rework_head = _rework_setup(tmp_path, "dispatched")
    calls: list[tuple[str, dict]] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, _ = _run(clean_env, repo, db_path)

    assert calls == []
    assert payload["merged"] == []
    assert any(item["reason"] == "rework_in_progress" for item in payload["skipped"])


def test_failed_rework_is_not_treated_as_active(tmp_path, clean_env, monkeypatch):
    repo, db_path, _old_head, _rework_head = _rework_setup(tmp_path, "failed")
    calls: list[tuple[str, dict]] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, _ = _run(clean_env, repo, db_path)

    assert [branch for branch, _ in calls] == ["kwanbum217/old-base"]
    assert payload["merged"][0]["branch"] == "kwanbum217/old-base"


def test_in_progress_review_blocks_merge(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    head = _make_branch(repo, "kwanbum217/review-running", "feat: 리뷰 진행 중")
    _write_worker_report(
        repo,
        _write_builder_capsule(repo, "task_builder1", "kwanbum217/review-running"),
        "task_builder1",
        "kwanbum217/review-running",
        head,
    )
    _write_pass_report(
        repo,
        _write_review_capsule(repo, "task_review1", "task_builder1"),
        "task_review1",
        "kwanbum217/review-running",
        head,
    )
    _write_review_capsule(repo, "task_review2", "task_builder1")
    rows = [
        _task_row(
            "task_builder1",
            "빌더 1",
            "정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/task_builder1/capsule.yaml 입니다.",
            "completed",
            "2026-12-21T00:10:00Z",
            "2026-12-21T00:30:00Z",
        ),
        _task_row(
            "task_review1",
            "리뷰 1",
            "정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/task_review1/capsule.yaml 입니다.",
            "completed",
            "2026-12-21T00:20:00Z",
            "2026-12-21T01:00:00Z",
        ),
        _task_row(
            "task_review2",
            "재리뷰",
            "정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/task_review2/capsule.yaml 입니다.",
            "dispatched",
            "2026-12-21T01:10:00Z",
            "",
        ),
    ]
    db_path = _make_db(tmp_path, rows)
    calls: list[tuple[str, dict]] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, _ = _run(clean_env, repo, db_path)

    assert calls == []
    assert payload["merged"] == []
    assert any(item["reason"] == "review_in_progress" for item in payload["skipped"])


def test_ambiguous_rework_lineage_blocks_merge(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    head = _make_branch(repo, "kwanbum217/ambiguous", "feat: 계보 불명")
    _write_worker_report(
        repo,
        _write_builder_capsule(repo, "task_builder1", "kwanbum217/ambiguous"),
        "task_builder1",
        "kwanbum217/ambiguous",
        head,
    )
    _write_pass_report(
        repo,
        _write_review_capsule(repo, "task_review1", "task_builder1"),
        "task_review1",
        "kwanbum217/ambiguous",
        head,
    )
    _write_builder_capsule(repo, "task_builder2", "kwanbum217/ambiguous")
    rows = [
        _task_row(
            "task_builder1",
            "빌더 1",
            "정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/task_builder1/capsule.yaml 입니다.",
            "completed",
            "2026-12-21T00:10:00Z",
            "2026-12-21T00:30:00Z",
        ),
        _task_row(
            "task_builder2",
            "재작업: task_builder1 / 재작업: task_other",
            "정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/task_builder2/capsule.yaml 입니다.",
            "completed",
            "2026-12-21T00:40:00Z",
            "2026-12-21T00:50:00Z",
            deps='["task_builder1", "task_other"]',
        ),
        _task_row(
            "task_review1",
            "리뷰 1",
            "정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/task_review1/capsule.yaml 입니다.",
            "completed",
            "2026-12-21T00:20:00Z",
            "2026-12-21T01:00:00Z",
        ),
    ]
    db_path = _make_db(tmp_path, rows)
    calls: list[tuple[str, dict]] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, _ = _run(clean_env, repo, db_path)

    assert calls == []
    assert payload["merged"] == []
    assert any(item["reason"] == "lineage_unresolved" for item in payload["skipped"])


def _add_dispatch_tables(db_path: Path, entries: list[tuple[str, str]]) -> None:
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE dispatch_contexts (id TEXT, run_id TEXT, task_id TEXT)")
    conn.execute(
        "CREATE TABLE worker_dispatches (dispatch_id TEXT, worktree_id TEXT, start_options TEXT)"
    )
    for index, (task_id, worktree_path) in enumerate(entries):
        ctx_id = f"ctx_{index}"
        conn.execute(
            "INSERT INTO dispatch_contexts VALUES (?, ?, ?)", (ctx_id, "run_test", task_id)
        )
        conn.execute(
            "INSERT INTO worker_dispatches VALUES (?, ?, ?)",
            (
                ctx_id,
                f"wt::{worktree_path}",
                json.dumps({"worktree": f"path:{worktree_path}"}),
            ),
        )
    conn.commit()
    conn.close()


def _sequential_chain_setup(tmp_path: Path, second_status: str):
    repo = _init_repo(tmp_path)
    first_head = _make_branch(repo, "kwanbum217/chain-first", "feat: 앞 과업")
    _make_branch(repo, "kwanbum217/chain-second", "feat: 뒤 과업")
    _write_worker_report(
        repo,
        _write_builder_capsule(repo, "task_builder1", "kwanbum217/chain-first"),
        "task_builder1",
        "kwanbum217/chain-first",
        first_head,
    )
    _write_pass_report(
        repo,
        _write_review_capsule(repo, "task_review1", "task_builder1"),
        "task_review1",
        "kwanbum217/chain-first",
        first_head,
    )
    _write_builder_capsule(repo, "task_builder2", "kwanbum217/chain-second")
    rows = [
        _task_row(
            "task_builder1",
            "빌더 1",
            "정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/task_builder1/capsule.yaml 입니다.",
            "completed",
            "2026-12-21T00:10:00Z",
            "2026-12-21T00:30:00Z",
        ),
        _task_row(
            "task_builder2",
            "순서 의존 과업",
            "정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/task_builder2/capsule.yaml 입니다.",
            second_status,
            "2026-12-21T00:40:00Z",
            "2026-12-21T00:55:00Z" if second_status in {"completed", "failed"} else "",
            deps='["task_builder1"]',
        ),
        _task_row(
            "task_review1",
            "리뷰 1",
            "정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/task_review1/capsule.yaml 입니다.",
            "completed",
            "2026-12-21T00:20:00Z",
            "2026-12-21T01:00:00Z",
        ),
    ]
    return repo, _make_db(tmp_path, rows), first_head


def test_sequential_dependency_different_branches_allows_earlier_merge(
    tmp_path, clean_env, monkeypatch
):
    repo, db_path, _first_head = _sequential_chain_setup(tmp_path, "dispatched")
    second_wt = repo.parent / "wt-chain-second"
    _git(repo, "worktree", "add", str(second_wt), "kwanbum217/chain-second")
    _add_dispatch_tables(db_path, [("task_builder2", str(second_wt))])
    calls: list[tuple[str, dict]] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, _ = _run(clean_env, repo, db_path)

    assert [branch for branch, _ in calls] == ["kwanbum217/chain-first"]
    assert payload["merged"][0]["branch"] == "kwanbum217/chain-first"
    blocked = {"rework_in_progress", "rework_unreviewed", "lineage_unresolved"}
    assert not any(item.get("reason") in blocked for item in payload["skipped"])
    assert payload["warnings"] == []


def test_dependency_same_branch_rework_blocks_earlier_merge(tmp_path, clean_env, monkeypatch):
    repo, db_path, _first_head = _sequential_chain_setup(tmp_path, "dispatched")
    same_wt = repo.parent / "wt-same-branch"
    _git(repo, "worktree", "add", str(same_wt), "kwanbum217/chain-first")
    _add_dispatch_tables(db_path, [("task_builder2", str(same_wt))])
    calls: list[tuple[str, dict]] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, _ = _run(clean_env, repo, db_path)

    assert calls == []
    assert payload["merged"] == []
    assert any(item["reason"] == "rework_in_progress" for item in payload["skipped"])


def test_dependency_without_branch_evidence_warns_and_allows_earlier_merge(
    tmp_path, clean_env, monkeypatch
):
    repo, db_path, _first_head = _sequential_chain_setup(tmp_path, "dispatched")
    calls: list[tuple[str, dict]] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, _ = _run(clean_env, repo, db_path)

    assert [branch for branch, _ in calls] == ["kwanbum217/chain-first"]
    assert any(
        warning.get("reason") == "lineage_branch_unknown"
        and warning.get("task_id") == "task_builder2"
        and warning.get("dep_task_id") == "task_builder1"
        for warning in payload["warnings"]
    )


def test_capsule_previous_attempt_without_rejection_is_not_rework(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    first_head = _make_branch(repo, "kwanbum217/chain-first", "feat: 앞 과업")
    _write_worker_report(
        repo,
        _write_builder_capsule(repo, "task_builder1", "kwanbum217/chain-first"),
        "task_builder1",
        "kwanbum217/chain-first",
        first_head,
    )
    _write_pass_report(
        repo,
        _write_review_capsule(repo, "task_review1", "task_builder1"),
        "task_review1",
        "kwanbum217/chain-first",
        first_head,
    )
    capsule = repo / ".orca" / "capsules" / "task_builder2" / "capsule.yaml"
    capsule.parent.mkdir(parents=True, exist_ok=True)
    capsule.write_text(
        "\n".join(
            [
                "version: 2",
                "task_id: task_builder2",
                "role: builder",
                "report_path: .orca/reports/task_builder2.json",
                "objective: >",
                "  이전 시도(task_id: task_builder1)를 참고한다.",
                "",
            ]
        ),
        encoding="utf-8",
    )
    rows = [
        _task_row(
            "task_builder1",
            "빌더 1",
            "정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/task_builder1/capsule.yaml 입니다.",
            "completed",
            "2026-12-21T00:10:00Z",
            "2026-12-21T00:30:00Z",
        ),
        _task_row(
            "task_builder2",
            "빌더 2",
            "정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/task_builder2/capsule.yaml 입니다.",
            "dispatched",
            "2026-12-21T00:40:00Z",
            "",
        ),
        _task_row(
            "task_review1",
            "리뷰 1",
            "정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/task_review1/capsule.yaml 입니다.",
            "completed",
            "2026-12-21T00:20:00Z",
            "2026-12-21T01:00:00Z",
        ),
    ]
    db_path = _make_db(tmp_path, rows)
    calls: list[tuple[str, dict]] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, _ = _run(clean_env, repo, db_path)

    assert [branch for branch, _ in calls] == ["kwanbum217/chain-first"]
    assert payload["merged"][0]["branch"] == "kwanbum217/chain-first"


def _single_merge_fixture(module, repo: Path, branch: str, monkeypatch):
    state = {"merge_calls": [], "push_calls": [], "cleanup_calls": []}

    monkeypatch.setattr(module, "check_on_base", lambda repo, base: None)
    monkeypatch.setattr(module, "map_branch_worktrees", lambda repo: {branch: repo})
    monkeypatch.setattr(module, "resolve_capsule", lambda worktree, explicit: str(repo / "c.json"))
    monkeypatch.setattr(module, "derive_merge_message", lambda *a, **k: "merge: 시험")
    monkeypatch.setattr(module, "validate_merge_message", lambda *a, **k: None)
    monkeypatch.setattr(module, "derive_tests", lambda *a, **k: [])
    monkeypatch.setattr(module, "derive_verify_commands", lambda *a, **k: [])
    monkeypatch.setattr(module, "_is_promotion_branch", lambda *a, **k: False)
    monkeypatch.setattr(module, "validate_rules", lambda *a, **k: "ok")
    monkeypatch.setattr(module, "run_full_suite_gate", lambda *a, **k: "full_ok")

    def fake_push(repo, remote, base):
        state["push_calls"].append((remote, base))

    def fake_merge(repo_arg, branch_arg, message, **kwargs):
        state["merge_calls"].append(branch_arg)
        return _git(repo, "rev-parse", "HEAD").stdout.strip()

    def fake_cleanup_remote(repo_arg, remote, base, branch_arg, **kwargs):
        return {
            "branch": branch_arg,
            "status": "skipped",
            "reason": "keep_remote_branch",
            "detail": "",
        }

    def fake_cleanup(repo_arg, worktree, branch_arg, **kwargs):
        state["cleanup_calls"].append(branch_arg)
        return str(repo / "evidence"), 0.1

    monkeypatch.setattr(module, "push_base", fake_push)
    monkeypatch.setattr(module, "merge_branch", fake_merge)
    monkeypatch.setattr(module, "cleanup_remote_branch", fake_cleanup_remote)
    monkeypatch.setattr(module, "cleanup_worktree", fake_cleanup)
    return state


def test_merge_chain_skips_branch_changed_after_gate(tmp_path, monkeypatch):
    module = _chain_module()
    repo = _init_repo(tmp_path)
    branch = "kwanbum217/head-binding"
    old_head = _make_branch(repo, branch, "feat: 기준")
    state = _single_merge_fixture(module, repo, branch, monkeypatch)

    def fake_gate(*args, **kwargs):
        _commit_on_branch(repo, branch, "feat: 게이트 중 추가 커밋")
        return "level1_ok"

    monkeypatch.setattr(module, "run_level1_gate", fake_gate)
    args = module.parse_arguments([branch, "--repo", str(repo), "--json"])
    args.expected_head = [f"{branch}={old_head}"]

    payload = module.run_chain_single(args)

    assert payload["merged"] == []
    assert state["merge_calls"] == []
    assert payload["ok"] is True
    assert any(item["reason"] == "branch_head_changed" for item in payload.get("skipped", []))


def test_merge_chain_skips_branch_changed_during_premerge(tmp_path, monkeypatch):
    module = _chain_module()
    repo = _init_repo(tmp_path)
    branch = "kwanbum217/head-binding-premerge"
    old_head = _make_branch(repo, branch, "feat: 기준")
    state = _single_merge_fixture(module, repo, branch, monkeypatch)

    monkeypatch.setattr(module, "run_level1_gate", lambda *a, **k: "level1_ok")

    def fake_full_suite(*args, **kwargs):
        _commit_on_branch(repo, branch, "feat: 전량 시험 중 추가 커밋")
        return "full_ok"

    monkeypatch.setattr(module, "run_full_suite_gate", fake_full_suite)
    args = module.parse_arguments([branch, "--repo", str(repo), "--json"])
    args.expected_head = [f"{branch}={old_head}"]

    payload = module.run_chain_single(args)

    assert payload["merged"] == []
    assert state["merge_calls"] == []
    assert any(item["reason"] == "branch_head_changed" for item in payload.get("skipped", []))


def test_batch_skips_branch_whose_head_changed_during_full_suite(tmp_path, monkeypatch):
    module = _chain_module()
    repo = _init_repo(tmp_path)
    branch_a = "kwanbum217/batch-a"
    branch_b = "kwanbum217/batch-b"
    head_a = _make_branch(repo, branch_a, "feat: A")
    head_b = _make_branch(repo, branch_b, "feat: B")
    base_head = _git(repo, "rev-parse", "main").stdout.strip()
    base_tree = _git(repo, "rev-parse", "main^{tree}").stdout.strip()
    base_ts = _git(repo, "show", "-s", "--format=%ct", "main").stdout.strip()
    calls = {"plan": [], "merge": []}
    monkeypatch.setattr(module, "check_on_base", lambda repo, base: None)
    monkeypatch.setattr(
        module,
        "map_branch_worktrees",
        lambda repo: {branch_a: repo, branch_b: repo},
    )
    monkeypatch.setattr(module, "resolve_capsule", lambda worktree, explicit: str(repo / "c.json"))
    monkeypatch.setattr(module, "derive_merge_message", lambda *a, **k: "merge: 시험")
    monkeypatch.setattr(module, "validate_merge_message", lambda *a, **k: None)
    monkeypatch.setattr(module, "derive_tests", lambda *a, **k: [])
    monkeypatch.setattr(module, "derive_verify_commands", lambda *a, **k: [])
    monkeypatch.setattr(module, "_is_promotion_branch", lambda *a, **k: False)
    monkeypatch.setattr(module, "run_level1_gate", lambda *a, **k: "level1_ok")
    monkeypatch.setattr(module, "_publish_batch_evidence", lambda repo, plan: str(repo / "e.json"))
    monkeypatch.setattr(module, "validate_rules", lambda *a, **k: "ok")
    monkeypatch.setattr(module, "push_base", lambda *a, **k: None)
    monkeypatch.setattr(
        module,
        "cleanup_remote_branch",
        lambda repo, remote, base, branch, **kwargs: {
            "branch": branch,
            "status": "skipped",
            "reason": "keep_remote_branch",
            "detail": "",
        },
    )
    monkeypatch.setattr(
        module,
        "cleanup_worktree",
        lambda repo, worktree, branch, **kwargs: (str(repo / "e.json"), 0.1),
    )

    def fake_merge_branch(repo_arg, branch_arg, message, **kwargs):
        calls["merge"].append(branch_arg)
        return base_head

    monkeypatch.setattr(module, "merge_branch", fake_merge_branch)

    def fake_plan(repo_arg, base, head, tree, ts, infos_by_branch, branches, state):
        branches = list(branches)
        calls["plan"].append(branches)
        if branch_b in branches:
            _commit_on_branch(repo, branch_b, "feat: 전량 시험 중 B 변경")
        steps = []
        for name in branches:
            steps.append(
                {
                    "branch": name,
                    "message": f"merge: {name}",
                    "commit_date": base_ts,
                    "merge_head": base_head,
                    "tree": base_tree,
                }
            )
        plan = {
            "steps": steps,
            "final_tree": base_tree,
            "evidence_plan": {"steps": steps},
            "evidence": {"exit_code": 0},
        }
        return plan, [], ""

    monkeypatch.setattr(module, "_attempt_batch_plan", fake_plan)
    args = module.parse_arguments(["--batch", branch_a, branch_b, "--repo", str(repo), "--json"])
    args.expected_head = [f"{branch_a}={head_a}", f"{branch_b}={head_b}"]

    payload = module.run_batch_chain(args)

    assert payload["merged"] == [branch_a]
    assert branch_b not in payload["merged"]
    assert any(
        item.get("branch") == branch_b and item.get("reason") == "branch_head_changed"
        for item in payload.get("skipped", [])
    )


def _write_single_review_fixture(
    repo: Path,
    tmp_path: Path,
    *,
    builder_branch: str,
    builder_commit: str,
    reviewed_branch: str | None,
    reviewed_commit: str | None,
) -> Path:
    _write_worker_report(
        repo,
        _write_builder_capsule(repo, "task_builder1", builder_branch),
        "task_builder1",
        builder_branch,
        builder_commit,
    )
    _write_pass_report(
        repo,
        _write_review_capsule(repo, "task_review1", "task_builder1"),
        "task_review1",
        reviewed_branch,
        reviewed_commit,
    )
    rows = [
        _task_row(
            "task_builder1",
            "빌더 1",
            "정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/task_builder1/capsule.yaml 입니다.",
            "completed",
            "2026-12-21T00:10:00Z",
            "2026-12-21T00:30:00Z",
        ),
        _task_row(
            "task_review1",
            "리뷰 1",
            "정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/task_review1/capsule.yaml 입니다.",
            "completed",
            "2026-12-21T00:20:00Z",
            "2026-12-21T01:00:00Z",
        ),
    ]
    return _make_db(tmp_path, rows)


def _skipped_reasons(payload: dict) -> set[str]:
    return {str(item.get("reason") or "") for item in payload["skipped"]}


def test_review_on_other_branch_does_not_merge_builder_original_branch(
    tmp_path, clean_env, monkeypatch
):
    """2026-12-23 06:35 사고 재현: 리뷰는 새 브랜치에서 pass 했고 빌더 보고는 원래 브랜치입니다."""
    repo = _init_repo(tmp_path)
    original_branch = "kwanbum217/original-work"
    original_head = _make_branch(repo, original_branch, "feat: 원래 빌더 브랜치")
    reviewed_branch = "kwanbum217/reviewed-new-branch"
    reviewed_head = _make_branch(repo, reviewed_branch, "feat: 리뷰한 새 브랜치")
    db_path = _write_single_review_fixture(
        repo,
        tmp_path,
        builder_branch=original_branch,
        builder_commit=original_head,
        reviewed_branch=reviewed_branch,
        reviewed_commit=reviewed_head,
    )
    calls: list[tuple[str, dict]] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, _ = _run(clean_env, repo, db_path)

    assert calls == []
    assert payload["merged"] == []
    assert "reviewed_branch_mismatch" in _skipped_reasons(payload)


def test_review_missing_reference_fields_excluded_from_merge(tmp_path, clean_env, monkeypatch):
    """옛 리뷰 보고처럼 두 칸이 없으면 자동 병합 후보에서 빠집니다."""
    repo = _init_repo(tmp_path)
    branch = "kwanbum217/legacy-review"
    head = _make_branch(repo, branch, "feat: 옛 리뷰 보고 시험")
    db_path = _write_single_review_fixture(
        repo,
        tmp_path,
        builder_branch=branch,
        builder_commit=head,
        reviewed_branch=None,
        reviewed_commit=None,
    )
    calls: list[tuple[str, dict]] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, _ = _run(clean_env, repo, db_path)

    assert calls == []
    assert payload["merged"] == []
    assert "reviewed_branch_unresolved" in _skipped_reasons(payload)


@pytest.mark.parametrize(
    "commit_value",
    ["abc1234", "A" * 40, "0" * 39],
    ids=["short-sha", "uppercase-sha", "short-39"],
)
def test_review_commit_must_be_full_lowercase_sha(tmp_path, clean_env, monkeypatch, commit_value):
    repo = _init_repo(tmp_path)
    branch = "kwanbum217/bad-review-commit"
    head = _make_branch(repo, branch, "feat: 잘못된 커밋 표기 시험")
    db_path = _write_single_review_fixture(
        repo,
        tmp_path,
        builder_branch=branch,
        builder_commit=head,
        reviewed_branch=branch,
        reviewed_commit=commit_value,
    )
    calls: list[tuple[str, dict]] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, _ = _run(clean_env, repo, db_path)

    assert calls == []
    assert payload["merged"] == []
    assert "reviewed_commit_unresolved" in _skipped_reasons(payload)


def test_review_commit_mismatch_excluded_from_merge(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    branch = "kwanbum217/reviewed-commit-mismatch"
    head = _make_branch(repo, branch, "feat: 커밋 불일치 시험")
    db_path = _write_single_review_fixture(
        repo,
        tmp_path,
        builder_branch=branch,
        builder_commit=head,
        reviewed_branch=branch,
        reviewed_commit="f" * 40,
    )
    calls: list[tuple[str, dict]] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, _ = _run(clean_env, repo, db_path)

    assert calls == []
    assert payload["merged"] == []
    assert "reviewed_commit_mismatch" in _skipped_reasons(payload)


def test_review_reference_matches_builder_and_head_merges(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    branch = "kwanbum217/review-bound-pass"
    head = _make_branch(repo, branch, "feat: 정상 바인딩 병합")
    db_path = _write_single_review_fixture(
        repo,
        tmp_path,
        builder_branch=branch,
        builder_commit=head,
        reviewed_branch=branch,
        reviewed_commit=head,
    )
    calls: list[tuple[str, dict]] = []
    _install_merge_spy(clean_env, monkeypatch, calls)

    payload, _ = _run(clean_env, repo, db_path)

    assert [name for name, _ in calls] == [branch]
    assert payload["merged"][0]["branch"] == branch


def test_reviewer_instructions_require_reviewed_branch_and_commit():
    """리뷰어가 실제로 받는 지시 문구와 양식에 두 칸과 git 명령이 있어야 합니다."""
    from scripts import orca_run_reviewer, orca_taskctl, orca_worker_launch_common

    prompt = orca_run_reviewer.build_prompt(
        [{"id": "C1", "question": "q", "defect_when": "yes", "how": ""}],
        ["src/app.py"],
        "diff --git a/src/app.py b/src/app.py\n+pass\n",
    )
    notice = orca_taskctl.build_capsule_notice(
        Path(".orca/capsules/task_review/capsule.yaml"),
        role="reviewer",
        return_contract="ORCA_REVIEW_DONE_V2",
        capsule_text="role: reviewer\nreturn_contract: ORCA_REVIEW_DONE_V2\n",
    )
    texts = {
        "runner prompt": prompt,
        "worker notice": orca_worker_launch_common.REVIEWER_NOTICE,
        "taskctl notice": notice,
        "taskctl schema": orca_taskctl.REVIEW_REPORT_SCHEMA,
        "template": Path(".agents/templates/review_done_v2.json").read_text(encoding="utf-8"),
    }
    for name, text in texts.items():
        assert "reviewed_branch" in text, name
        assert "reviewed_commit" in text, name
    for name in ("runner prompt", "worker notice", "taskctl notice", "taskctl schema"):
        assert "git branch --show-current" in texts[name], name
        assert "git rev-parse HEAD" in texts[name], name
