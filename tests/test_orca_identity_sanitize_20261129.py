"""2026-11-29 워커 신원 오염 방지 시험.

상주 opencode 서비스가 pi 워커 터미널 환경을 물려주면, 워커 셸의
ORCA_TERMINAL_HANDLE 이 다른 워커를 가리킨 채 worker_done 이 나갑니다.
가드는 Dispatch 신원 기록으로 --from 과 자식 프로세스 환경을 확정하고,
런처는 opencode 워커에 쓰이지 않는 pi 환경변수를 자식에게 넘기지 않아야
합니다.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

FROM_ENV = "ORCA_TERMINAL_HANDLE"


def _write_capsule(
    path: Path,
    task_id: str = "task_identity",
    assignee: str | None = None,
) -> Path:
    lines = [
        "schema: ORCA_TASK_CAPSULE_V2",
        'version: "2.1.0"',
        f'task_id: "{task_id}"',
        'role: "builder"',
        'return_contract: "ORCA_WORKER_DONE_V2"',
        "allowed_write_files:",
        '  - "scripts/orca_worker_done_guard.py"',
    ]
    if assignee is not None:
        lines.append(f'assignee: "{assignee}"')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _write_identity(repo: Path, task_id: str, handle: str, dispatch_id: str) -> Path:
    identity = repo / ".orca" / "dispatch_capabilities" / f"{task_id}.identity"
    identity.parent.mkdir(parents=True, exist_ok=True)
    identity.write_text(
        json.dumps({"handle": handle, "dispatch_id": dispatch_id}) + "\n",
        encoding="utf-8",
    )
    return identity


def _capture_orca_calls(monkeypatch: pytest.MonkeyPatch):
    """가드의 orca 하위 프로세스 호출을 가로채 argv 와 환경을 기록합니다."""
    from scripts import orca_worker_done_guard as guard

    calls: list[dict[str, object]] = []

    class Completed:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, **kwargs):
        calls.append(
            {
                "cmd": [str(part) for part in cmd],
                "env": dict(kwargs.get("env") or {}),
            }
        )
        return Completed()

    monkeypatch.setattr(guard.subprocess, "run", fake_run)
    return guard, calls


def _patch_validation(monkeypatch: pytest.MonkeyPatch, guard, task_id: str) -> None:
    def fake_validate(**kwargs):
        return True, [], {"task_id": task_id}

    monkeypatch.setattr(guard, "validate_worker_done", fake_validate)


def _guard_args(tmp_path: Path, capsule: Path) -> list[str]:
    return [
        "--capsule",
        str(capsule),
        "--report",
        str(tmp_path / "worker_done.json"),
        "--repo",
        str(tmp_path / "repo"),
        "--send",
        "--dispatch-capability",
        "dcap_identity_test",
        "--json",
    ]


def test_guard_child_env_and_from_use_dispatch_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """(a) 남의 환경 핸들이 있어도 기록 값으로 --from 과 자식 환경을 맞춥니다."""
    guard, calls = _capture_orca_calls(monkeypatch)
    _patch_validation(monkeypatch, guard, "task_identity")
    capsule = _write_capsule(tmp_path / ".orca" / "capsules" / "task_identity" / "capsule.yaml")
    repo = tmp_path / "repo"
    _write_identity(repo, "task_identity", "term_record", "ctx_record")
    monkeypatch.setenv(FROM_ENV, "term_other_worker")

    code = guard.main(_guard_args(tmp_path, capsule))

    assert code == 0
    assert len(calls) == 1
    cmd = calls[0]["cmd"]
    assert cmd[cmd.index("--from") + 1] == "term_record"
    assert cmd[cmd.index("--dispatch-id") + 1] == "ctx_record"
    assert calls[0]["env"][FROM_ENV] == "term_record"
    err = capsys.readouterr().err
    assert "term_other_worker" in err
    assert "term_record" in err


def test_guard_rejects_env_handle_not_matching_capsule_assignee(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
):
    """(b) 기록이 없고 환경 핸들이 Capsule assignee 와 다르면 보내지 않습니다."""
    guard, calls = _capture_orca_calls(monkeypatch)
    _patch_validation(monkeypatch, guard, "task_identity")
    capsule = _write_capsule(
        tmp_path / ".orca" / "capsules" / "task_identity" / "capsule.yaml",
        assignee="term_owner",
    )
    monkeypatch.setenv(FROM_ENV, "term_other_worker")

    code = guard.main(_guard_args(tmp_path, capsule))

    assert code == 2
    assert calls == []
    err = capsys.readouterr().err
    assert "term_other_worker" in err
    assert "term_owner" in err


def test_launcher_env_drops_pi_variables_and_keeps_worker_tokens():
    """(c) 런처 환경에서 PI_*, ORCA_PI_* 만 사라지고 워커 핸들·토큰은 남습니다."""
    from scripts import orca_worker_launch_common as common

    env = {
        FROM_ENV: "term_other_worker",
        "PI_ORCA_WORKER": "1",
        "PI_KEY": "secret",
        "ORCA_PI_STATUS_OWNED": "1",
        "ORCA_AGENT_LAUNCH_TOKEN": "keep-token",
        "ORCA_WORKTREE_ID": "wt-1",
        "PATH": "/usr/bin",
    }

    resolved = common.apply_worker_handle(env, "term_worker")

    assert resolved[FROM_ENV] == "term_worker"
    assert [key for key in resolved if key.startswith(("PI_", "ORCA_PI_"))] == []
    assert resolved["ORCA_AGENT_LAUNCH_TOKEN"] == "keep-token"  # noqa: S105 - 워커 토큰 보존 여부만 확인
    assert resolved["ORCA_WORKTREE_ID"] == "wt-1"
    assert resolved["PATH"] == "/usr/bin"


def test_opencode_build_env_drops_pi_variables():
    """(c) opencode build_env 도 단발 경로에서 pi 변수를 넘기지 않습니다."""
    from scripts.orca_opencode_launch import build_env

    env = {
        FROM_ENV: "term_worker",
        "PI_TITLE_MARKER": "1",
        "ORCA_PI_TITLE_MARKER_OWNED": "1",
        "ORCA_AGENT_LAUNCH_TOKEN": "keep-token",
    }

    built = build_env(dict(env), "openai/gpt-identity-test", one_shot=True)

    assert built[FROM_ENV] == "term_worker"
    assert [key for key in built if key.startswith(("PI_", "ORCA_PI_"))] == []
    assert built["ORCA_AGENT_LAUNCH_TOKEN"] == "keep-token"  # noqa: S105 - 워커 토큰 보존 여부만 확인


def test_taskctl_records_capsule_assignee(tmp_path: Path):
    """Capsule assignee 기록 도구가 추가와 교체를 모두 처리합니다."""
    import scripts.orca_taskctl as taskctl
    from scripts.orca_contract import parse_capsule_scalar

    updater = getattr(taskctl, "set_capsule_assignee", None)
    if updater is None:
        pytest.fail("set_capsule_assignee 기록 도구가 없습니다")

    original = 'schema: ORCA_TASK_CAPSULE_V2\ntask_id: "task_identity"\n'
    once = updater(original, "term_owner")
    assert parse_capsule_scalar(once, "assignee") == "term_owner"

    twice = updater(once, "term_new_owner")
    assert parse_capsule_scalar(twice, "assignee") == "term_new_owner"
    assert twice.count("assignee:") == 1

    capsule_file = tmp_path / "capsule.yaml"
    capsule_file.write_text(original, encoding="utf-8")
    written = taskctl.record_capsule_assignee(capsule_file, "term_owner")
    assert written == capsule_file
    assert (
        parse_capsule_scalar(capsule_file.read_text(encoding="utf-8"), "assignee") == "term_owner"
    )
