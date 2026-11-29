"""2026-11-29 워커 완료 보고 신원 해소 시험.

워커 셸의 ORCA_TERMINAL_HANDLE 이 다른 워커 값을 물려받거나 dispatchId 가
빠져 consumer_fenced 로 거부되던 문제를 다룹니다. 고지문 명령에 실제 값을
채우고, guard 가 Dispatch 시점에 기록한 신원 파일에서 값을 해소하는지
단언합니다.
"""

from __future__ import annotations

import inspect
import json
import os
import stat
from pathlib import Path

import pytest

from scripts.orca_worker_done_guard import FROM_HANDLE_ENV_VAR, resolve_sender_identity


def _write_identity(repo: Path, task_id: str, handle: str, dispatch_id: str) -> Path:
    identity = repo / ".orca" / "dispatch_capabilities" / f"{task_id}.identity"
    identity.parent.mkdir(parents=True, exist_ok=True)
    identity.write_text(
        json.dumps({"handle": handle, "dispatch_id": dispatch_id}) + "\n",
        encoding="utf-8",
    )
    return identity


def _resolve(**kwargs):
    """신원 기록 해소 인자를 받지 못하는 기준 코드에서는 단언 실패로 끝냅니다."""
    try:
        return resolve_sender_identity(**kwargs)
    except TypeError as exc:
        pytest.fail(f"Dispatch 신원 기록 해소 인자를 받지 못했습니다: {exc}")


def _builder_capsule(path: Path, task_id: str = "task_identity") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "schema: ORCA_TASK_CAPSULE_V2\n"
        'version: "2.1.0"\n'
        f'task_id: "{task_id}"\n'
        'role: "builder"\n'
        'return_contract: "ORCA_WORKER_DONE_V2"\n'
        "allowed_write_files:\n"
        '  - "scripts/orca_taskctl.py"\n',
        encoding="utf-8",
    )
    return path


def test_notice_guard_command_carries_assignee_handle_and_dispatch_id(tmp_path: Path):
    """(a) 고지문의 guard 명령에 --from 과 --dispatch-id 실제 값이 들어갑니다."""
    from scripts.orca_taskctl import build_capsule_notice

    capsule = _builder_capsule(tmp_path / ".orca" / "capsules" / "task_identity" / "capsule.yaml")
    assert "assignee_handle" in inspect.signature(build_capsule_notice).parameters

    text = build_capsule_notice(
        capsule,
        report_path=".orca/capsules/task_identity/worker_done.json",
        dispatch_id="ctx_live_1",
        role="builder",
        assignee_handle="term_worker_1",
    )

    assert "scripts/orca_worker_done_guard.py" in text
    assert "--from term_worker_1 --dispatch-id ctx_live_1" in text


def test_identity_file_resolves_dispatch_id_without_argument(tmp_path: Path):
    """(b) identity 파일이 있으면 --dispatch-id 없이도 해소합니다."""
    _write_identity(tmp_path, "task_identity", "term_from_file", "ctx_from_file")

    resolved_from, resolved_dispatch, provenance = _resolve(
        env={},
        task_id="task_identity",
        repo=tmp_path,
    )

    assert resolved_from == "term_from_file"
    assert resolved_dispatch == "ctx_from_file"
    assert any("신원 기록" in line for line in provenance)


def test_identity_file_wins_over_environment_handle(tmp_path: Path):
    """(c) identity 파일 값이 상속된 ORCA_TERMINAL_HANDLE 보다 우선합니다."""
    _write_identity(tmp_path, "task_identity", "term_from_file", "ctx_from_file")

    resolved_from, resolved_dispatch, provenance = _resolve(
        env={FROM_HANDLE_ENV_VAR: "term_inherited"},
        task_id="task_identity",
        repo=tmp_path,
    )
    assert resolved_from == "term_from_file"
    assert resolved_dispatch == "ctx_from_file"
    assert any("term_inherited" in line and "신원 기록" in line for line in provenance)

    explicit_from, explicit_dispatch, _ = _resolve(
        from_handle="term_explicit",
        dispatch_id="ctx_explicit",
        env={FROM_HANDLE_ENV_VAR: "term_inherited"},
        task_id="task_identity",
        repo=tmp_path,
    )
    assert explicit_from == "term_explicit"
    assert explicit_dispatch == "ctx_explicit"


def test_missing_identity_file_keeps_existing_value_error(tmp_path: Path):
    """(d) 파일이 없으면 기존 동작(환경변수 --from, dispatch-id ValueError)을 유지합니다."""
    resolved_from, _, _ = _resolve(
        dispatch_id="ctx_explicit",
        task_id="task_absent",
        repo=tmp_path,
        env={FROM_HANDLE_ENV_VAR: "term_env_only"},
    )
    assert resolved_from == "term_env_only"

    with pytest.raises(ValueError, match="--dispatch-id"):
        _resolve(
            task_id="task_absent",
            repo=tmp_path,
            env={FROM_HANDLE_ENV_VAR: "term_env_only"},
        )


def test_record_dispatch_identity_writes_private_json(tmp_path: Path):
    """S3 기록 도구가 0600 JSON 으로 남기고 guard 가 그 값을 읽습니다."""
    import scripts.orca_taskctl as taskctl

    writer = getattr(taskctl, "record_dispatch_identity", None)
    if writer is None:
        pytest.fail("record_dispatch_identity 기록 도구가 없습니다")

    dest = writer(tmp_path, "task_identity", "term_worker_1", "ctx_live_1")

    assert dest is not None
    assert dest.read_text(encoding="utf-8").strip()
    payload = json.loads(dest.read_text(encoding="utf-8"))
    assert payload == {"handle": "term_worker_1", "dispatch_id": "ctx_live_1"}
    mode = stat.S_IMODE(dest.stat().st_mode)
    if os.name == "posix":
        assert mode == 0o600

    resolved_from, resolved_dispatch, _ = resolve_sender_identity(
        env={},
        task_id="task_identity",
        repo=tmp_path,
    )
    assert resolved_from == "term_worker_1"
    assert resolved_dispatch == "ctx_live_1"
