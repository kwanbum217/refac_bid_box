"""scripts/orca_auto_merge.py 시험.

임시 git 저장소와 합성 Orca SQLite DB, 합성 리뷰 보고로만 시험하고 병합 체인 호출은
monkeypatch 로 가로챕니다.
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
    (repo / ".gitignore").write_text(".orca/\n.cache/\n.venv/\n__pycache__/\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("print('base')\n", encoding="utf-8")
    _git(repo, "add", ".gitignore", "src/app.py")
    _git(repo, "commit", "-m", "chore: 초기 기준")
    return repo


def _make_branch(
    repo: Path, branch: str, subject: str, files: dict[str, str] | None = None
) -> None:
    _git(repo, "checkout", "-b", branch)
    for rel, content in (files or {"src/app.py": f"print('{branch}')\n"}).items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        _git(repo, "add", rel)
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


def _write_builder_capsule(
    repo: Path, builder_id: str, branch: str, capsule_path: Path | None = None
) -> Path:
    path = capsule_path or repo / ".orca" / "capsules" / builder_id / "capsule.yaml"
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


def _update_builder_report_commit(repo: Path, builder_id: str, branch: str) -> None:
    rel = f".orca/reports/{builder_id}.json"
    path = repo / rel
    data = json.loads(path.read_text(encoding="utf-8"))
    data["commit"] = _branch_head(repo, branch)
    _write_report(repo, rel, data)


def _write_review_capsule(
    repo: Path,
    review_id: str,
    target_id: str,
    *,
    checklist: bool | str = True,
) -> str:
    report_rel = f".orca/reports/{review_id}.json"
    lines = [
        "version: 2",
        f"task_id: {review_id}",
        "role: reviewer",
        f"review_target_task_id: {target_id}",
        f"report_path: {report_rel}",
        "objective: >",
        "  브랜치 리뷰를 판정한다.",
    ]
    if checklist == "empty":
        lines.append("review_checklist:")
    elif checklist:
        lines.extend(
            [
                "review_checklist:",
                "  - id: C1",
                "    question: 결함이 있는가?",
                "    defect_when: yes",
            ]
        )
    path = repo / ".orca" / "capsules" / review_id / "capsule.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report_rel


def _write_report(repo: Path, rel: str, data: dict) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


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


def _builder_task(builder_id: str, capsule_rel: str, *, title: str | None = None) -> dict:
    return {
        "id": builder_id,
        "task_title": title or f"빌더 {builder_id}",
        "spec": f"정본 사양(Capsule): 현재 작업 디렉터리의 {capsule_rel} 입니다.",
        "status": "completed",
        "completed_at": "2026-12-21T00:30:00Z",
        "created_at": "2026-12-21T00:10:00Z",
    }


def _review_task(review_id: str, completed_at: str) -> dict:
    return {
        "id": review_id,
        "task_title": f"리뷰 {review_id}",
        "spec": f"정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/{review_id}/capsule.yaml 입니다.",
        "status": "completed",
        "completed_at": completed_at,
        "created_at": "2026-12-21T00:20:00Z",
    }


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


def _setup_single_pass(
    repo: Path,
    tmp_path: Path,
    branch: str,
    *,
    subject: str = "feat: 자동 병합 시험",
    builder_id: str = "task_builder1",
    review_id: str = "task_review1",
):
    _make_branch(repo, branch, subject)
    _write_builder_capsule(repo, builder_id, branch)
    report_rel = _write_review_capsule(repo, review_id, builder_id)
    _write_report(repo, report_rel, _pass_report(review_id, branch, _branch_head(repo, branch)))
    db_path = _make_db(
        tmp_path,
        [
            _builder_task(builder_id, f".orca/capsules/{builder_id}/capsule.yaml"),
            _review_task(review_id, "2026-12-21T01:00:00Z"),
        ],
    )
    return db_path


def test_pass_review_merges_with_chain_arguments(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    db_path = _setup_single_pass(repo, tmp_path, "kwanbum217/auto-pass")
    calls = []
    notices = []

    def fake_merge(repo_path, branch, **kwargs):
        calls.append((repo_path, branch, kwargs))
        return subprocess.CompletedProcess(["merge"], 0, '{"ok": true}', "")

    def fake_notify(notify, subject, body, run_id=None):
        notices.append((notify, subject, body, run_id))
        return {"ok": True, "body": body}

    monkeypatch.setattr(clean_env, "run_merge_chain", fake_merge)
    monkeypatch.setattr(clean_env, "send_notification", fake_notify)

    payload, exit_code = _run(clean_env, repo, db_path, "--notify", "term_coord")

    assert exit_code == 0
    assert payload["status"] == "completed"
    assert [item["branch"] for item in payload["merged"]] == ["kwanbum217/auto-pass"]
    assert len(calls) == 1
    _, branch, kwargs = calls[0]
    assert branch == "kwanbum217/auto-pass"
    assert kwargs["message"] == "merge: 자동 병합 시험"
    assert kwargs["verify_commands"] == (clean_env.DEFAULT_VERIFY,)
    assert kwargs["archive_cache"] is True
    assert kwargs["base"] == "main"
    assert len(notices) == 1
    assert notices[0][0] == "term_coord"
    assert "\n" not in notices[0][2]
    assert "kwanbum217/auto-pass" in notices[0][2]
    result_files = [
        path
        for path in (repo / ".cache" / "orca_auto_merge").glob("*.json")
        if path.name != clean_env.NOTIFY_STATE_FILENAME
    ]
    assert len(result_files) == 1
    saved = json.loads(result_files[0].read_text(encoding="utf-8"))
    assert saved["status"] == "completed"
    assert saved["merged"][0]["branch"] == "kwanbum217/auto-pass"


def test_failed_review_is_not_merged(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    branch = "kwanbum217/auto-fail"
    _make_branch(repo, branch, "fix: 실패 리뷰")
    _write_builder_capsule(repo, "task_builder1", branch)
    report_rel = _write_review_capsule(repo, "task_review1", "task_builder1")
    _write_report(
        repo, report_rel, _fail_report("task_review1", branch, _branch_head(repo, branch))
    )
    db_path = _make_db(
        tmp_path,
        [
            _builder_task("task_builder1", ".orca/capsules/task_builder1/capsule.yaml"),
            _review_task("task_review1", "2026-12-21T01:00:00Z"),
        ],
    )
    calls = []
    monkeypatch.setattr(clean_env, "run_merge_chain", lambda *a, **k: calls.append((a, k)))

    payload, exit_code = _run(clean_env, repo, db_path)

    assert exit_code == 0
    assert calls == []
    assert payload["merged"] == []
    assert payload["reviews"][0]["verdict"] == "fail"


def test_declared_pass_with_defect_downgrades_to_not_pass(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    branch = "kwanbum217/auto-downgrade"
    _make_branch(repo, branch, "fix: 결함")
    _write_builder_capsule(repo, "task_builder1", branch)
    report_rel = _write_review_capsule(repo, "task_review1", "task_builder1", checklist=True)
    report = _pass_report("task_review1", branch, _branch_head(repo, branch))
    report["checklist_results"] = [{"id": "C1", "answer": "yes", "evidence": "결함 재현"}]
    report["blocking_issues"] = [{"id": "C1", "detail": "결함"}]
    _write_report(repo, report_rel, report)
    db_path = _make_db(
        tmp_path,
        [
            _builder_task("task_builder1", ".orca/capsules/task_builder1/capsule.yaml"),
            _review_task("task_review1", "2026-12-21T01:00:00Z"),
        ],
    )
    calls = []
    monkeypatch.setattr(clean_env, "run_merge_chain", lambda *a, **k: calls.append((a, k)))

    payload, _ = _run(clean_env, repo, db_path)

    assert calls == []
    assert payload["reviews"][0]["verdict"] == "fail"


def test_already_merged_branch_is_skipped(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    branch = "kwanbum217/auto-merged"
    db_path = _setup_single_pass(repo, tmp_path, branch)
    _git(repo, "merge", "--no-ff", "--no-edit", branch)
    calls = []
    monkeypatch.setattr(clean_env, "run_merge_chain", lambda *a, **k: calls.append((a, k)))

    payload, exit_code = _run(clean_env, repo, db_path)

    assert exit_code == 0
    assert calls == []
    assert payload["status"] == "noop"
    assert payload["skipped"][0]["reason"] == "already_merged"


def test_missing_branch_is_skipped(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    _write_builder_capsule(repo, "task_builder1", "kwanbum217/not-there")
    report_rel = _write_review_capsule(repo, "task_review1", "task_builder1")
    _write_report(repo, report_rel, _pass_report("task_review1", "kwanbum217/not-there", "a" * 40))
    db_path = _make_db(
        tmp_path,
        [
            _builder_task("task_builder1", ".orca/capsules/task_builder1/capsule.yaml"),
            _review_task("task_review1", "2026-12-21T01:00:00Z"),
        ],
    )
    calls = []
    monkeypatch.setattr(clean_env, "run_merge_chain", lambda *a, **k: calls.append((a, k)))

    payload, _ = _run(clean_env, repo, db_path)

    assert calls == []
    assert payload["skipped"][0]["reason"] == "branch_missing"


@pytest.mark.parametrize(
    "files",
    [
        {"artifacts/judge_promotion/method_reclass_r99.json": "{}"},
        {"src/app/services/method_reclass_rules.py": "RULE_VERSION = 'r99'\n"},
        {"src/app/services/copilot/risk_scan.py": "RULE_VERSION = 'r99'\n"},
    ],
)
def test_promotion_paths_are_excluded(tmp_path, clean_env, monkeypatch, files):
    repo = _init_repo(tmp_path)
    branch = "kwanbum217/promotion"
    db_path = _setup_single_pass(repo, tmp_path, branch)
    _git(repo, "checkout", branch)
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        _git(repo, "add", rel)
    _git(repo, "commit", "-m", "chore: 판정 승격")
    _git(repo, "checkout", "main")
    _update_builder_report_commit(repo, "task_builder1", branch)
    review_rel = ".orca/reports/task_review1.json"
    review_data = json.loads((repo / review_rel).read_text(encoding="utf-8"))
    review_data["reviewed_commit"] = _branch_head(repo, branch)
    _write_report(repo, review_rel, review_data)
    calls = []
    monkeypatch.setattr(clean_env, "run_merge_chain", lambda *a, **k: calls.append((a, k)))

    payload, _ = _run(clean_env, repo, db_path)

    assert calls == []
    assert payload["skipped"][0]["reason"] == "promotion_path_excluded"


def test_newer_review_fail_for_same_root_builder_skips_older_pass(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    branch = "kwanbum217/lineage"
    _make_branch(repo, branch, "fix: 계보 시험")
    _write_builder_capsule(repo, "task_builder1", branch)
    _write_builder_capsule(
        repo,
        "task_builder2",
        branch,
        capsule_path=repo / ".orca" / "capsules" / "task_builder1_rework" / "capsule.yaml",
    )
    head = _branch_head(repo, branch)
    _write_report(
        repo,
        _write_review_capsule(repo, "task_review1", "task_builder1"),
        _pass_report("task_review1", branch, head),
    )
    _write_report(
        repo,
        _write_review_capsule(repo, "task_review2", "task_builder2"),
        _fail_report("task_review2", branch, head),
    )
    db_path = _make_db(
        tmp_path,
        [
            _builder_task("task_builder1", ".orca/capsules/task_builder1/capsule.yaml"),
            _builder_task(
                "task_builder2",
                ".orca/capsules/task_builder1_rework/capsule.yaml",
                title="재작업: task_builder1",
            ),
            _review_task("task_review1", "2026-12-21T01:00:00Z"),
            _review_task("task_review2", "2026-12-21T02:00:00Z"),
        ],
    )
    calls = []
    monkeypatch.setattr(clean_env, "run_merge_chain", lambda *a, **k: calls.append((a, k)))

    payload, _ = _run(clean_env, repo, db_path)

    assert calls == []
    assert any(item["reason"] == "newer_review_fail" for item in payload["skipped"])


def test_latest_rework_capsule_branch_is_used(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    _make_branch(repo, "kwanbum217/old-base", "feat: 옛 브랜치")
    _make_branch(repo, "kwanbum217/rework-branch", "feat: 재작업 브랜치")
    _write_builder_capsule(repo, "task_builder1", "kwanbum217/old-base")
    _write_builder_capsule(
        repo,
        "task_builder2",
        "kwanbum217/rework-branch",
        capsule_path=repo / ".orca" / "capsules" / "task_builder1_rework" / "capsule.yaml",
    )
    _write_report(
        repo,
        _write_review_capsule(repo, "task_review1", "task_builder1"),
        _pass_report(
            "task_review1", "kwanbum217/old-base", _branch_head(repo, "kwanbum217/old-base")
        ),
    )
    db_path = _make_db(
        tmp_path,
        [
            _builder_task("task_builder1", ".orca/capsules/task_builder1/capsule.yaml"),
            _builder_task(
                "task_builder2",
                ".orca/capsules/task_builder1_rework/capsule.yaml",
                title="재작업: task_builder1",
            ),
            _review_task("task_review1", "2026-12-21T01:00:00Z"),
        ],
    )
    calls = []

    def fake_merge(repo_path, branch, **kwargs):
        calls.append(branch)
        return subprocess.CompletedProcess(["merge"], 0, "", "")

    monkeypatch.setattr(clean_env, "run_merge_chain", fake_merge)

    payload, _ = _run(clean_env, repo, db_path)

    assert calls == []
    assert payload["merged"] == []
    assert payload["candidates"][0]["builder_task_id"] is None
    assert payload["candidates"][0]["reason"] == "rework_unreviewed"
    assert any(item["reason"] == "rework_unreviewed" for item in payload["skipped"])


def test_cleanup_pending_exit_code_3_is_success_and_continues(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    _make_branch(repo, "kwanbum217/first", "feat: 첫 번째")
    _make_branch(repo, "kwanbum217/second", "feat: 두 번째")
    _write_builder_capsule(repo, "task_b1", "kwanbum217/first")
    _write_builder_capsule(repo, "task_b2", "kwanbum217/second")
    first_head = _branch_head(repo, "kwanbum217/first")
    second_head = _branch_head(repo, "kwanbum217/second")
    _write_report(
        repo,
        _write_review_capsule(repo, "task_r1", "task_b1"),
        _pass_report("task_r1", "kwanbum217/first", first_head),
    )
    _write_report(
        repo,
        _write_review_capsule(repo, "task_r2", "task_b2"),
        _pass_report("task_r2", "kwanbum217/second", second_head),
    )
    db_path = _make_db(
        tmp_path,
        [
            _builder_task("task_b1", ".orca/capsules/task_b1/capsule.yaml"),
            _builder_task("task_b2", ".orca/capsules/task_b2/capsule.yaml"),
            _review_task("task_r1", "2026-12-21T01:00:00Z"),
            _review_task("task_r2", "2026-12-21T02:00:00Z"),
        ],
    )
    calls = []

    def fake_merge(repo_path, branch, **kwargs):
        calls.append(branch)
        return subprocess.CompletedProcess(["merge"], 3 if branch.endswith("first") else 0, "", "")

    monkeypatch.setattr(clean_env, "run_merge_chain", fake_merge)

    payload, exit_code = _run(clean_env, repo, db_path)

    assert exit_code == 0
    assert calls == ["kwanbum217/first", "kwanbum217/second"]
    assert [item["exit_code"] for item in payload["merged"]] == [3, 0]
    assert payload["merged"][0]["cleanup_pending"] is True


def test_failure_exit_code_1_stops_remaining_candidates(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    _make_branch(repo, "kwanbum217/first", "feat: 첫 번째")
    _make_branch(repo, "kwanbum217/second", "feat: 두 번째")
    _write_builder_capsule(repo, "task_b1", "kwanbum217/first")
    _write_builder_capsule(repo, "task_b2", "kwanbum217/second")
    first_head = _branch_head(repo, "kwanbum217/first")
    second_head = _branch_head(repo, "kwanbum217/second")
    _write_report(
        repo,
        _write_review_capsule(repo, "task_r1", "task_b1"),
        _pass_report("task_r1", "kwanbum217/first", first_head),
    )
    _write_report(
        repo,
        _write_review_capsule(repo, "task_r2", "task_b2"),
        _pass_report("task_r2", "kwanbum217/second", second_head),
    )
    db_path = _make_db(
        tmp_path,
        [
            _builder_task("task_b1", ".orca/capsules/task_b1/capsule.yaml"),
            _builder_task("task_b2", ".orca/capsules/task_b2/capsule.yaml"),
            _review_task("task_r1", "2026-12-21T01:00:00Z"),
            _review_task("task_r2", "2026-12-21T02:00:00Z"),
        ],
    )
    calls = []
    notices = []

    def fake_merge(repo_path, branch, **kwargs):
        calls.append(branch)
        return subprocess.CompletedProcess(["merge"], 1, "", "게이트 실패")

    monkeypatch.setattr(clean_env, "run_merge_chain", fake_merge)
    monkeypatch.setattr(
        clean_env,
        "send_notification",
        lambda notify, subject, body, run_id=None: (
            notices.append((subject, body)) or {"ok": True, "body": body}
        ),
    )

    payload, exit_code = _run(clean_env, repo, db_path, "--notify", "term_coord")

    assert exit_code == 1
    assert calls == ["kwanbum217/first"]
    assert payload["status"] == "failed"
    assert payload["failures"][0]["exit_code"] == 1
    assert len(notices) == 1
    assert "실패" in notices[0][0]


def test_once_attempts_only_one_merge(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    _make_branch(repo, "kwanbum217/first", "feat: 첫 번째")
    _make_branch(repo, "kwanbum217/second", "feat: 두 번째")
    _write_builder_capsule(repo, "task_b1", "kwanbum217/first")
    _write_builder_capsule(repo, "task_b2", "kwanbum217/second")
    first_head = _branch_head(repo, "kwanbum217/first")
    second_head = _branch_head(repo, "kwanbum217/second")
    _write_report(
        repo,
        _write_review_capsule(repo, "task_r1", "task_b1"),
        _pass_report("task_r1", "kwanbum217/first", first_head),
    )
    _write_report(
        repo,
        _write_review_capsule(repo, "task_r2", "task_b2"),
        _pass_report("task_r2", "kwanbum217/second", second_head),
    )
    db_path = _make_db(
        tmp_path,
        [
            _builder_task("task_b1", ".orca/capsules/task_b1/capsule.yaml"),
            _builder_task("task_b2", ".orca/capsules/task_b2/capsule.yaml"),
            _review_task("task_r1", "2026-12-21T01:00:00Z"),
            _review_task("task_r2", "2026-12-21T02:00:00Z"),
        ],
    )
    calls = []
    monkeypatch.setattr(
        clean_env,
        "run_merge_chain",
        lambda repo_path, branch, **kwargs: (
            calls.append(branch) or subprocess.CompletedProcess(["merge"], 0, "", "")
        ),
    )

    payload, _ = _run(clean_env, repo, db_path, "--once")

    assert calls == ["kwanbum217/first"]
    assert len(payload["merged"]) == 1


def test_dry_run_reports_candidates_without_merging_or_notifying(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    db_path = _setup_single_pass(repo, tmp_path, "kwanbum217/dry")
    calls = []
    notices = []
    monkeypatch.setattr(clean_env, "run_merge_chain", lambda *a, **k: calls.append((a, k)))
    monkeypatch.setattr(
        clean_env,
        "send_notification",
        lambda *a, **k: notices.append((a, k)) or {"ok": True},
    )

    payload, exit_code = _run(clean_env, repo, db_path, "--dry-run", "--notify", "term_coord")

    assert exit_code == 0
    assert calls == []
    assert notices == []
    assert payload["status"] == "dry_run"
    assert payload["candidates"][0]["decision"] == "planned_merge"
    assert payload["candidates"][0]["branch"] == "kwanbum217/dry"


@pytest.mark.parametrize(
    "case, expected_code",
    [
        ("dirty", "dirty_worktree"),
        ("not_on_base", "not_on_base"),
        ("docker", "docker_unavailable"),
        ("busy", "conflicting_process"),
        ("ci", "main_ci_failing"),
    ],
)
def test_precondition_failures_do_nothing(tmp_path, clean_env, monkeypatch, case, expected_code):
    repo = _init_repo(tmp_path)
    db_path = _setup_single_pass(repo, tmp_path, "kwanbum217/precondition")
    calls = []
    monkeypatch.setattr(clean_env, "run_merge_chain", lambda *a, **k: calls.append((a, k)))
    if case == "dirty":
        (repo / "untracked.txt").write_text("dirty", encoding="utf-8")
    elif case == "not_on_base":
        _git(repo, "checkout", "-b", "side")
    elif case == "docker":
        monkeypatch.setattr(clean_env, "check_docker", lambda: False)
    elif case == "busy":
        monkeypatch.setattr(clean_env, "find_busy_processes", lambda: ["123:python pytest tests/"])
    elif case == "ci":
        monkeypatch.setattr(
            clean_env,
            "check_main_ci_failures",
            lambda base="main", workflow="ci.yml": (True, "failure,failure,failure"),
        )

    payload, exit_code = _run(clean_env, repo, db_path)

    assert exit_code == 0
    assert calls == []
    assert payload["status"] == "noop"
    codes = [item["code"] for item in payload["preconditions"]["failures"]]
    assert expected_code in codes
    result_files = [
        path
        for path in (repo / ".cache" / "orca_auto_merge").glob("*.json")
        if path.name != clean_env.NOTIFY_STATE_FILENAME
    ]
    assert len(result_files) == 1
    saved = json.loads(result_files[0].read_text(encoding="utf-8"))
    assert expected_code in [item["code"] for item in saved["preconditions"]["failures"]]


def test_duplicate_lock_is_rejected_then_released(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    db_path = _setup_single_pass(repo, tmp_path, "kwanbum217/lock")
    calls = []
    monkeypatch.setattr(
        clean_env,
        "run_merge_chain",
        lambda repo_path, branch, **kwargs: (
            calls.append(branch) or subprocess.CompletedProcess(["merge"], 0, "", "")
        ),
    )
    held = clean_env.acquire_lock(repo)
    assert held is not None
    try:
        payload, exit_code = _run(clean_env, repo, db_path)
        assert exit_code == 0
        assert calls == []
        assert payload["status"] == "skipped"
        assert payload["reason"] == "lock_held"
        assert payload["preconditions"]["failures"][0]["code"] == "lock_held"
    finally:
        clean_env.release_lock(held)

    payload2, exit_code2 = _run(clean_env, repo, db_path)
    assert exit_code2 == 0
    assert calls == ["kwanbum217/lock"]
    assert payload2["status"] == "completed"


def test_missing_run_id_is_precondition_failure(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    db_path = _setup_single_pass(repo, tmp_path, "kwanbum217/no-run")
    monkeypatch.delenv("ORCA_RUN_ID", raising=False)
    args = clean_env.parse_arguments(["--repo", str(repo), "--orca-db", str(db_path)])
    payload, exit_code = clean_env.process_once(args)
    assert exit_code == 0
    assert payload["status"] == "noop"
    assert payload["preconditions"]["failures"][0]["code"] == "run_id_missing"


def _run_unverifiable_review(tmp_path, clean_env, monkeypatch, *, checklist):
    repo = _init_repo(tmp_path)
    branch = "kwanbum217/auto-no-checklist"
    _make_branch(repo, branch, "feat: 판정 불가 리뷰")
    _write_builder_capsule(repo, "task_builder1", branch)
    report_rel = _write_review_capsule(repo, "task_review1", "task_builder1", checklist=checklist)
    _write_report(
        repo, report_rel, _pass_report("task_review1", branch, _branch_head(repo, branch))
    )
    db_path = _make_db(
        tmp_path,
        [
            _builder_task("task_builder1", ".orca/capsules/task_builder1/capsule.yaml"),
            _review_task("task_review1", "2026-12-21T01:00:00Z"),
        ],
    )
    calls = []
    monkeypatch.setattr(clean_env, "run_merge_chain", lambda *a, **k: calls.append((a, k)))
    payload, exit_code = _run(clean_env, repo, db_path)
    return payload, exit_code, calls


def test_missing_checklist_is_excluded_with_reason(tmp_path, clean_env, monkeypatch):
    payload, exit_code, calls = _run_unverifiable_review(
        tmp_path, clean_env, monkeypatch, checklist=False
    )

    assert exit_code == 0
    assert calls == []
    assert payload["merged"] == []
    review = payload["reviews"][0]
    assert review["verdict"] == "unverifiable"
    assert any("review_checklist" in item for item in review["violations"])
    assert any("review_checklist" in item["reason"] for item in payload["skipped"])


def test_empty_checklist_is_excluded_with_reason(tmp_path, clean_env, monkeypatch):
    payload, exit_code, calls = _run_unverifiable_review(
        tmp_path, clean_env, monkeypatch, checklist="empty"
    )

    assert exit_code == 0
    assert calls == []
    assert payload["merged"] == []
    review = payload["reviews"][0]
    assert review["verdict"] == "unverifiable"
    assert any("체크리스트" in item and "비어" in item for item in review["violations"])
    assert any("checklist" in item["reason"] for item in payload["skipped"])


def test_checklist_parse_failure_is_excluded_with_reason(tmp_path, clean_env, monkeypatch):
    def broken_parse(capsule_text):
        raise ValueError("체크리스트 파싱 실패")

    monkeypatch.setattr(clean_env, "parse_checklist", broken_parse)
    payload, exit_code, calls = _run_unverifiable_review(
        tmp_path, clean_env, monkeypatch, checklist=True
    )

    assert exit_code == 0
    assert calls == []
    assert payload["merged"] == []
    review = payload["reviews"][0]
    assert review["verdict"] == "invalid"
    assert any("파싱 실패" in item for item in review["violations"])
    assert any(item["reason"] == "review_checklist_parse_failed" for item in payload["skipped"])


def test_conflicting_process_heuristics():
    module = _module()
    assert module._looks_like_conflicting_process("python3 scripts/orca_merge_chain.py x")
    assert module._looks_like_conflicting_process("python3 scripts/orca_level1_gate.py --strict")
    assert module._looks_like_conflicting_process("uv run pytest tests/ -q -m 'not slow'")
    assert module._looks_like_conflicting_process("python -m pytest -q")
    assert not module._looks_like_conflicting_process(
        "uv run pytest tests/test_orca_auto_merge_20261221.py -q"
    )
    assert not module._looks_like_conflicting_process("pytest tests/test_x.py::test_single -q")
    assert not module._looks_like_conflicting_process("git status")
    assert not module._looks_like_conflicting_process(
        "/bin/zsh -c uv run python scripts/orca_merge_chain.py --repo ."
    )
    assert not module._looks_like_conflicting_process("grep orca_merge_chain.py scripts/")
    assert module._looks_like_conflicting_process("uv run python scripts/orca_level1_gate.py")


def test_orca_db_is_opened_read_only_and_write_is_rejected(tmp_path, clean_env, monkeypatch):
    db_path = _make_db(
        tmp_path,
        [_builder_task("task_builder1", ".orca/capsules/task_builder1/capsule.yaml")],
    )
    captured: dict[str, object] = {}
    real_connect = sqlite3.connect

    def spy_connect(database, *args, **kwargs):
        captured["database"] = database
        captured["uri"] = kwargs.get("uri")
        return real_connect(database, *args, **kwargs)

    monkeypatch.setattr(clean_env.sqlite3, "connect", spy_connect)

    tasks = clean_env._completed_tasks(db_path, "run_test")

    assert [item["id"] for item in tasks] == ["task_builder1"]
    assert captured["uri"] is True
    assert "mode=ro" in str(captured["database"])
    conn = real_connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("UPDATE tasks SET status = 'failed' WHERE id = 'task_builder1'")
    finally:
        conn.close()
    check = real_connect(db_path)
    try:
        assert check.execute("SELECT status FROM tasks").fetchone()[0] == "completed"
    finally:
        check.close()


def test_notification_failure_keeps_merge_decision_and_exit_code(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    db_path = _setup_single_pass(repo, tmp_path, "kwanbum217/notify-fail")
    monkeypatch.setattr(
        clean_env,
        "run_merge_chain",
        lambda repo_path, branch, **kwargs: subprocess.CompletedProcess(["merge"], 0, "", ""),
    )
    monkeypatch.setattr(
        clean_env,
        "send_notification",
        lambda *args, **kwargs: {"ok": False, "body": "", "error": "알림 실패"},
    )

    payload, exit_code = _run(clean_env, repo, db_path, "--notify", "term_coord")

    assert exit_code == 0
    assert payload["status"] == "completed"
    assert [item["branch"] for item in payload["merged"]] == ["kwanbum217/notify-fail"]
    assert payload["notifications"][0]["ok"] is False


def test_notification_failure_on_merge_failure_keeps_exit_code(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    db_path = _setup_single_pass(repo, tmp_path, "kwanbum217/notify-fail-merge")
    monkeypatch.setattr(
        clean_env,
        "run_merge_chain",
        lambda repo_path, branch, **kwargs: subprocess.CompletedProcess(
            ["merge"], 1, "", "게이트 실패"
        ),
    )
    monkeypatch.setattr(
        clean_env,
        "send_notification",
        lambda *args, **kwargs: {"ok": False, "body": "", "error": "알림 실패"},
    )

    payload, exit_code = _run(clean_env, repo, db_path, "--notify", "term_coord")

    assert exit_code == 1
    assert payload["status"] == "failed"
    assert payload["candidates"][0]["decision"] == "failed"
    assert payload["failures"][0]["exit_code"] == 1
    assert payload["notifications"][0]["ok"] is False


def test_missing_orca_db_fails_with_auto_merge_error_and_releases_lock(
    tmp_path, clean_env, monkeypatch
):
    repo = _init_repo(tmp_path)
    missing_db = tmp_path / "missing.db"
    calls = []
    monkeypatch.setattr(clean_env, "run_merge_chain", lambda *a, **k: calls.append((a, k)))

    payload, exit_code = _run(clean_env, repo, missing_db)

    assert exit_code == 1
    assert calls == []
    assert payload["status"] == "failed"
    assert "Orca DB" in payload["error"]
    assert payload["failures"][0]["reason"] == "orca_db_error"
    handle = clean_env.acquire_lock(repo)
    assert handle is not None
    clean_env.release_lock(handle)


def test_merge_chain_timeout_is_failure(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    db_path = _setup_single_pass(repo, tmp_path, "kwanbum217/timeout")
    real_run = subprocess.run

    def fake_run(argv, *args, **kwargs):
        if any("orca_merge_chain.py" in str(part) for part in argv):
            raise subprocess.TimeoutExpired(argv, clean_env.MERGE_CHAIN_TIMEOUT)
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(clean_env.subprocess, "run", fake_run)

    payload, exit_code = _run(clean_env, repo, db_path)

    assert exit_code == 1
    assert payload["status"] == "failed"
    assert payload["merged"] == []
    candidate = payload["candidates"][0]
    assert candidate["decision"] == "failed"
    assert candidate["reason"] == "merge_chain_failed"
    assert candidate["merge_exit_code"] == 1
    assert payload["failures"][0]["exit_code"] == 1
    assert "timed out" in payload["failures"][0]["detail"]
