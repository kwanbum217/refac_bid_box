from __future__ import annotations

import json
import subprocess
from pathlib import Path

from scripts.orca_worker_done_guard import main

ESCALATION_HINT = "status 를 failed 로 바꾸거나 --type escalation"


def _write_capsule(path: Path, task_id: str = "task_sample") -> None:
    content = (
        "schema: ORCA_TASK_CAPSULE_V2\n"
        'version: "2.1.0"\n'
        f'task_id: "{task_id}"\n'
        'role: "builder"\n'
        "allowed_read_files:\n"
        '  - "src/app.py"\n'
        "allowed_write_files:\n"
        '  - "src/app.py"\n'
    )
    path.write_text(content, encoding="utf-8")


def _write_report(
    path: Path,
    *,
    task_id: str = "task_sample",
    status: str = "succeeded",
    verification: list[dict] | None = None,
) -> None:
    if verification is None:
        verification = [
            {
                "command": "uv run pytest tests/test_sample.py -q",
                "result": "1 passed",
                "exit_code": 0,
                "executed": True,
            }
        ]
    payload = {
        "schema": "ORCA_WORKER_DONE_V2",
        "version": "2.1.0",
        "task_id": task_id,
        "status": status,
        "branch": "feat-branch",
        "commit": "abc1234",
        "commit_count": 1,
        "changed_files": ["src/app.py"],
        "read_files": ["src/app.py"],
        "verification": verification,
        "verdict": "candidate",
        "blocking_issues": [],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _stub_repo(monkeypatch) -> None:
    monkeypatch.setattr(
        "scripts.orca_worker_done_guard.verify_commit_exists",
        lambda repo, sha: (True, "OK"),
    )
    monkeypatch.setattr(
        "scripts.orca_worker_done_guard.verify_changed_files_match",
        lambda repo, base, branch, files: (True, "OK"),
    )


def _stub_send(monkeypatch, captured_send: list[dict]) -> None:
    monkeypatch.setattr(
        "scripts.orca_worker_done_guard.execute_orca_send",
        lambda **kwargs: (captured_send.append(kwargs), (0, "ok", ""))[1],
    )


def _guard_argv(cap: Path, report: Path, repo: Path) -> list[str]:
    return [
        "--capsule",
        str(cap),
        "--report",
        str(report),
        "--repo",
        str(repo),
        "--send",
        "--from",
        "term_123",
        "--dispatch-id",
        "ctx_456",
        "--dispatch-capability",
        "dcap_gate001",
    ]


def _init_git_repo(repo: Path) -> str:
    subprocess.run(  # noqa: S603
        ["git", "init", "-q", str(repo)],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    )
    (repo / "app.py").write_text("print('ok')\n", encoding="utf-8")
    subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), "add", "app.py"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(  # noqa: S603
        [  # noqa: S607
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=tester",
            "-c",
            "user.email=tester@example.com",
            "commit",
            "-q",
            "-m",
            "init",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    proc = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), "rev-parse", "HEAD^{tree}"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def test_failed_verification_blocks_success_report(tmp_path: Path, monkeypatch, capsys) -> None:
    """성공 보고인데 verification exit_code 가 0 이 아니면 종료 코드 2 로 거부합니다."""
    cap = tmp_path / "capsule.yaml"
    report = tmp_path / "worker_done.json"
    _write_capsule(cap)
    _write_report(
        report,
        verification=[
            {
                "command": "uv run pytest tests/broken.py -q",
                "result": "1 failed, 0 passed",
                "exit_code": 1,
                "executed": True,
            }
        ],
    )
    _stub_repo(monkeypatch)
    captured_send: list[dict] = []
    _stub_send(monkeypatch, captured_send)

    code = main(_guard_argv(cap, report, tmp_path))
    captured = capsys.readouterr()

    assert code == 2
    assert len(captured_send) == 0
    assert "uv run pytest tests/broken.py -q" in captured.err
    assert "exit_code" in captured.err
    assert "1 failed, 0 passed" in captured.err


def test_not_executed_verification_blocks_success_report(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """executed 가 false 인 verification 항목은 성공 보고 전송을 거부합니다."""
    cap = tmp_path / "capsule.yaml"
    report = tmp_path / "worker_done.json"
    _write_capsule(cap)
    _write_report(
        report,
        verification=[
            {
                "command": "uv run pytest tests/skipped_exec.py -q",
                "result": "게이트 3 허용 목록 거부 - 실행하지 않음",
                "exit_code": 0,
                "executed": False,
            }
        ],
    )
    _stub_repo(monkeypatch)
    captured_send: list[dict] = []
    _stub_send(monkeypatch, captured_send)

    code = main(_guard_argv(cap, report, tmp_path))
    captured = capsys.readouterr()

    assert code == 2
    assert len(captured_send) == 0
    assert "uv run pytest tests/skipped_exec.py -q" in captured.err
    assert "executed" in captured.err


def test_failed_status_report_is_allowed(tmp_path: Path, monkeypatch, capsys) -> None:
    """실패·차단 status 보고는 failed verification 이 있어도 전송을 허용합니다."""
    cap = tmp_path / "capsule.yaml"
    report = tmp_path / "worker_done.json"
    _write_capsule(cap)
    _write_report(
        report,
        status="failed",
        verification=[
            {
                "command": "uv run pytest tests/broken.py -q",
                "result": "1 failed, 0 passed",
                "exit_code": 1,
                "executed": True,
            }
        ],
    )
    _stub_repo(monkeypatch)
    captured_send: list[dict] = []
    _stub_send(monkeypatch, captured_send)

    code = main(_guard_argv(cap, report, tmp_path))

    assert code == 0
    assert len(captured_send) == 1


def test_tree_mismatch_blocks_success_report(tmp_path: Path, monkeypatch, capsys) -> None:
    """검증 뒤 HEAD tree 가 바뀐 성공 보고는 거부하고 재실행을 안내합니다."""
    _init_git_repo(tmp_path)
    cap = tmp_path / "capsule.yaml"
    report = tmp_path / "worker_done.json"
    _write_capsule(cap)
    _write_report(
        report,
        verification=[
            {
                "command": "uv run pytest tests/test_sample.py -q",
                "result": "1 passed",
                "exit_code": 0,
                "executed": True,
                "tree": "0" * 40,
            }
        ],
    )
    _stub_repo(monkeypatch)
    captured_send: list[dict] = []
    _stub_send(monkeypatch, captured_send)

    code = main(_guard_argv(cap, report, tmp_path))
    captured = capsys.readouterr()

    assert code == 2
    assert len(captured_send) == 0
    assert "orca_run_verification.py" in captured.err
    assert "tree" in captured.err


def test_legacy_verification_without_tree_warns_and_passes(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """tree 가 없는 옛 형식 verification 은 거부 대신 경고만 남깁니다."""
    cap = tmp_path / "capsule.yaml"
    report = tmp_path / "worker_done.json"
    _write_capsule(cap)
    _write_report(
        report,
        verification=[
            {
                "command": "uv run pytest tests/test_sample.py -q",
                "result": "1 passed",
                "exit_code": 0,
                "executed": True,
            }
        ],
    )
    _stub_repo(monkeypatch)
    captured_send: list[dict] = []
    _stub_send(monkeypatch, captured_send)

    code = main(_guard_argv(cap, report, tmp_path))
    captured = capsys.readouterr()

    assert code == 0
    assert len(captured_send) == 1
    assert "tree" in captured.err


def test_three_rejections_escalation_hint_and_pass_clears_counter(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """3회째 거부부터 escalation 안내로 바뀌고 통과하면 카운터를 지웁니다."""
    cap = tmp_path / "capsule.yaml"
    report = tmp_path / "worker_done.json"
    _write_capsule(cap)
    failing_entry = [
        {
            "command": "uv run pytest tests/broken.py -q",
            "result": "1 failed, 0 passed",
            "exit_code": 1,
            "executed": True,
        }
    ]
    _write_report(report, verification=failing_entry)
    _stub_repo(monkeypatch)
    captured_send: list[dict] = []
    _stub_send(monkeypatch, captured_send)
    counter = tmp_path / ".orca" / "capsules" / "task_sample" / "done_guard_attempts.json"

    first = main(_guard_argv(cap, report, tmp_path))
    first_err = capsys.readouterr().err
    second = main(_guard_argv(cap, report, tmp_path))
    second_err = capsys.readouterr().err
    third = main(_guard_argv(cap, report, tmp_path))
    third_err = capsys.readouterr().err

    assert first == 2
    assert second == 2
    assert third == 2
    assert ESCALATION_HINT not in first_err
    assert ESCALATION_HINT not in second_err
    assert ESCALATION_HINT in third_err
    assert counter.is_file()
    assert json.loads(counter.read_text(encoding="utf-8"))["attempts"] >= 3
    assert len(captured_send) == 0

    _write_report(
        report,
        verification=[
            {
                "command": "uv run pytest tests/test_sample.py -q",
                "result": "1 passed",
                "exit_code": 0,
                "executed": True,
            }
        ],
    )
    passed = main(_guard_argv(cap, report, tmp_path))
    capsys.readouterr()

    assert passed == 0
    assert len(captured_send) == 1
    assert not counter.exists()
