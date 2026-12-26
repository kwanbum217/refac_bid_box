"""scripts/orca_auto_merge.py 알림 축소 시험.

선행 조건 미충족 noop 이 반복될 때 같은 알림이 매 회차 전송되지 않고,
병합 성공·병합 실패·직전 상태 변화에서만 알림이 가는지 확인합니다.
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


def _make_branch(repo: Path, branch: str, subject: str) -> None:
    _git(repo, "checkout", "-b", branch)
    (repo / "src" / "app.py").write_text(f"print('{branch}')\n", encoding="utf-8")
    _git(repo, "add", "src/app.py")
    _git(repo, "commit", "-m", subject)
    _git(repo, "checkout", "main")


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


def _builder_task(builder_id: str, capsule_rel: str) -> dict:
    return {
        "id": builder_id,
        "task_title": f"빌더 {builder_id}",
        "spec": f"정본 사양(Capsule): 현재 작업 디렉터리의 {capsule_rel} 입니다.",
        "status": "completed",
        "completed_at": "2026-12-21T00:30:00Z",
        "created_at": "2026-12-21T00:10:00Z",
    }


def _review_task(review_id: str, completed_at: str) -> dict:
    return {
        "id": review_id,
        "task_title": f"리뷰 {review_id}",
        "spec": (
            f"정본 사양(Capsule): 현재 작업 디렉터리의 .orca/capsules/{review_id}/capsule.yaml 입니다."
        ),
        "status": "completed",
        "completed_at": completed_at,
        "created_at": "2026-12-21T00:20:00Z",
    }


def _setup_single_pass(repo: Path, tmp_path: Path, branch: str) -> Path:
    _make_branch(repo, branch, "feat: 자동 병합 시험")
    builder_id = "task_builder1"
    review_id = "task_review1"
    capsule = repo / ".orca" / "capsules" / builder_id / "capsule.yaml"
    capsule.parent.mkdir(parents=True, exist_ok=True)
    capsule.write_text(
        "\n".join(
            [
                "version: 2",
                f"task_id: {builder_id}",
                "role: builder",
                f"report_path: .orca/reports/{builder_id}.json",
                "objective: >",
                f"  브랜치 {branch} 를 만든다.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    head = _git(repo, "rev-parse", "--verify", f"refs/heads/{branch}").stdout.strip()
    _write_report(
        repo,
        f".orca/reports/{builder_id}.json",
        {
            "schema": "ORCA_WORKER_DONE_V2",
            "version": "2.1.0",
            "task_id": builder_id,
            "status": "succeeded",
            "branch": branch,
            "commit": head,
        },
    )
    review_capsule = repo / ".orca" / "capsules" / review_id / "capsule.yaml"
    review_capsule.parent.mkdir(parents=True, exist_ok=True)
    review_capsule.write_text(
        "\n".join(
            [
                "version: 2",
                f"task_id: {review_id}",
                "role: reviewer",
                f"review_target_task_id: {builder_id}",
                f"report_path: .orca/reports/{review_id}.json",
                "objective: >",
                "  브랜치 리뷰를 판정한다.",
                "review_checklist:",
                "  - id: C1",
                "    question: 결함이 있는가?",
                "    defect_when: yes",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    _write_report(repo, f".orca/reports/{review_id}.json", _pass_report(review_id, branch, head))
    return _make_db(
        tmp_path,
        [
            _builder_task(builder_id, f".orca/capsules/{builder_id}/capsule.yaml"),
            _review_task(review_id, "2026-12-21T01:00:00Z"),
        ],
    )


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


def _capture_notices(clean_env, monkeypatch):
    notices: list[tuple[str, str, str, str | None]] = []

    def fake_notify(notify, subject, body, run_id=None):
        notices.append((notify, subject, body, run_id))
        return {"ok": True, "body": body}

    monkeypatch.setattr(clean_env, "send_notification", fake_notify)
    return notices


def test_repeated_precondition_noop_notifies_only_once(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    db_path = _make_db(tmp_path, [])
    notices = _capture_notices(clean_env, monkeypatch)
    monkeypatch.setattr(clean_env, "check_docker", lambda: False)

    first, exit1 = _run(clean_env, repo, db_path, "--notify", "term_coord")
    second, exit2 = _run(clean_env, repo, db_path, "--notify", "term_coord")

    assert exit1 == 0
    assert exit2 == 0
    assert first["status"] == "noop"
    assert second["status"] == "noop"
    assert len(first["notifications"]) == 1
    assert len(second["notifications"]) == 0
    assert len(notices) == 1
    state = json.loads(clean_env.notify_state_path(repo).read_text(encoding="utf-8"))
    assert state["state"] == "preconditions_failed:docker_unavailable"


def test_changed_precondition_codes_notify_again(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    db_path = _make_db(tmp_path, [])
    notices = _capture_notices(clean_env, monkeypatch)
    monkeypatch.setattr(clean_env, "check_docker", lambda: False)

    _run(clean_env, repo, db_path, "--notify", "term_coord")
    monkeypatch.setattr(clean_env, "find_busy_processes", lambda: ["123:python pytest tests/"])
    second, _ = _run(clean_env, repo, db_path, "--notify", "term_coord")
    third, _ = _run(clean_env, repo, db_path, "--notify", "term_coord")

    assert len(second["notifications"]) == 1
    assert len(third["notifications"]) == 0
    assert len(notices) == 2
    assert "conflicting_process" in notices[1][2]
    assert "conflicting_process" not in notices[0][2]
    assert "직전 상태" in notices[1][2]
    assert "\n" not in notices[1][2]


def test_recovery_from_precondition_failure_notifies_then_suppresses(
    tmp_path, clean_env, monkeypatch
):
    repo = _init_repo(tmp_path)
    db_path = _make_db(tmp_path, [])
    notices = _capture_notices(clean_env, monkeypatch)
    monkeypatch.setattr(clean_env, "check_docker", lambda: False)

    _run(clean_env, repo, db_path, "--notify", "term_coord")
    monkeypatch.setattr(clean_env, "check_docker", lambda: True)
    recovered, exit_code = _run(clean_env, repo, db_path, "--notify", "term_coord")
    steady, _ = _run(clean_env, repo, db_path, "--notify", "term_coord")

    assert exit_code == 0
    assert recovered["status"] == "noop"
    assert len(recovered["notifications"]) == 1
    assert len(steady["notifications"]) == 0
    assert notices[1][1] == "auto_merge 상태 변경: 정상"
    assert "직전 상태" in notices[1][2]
    state = json.loads(clean_env.notify_state_path(repo).read_text(encoding="utf-8"))
    assert state["state"] == "ok"


def test_corrupt_state_file_notifies_fail_open_and_heals(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    db_path = _make_db(tmp_path, [])
    notices = _capture_notices(clean_env, monkeypatch)
    state_path = clean_env.notify_state_path(repo)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text("{broken", encoding="utf-8")
    monkeypatch.setattr(clean_env, "check_docker", lambda: False)

    payload, _ = _run(clean_env, repo, db_path, "--notify", "term_coord")

    assert len(payload["notifications"]) == 1
    assert len(notices) == 1
    assert "손상" in notices[0][2]
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["state"] == "preconditions_failed:docker_unavailable"

    second, _ = _run(clean_env, repo, db_path, "--notify", "term_coord")
    assert len(second["notifications"]) == 0


def test_failed_notification_does_not_advance_state(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    db_path = _make_db(tmp_path, [])
    monkeypatch.setattr(clean_env, "check_docker", lambda: False)
    results = iter(
        [
            {"ok": False, "body": "", "error": "알림 실패"},
            {"ok": True, "body": "전송"},
        ]
    )
    sent: list[str] = []

    def fake_notify(notify, subject, body, run_id=None):
        sent.append(body)
        return next(results)

    monkeypatch.setattr(clean_env, "send_notification", fake_notify)

    first, _ = _run(clean_env, repo, db_path, "--notify", "term_coord")
    assert first["notifications"][0]["ok"] is False
    assert not clean_env.notify_state_path(repo).exists()

    second, _ = _run(clean_env, repo, db_path, "--notify", "term_coord")
    assert len(second["notifications"]) == 1
    assert second["notifications"][0]["ok"] is True
    assert len(sent) == 2
    assert clean_env.notify_state_path(repo).exists()


def test_merge_success_always_notifies_and_state_is_ok(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    db_path = _setup_single_pass(repo, tmp_path, "kwanbum217/auto-pass")
    notices = _capture_notices(clean_env, monkeypatch)
    monkeypatch.setattr(
        clean_env,
        "run_merge_chain",
        lambda *a, **k: subprocess.CompletedProcess(["merge"], 0, "", ""),
    )

    payload, exit_code = _run(clean_env, repo, db_path, "--notify", "term_coord", "--once")

    assert exit_code == 0
    assert payload["status"] == "completed"
    assert len(notices) == 1
    assert "병합 완료" in notices[0][1]
    state = json.loads(clean_env.notify_state_path(repo).read_text(encoding="utf-8"))
    assert state["state"] == "ok"

    should, reason, _ = clean_env.should_notify_result(payload, "ok", "ok")
    assert should is True
    assert reason == "merged"


def test_repeated_merge_failure_always_notifies(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    db_path = _setup_single_pass(repo, tmp_path, "kwanbum217/auto-fail-merge")
    notices = _capture_notices(clean_env, monkeypatch)
    monkeypatch.setattr(
        clean_env,
        "run_merge_chain",
        lambda *a, **k: subprocess.CompletedProcess(["merge"], 1, "", "게이트 실패"),
    )

    first, exit1 = _run(clean_env, repo, db_path, "--notify", "term_coord", "--once")
    second, exit2 = _run(
        clean_env,
        repo,
        db_path,
        "--notify",
        "term_coord",
        "--once",
        "--retry-branch",
        "kwanbum217/auto-fail-merge",
    )

    assert exit1 == 1
    assert exit2 == 1
    assert first["status"] == "failed"
    assert second["status"] == "failed"
    assert len(first["notifications"]) == 1
    assert len(second["notifications"]) == 1
    assert len(notices) == 2
    state = json.loads(clean_env.notify_state_path(repo).read_text(encoding="utf-8"))
    assert state["state"] == "failed:merge_chain_failed"


def test_dry_run_does_not_write_state_or_notify(tmp_path, clean_env, monkeypatch):
    repo = _init_repo(tmp_path)
    db_path = _make_db(tmp_path, [])
    notices = _capture_notices(clean_env, monkeypatch)

    payload, exit_code = _run(clean_env, repo, db_path, "--dry-run", "--notify", "term_coord")

    assert exit_code == 0
    assert payload["status"] == "dry_run"
    assert notices == []
    assert not clean_env.notify_state_path(repo).exists()
