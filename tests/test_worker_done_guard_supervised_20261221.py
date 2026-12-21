"""scripts/orca_worker_done_guard.py 감독 워커 capability 우회 시험.

worker-start 감독 워커가 capability 토큰 없이 worker_done 을 보낼 때
orca orchestration worker-show 로 자기 Dispatch 가 감독 워커임을 확인할 수 있으면
전송하고, 확인할 수 없으면 기존처럼 거부하는지 확인합니다.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from scripts.orca_worker_done_guard import main


def _write_capsule(path: Path, task_id: str = "task_sample") -> None:
    path.write_text(
        "schema: ORCA_TASK_CAPSULE_V2\n"
        'version: "2.1.0"\n'
        f'task_id: "{task_id}"\n'
        'role: "builder"\n'
        "allowed_read_files:\n"
        '  - "src/app.py"\n'
        "allowed_write_files:\n"
        '  - "src/app.py"\n',
        encoding="utf-8",
    )


def _write_report(path: Path, *, task_id: str = "task_sample") -> None:
    payload = {
        "schema": "ORCA_WORKER_DONE_V2",
        "version": "2.1.0",
        "task_id": task_id,
        "status": "succeeded",
        "branch": "feat-branch",
        "commit": "abc1234",
        "commit_count": 1,
        "changed_files": ["src/app.py"],
        "read_files": ["src/app.py"],
        "verification": [
            {
                "command": "uv run pytest tests/test_sample.py -q",
                "result": "1 passed",
                "exit_code": 0,
                "executed": True,
            }
        ],
        "verdict": "candidate",
        "blocking_issues": [],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _stub_guard(monkeypatch) -> list[dict]:
    captured_send: list[dict] = []
    monkeypatch.setattr(
        "scripts.orca_worker_done_guard.verify_commit_exists",
        lambda repo, sha: (True, "OK"),
    )
    monkeypatch.setattr(
        "scripts.orca_worker_done_guard.verify_changed_files_match",
        lambda repo, base, branch, files: (True, "OK"),
    )
    monkeypatch.setattr(
        "scripts.orca_worker_done_guard.execute_orca_send",
        lambda **kwargs: (captured_send.append(kwargs), (0, "ok", ""))[1],
    )
    return captured_send


def _guard_argv(
    cap: Path,
    report: Path,
    repo: Path,
    *,
    capability: str | None = None,
) -> list[str]:
    argv = [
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
    ]
    if capability is not None:
        argv.extend(["--dispatch-capability", capability])
    return argv


def _stub_worker_show(monkeypatch, result: object, *, returncode: int = 0, stderr: str = ""):
    stdout = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
    monkeypatch.setattr(
        "scripts.orca_worker_done_guard.run_orca_worker_show",
        lambda dispatch_id, timeout=30: (returncode, stdout, stderr),
    )


def test_supervised_worker_dispatch_allows_send_without_capability(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    cap = tmp_path / "capsule.yaml"
    report = tmp_path / "worker_done.json"
    _write_capsule(cap)
    _write_report(report)
    captured_send = _stub_guard(monkeypatch)
    _stub_worker_show(
        monkeypatch,
        {
            "ok": True,
            "result": {
                "dispatchId": "ctx_456",
                "taskId": "task_sample",
                "state": "ready",
                "terminal": "term_123",
            },
        },
    )

    code = main(_guard_argv(cap, report, tmp_path))
    captured = capsys.readouterr()

    assert code == 0
    assert len(captured_send) == 1
    assert captured_send[0]["dispatch_capability"] == ""
    assert "감독 워커" in captured.out


def test_unsupervised_dispatch_is_rejected_without_capability(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    cap = tmp_path / "capsule.yaml"
    report = tmp_path / "worker_done.json"
    _write_capsule(cap)
    _write_report(report)
    captured_send = _stub_guard(monkeypatch)
    _stub_worker_show(
        monkeypatch,
        {
            "ok": True,
            "result": {
                "dispatchId": "ctx_456",
                "taskId": "task_sample",
                "state": "unsupervised",
                "terminal": "term_123",
            },
        },
    )

    code = main(_guard_argv(cap, report, tmp_path))
    captured = capsys.readouterr()

    assert code == 2
    assert captured_send == []
    assert "dispatch capability" in captured.err
    assert "감독 워커" in captured.err


@pytest.mark.parametrize(
    "result,returncode,stderr",
    [
        ("", 1, "orca: command failed"),
        ("not-json", 0, ""),
        ({"ok": False, "error": "not found"}, 0, ""),
        (
            {
                "ok": True,
                "result": {
                    "dispatchId": "ctx_other",
                    "taskId": "task_sample",
                    "state": "ready",
                    "terminal": "term_123",
                },
            },
            0,
            "",
        ),
        (
            {
                "ok": True,
                "result": {
                    "dispatchId": "ctx_456",
                    "taskId": "task_other",
                    "state": "ready",
                    "terminal": "term_123",
                },
            },
            0,
            "",
        ),
        (
            {
                "ok": True,
                "result": {
                    "dispatchId": "ctx_456",
                    "taskId": "task_sample",
                    "state": "ready",
                    "terminal": "term_other",
                },
            },
            0,
            "",
        ),
    ],
)
def test_unconfirmable_worker_show_is_rejected_fail_closed(
    tmp_path: Path, monkeypatch, capsys, result, returncode, stderr
) -> None:
    cap = tmp_path / "capsule.yaml"
    report = tmp_path / "worker_done.json"
    _write_capsule(cap)
    _write_report(report)
    captured_send = _stub_guard(monkeypatch)
    _stub_worker_show(monkeypatch, result, returncode=returncode, stderr=stderr)

    code = main(_guard_argv(cap, report, tmp_path))
    captured = capsys.readouterr()

    assert code == 2
    assert captured_send == []
    assert "dispatch capability" in captured.err


def test_explicit_capability_skips_worker_show(tmp_path: Path, monkeypatch) -> None:
    cap = tmp_path / "capsule.yaml"
    report = tmp_path / "worker_done.json"
    _write_capsule(cap)
    _write_report(report)
    captured_send = _stub_guard(monkeypatch)

    def fail_worker_show(dispatch_id, timeout=30):
        raise AssertionError("capability 가 있으면 worker-show 를 호출하지 않습니다")

    monkeypatch.setattr("scripts.orca_worker_done_guard.run_orca_worker_show", fail_worker_show)

    code = main(_guard_argv(cap, report, tmp_path, capability="dcap_gate001"))

    assert code == 0
    assert len(captured_send) == 1
    assert captured_send[0]["dispatch_capability"] == "dcap_gate001"


def test_run_orca_worker_show_uses_fixed_worker_show_arguments(monkeypatch) -> None:
    import scripts.orca_worker_done_guard as guard

    captured: list[list[str]] = []

    def fake_run(argv, **kwargs):
        captured.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, '{"ok": true, "result": {}}', "")

    monkeypatch.setattr(guard.subprocess, "run", fake_run)

    code, stdout, _stderr = guard.run_orca_worker_show("ctx_456")

    assert code == 0
    assert stdout.startswith("{")
    assert captured[0][-5:] == [
        "orchestration",
        "worker-show",
        "--dispatch",
        "ctx_456",
        "--json",
    ]
