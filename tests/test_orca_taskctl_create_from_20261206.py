from __future__ import annotations

import json
from pathlib import Path

CAPSULE_PATHS = [
    ".orca/capsules/task_judge_autopilot_orca_sender_20261206/capsule.yaml",
]
SENDER_HANDLE = "term_sender_20261206"
INTENT_BODY = """role: builder
objective: >
  판정 규칙 후보를 반영한다.
scope:
  - scripts/judge_autopilot.py
required_write_files:
  - scripts/judge_autopilot.py
acceptance:
  - 후보가 규칙 표에 반영된다.
"""


def _intent(tmp_path: Path) -> Path:
    intent_path = tmp_path / "intent.yaml"
    intent_path.write_text(INTENT_BODY, encoding="utf-8")
    return intent_path


def test_create_forwards_sender_handle_to_task_create(tmp_path: Path, monkeypatch: object) -> None:
    from scripts.orca_taskctl import main

    intent_path = _intent(tmp_path)
    capsule_dir = tmp_path / "capsules"
    captured: list[list[str]] = []

    def fake_run_command(cmd: list[str], cwd: Path | None = None, timeout: int = 30):
        captured.append(list(cmd))
        return 0, json.dumps({"ok": True, "result": {"taskId": "task_created_20261206"}}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", fake_run_command)
    monkeypatch.setattr("scripts.orca_taskctl.verify_skill_receipt", lambda: {"ok": True})
    monkeypatch.chdir(tmp_path)

    code = main(
        [
            "create",
            "--intent",
            str(intent_path),
            "--run-id",
            "run_20261206",
            "--capsule-dir",
            str(capsule_dir),
            "--from",
            SENDER_HANDLE,
            "--json",
        ]
    )

    assert code == 0
    task_creates = [cmd for cmd in captured if "task-create" in cmd]
    assert len(task_creates) == 1
    command = task_creates[0]
    assert command[command.index("--from") + 1] == SENDER_HANDLE
    assert command[command.index("--run") + 1] == "run_20261206"


def test_create_without_sender_keeps_previous_command_shape(
    tmp_path: Path, monkeypatch: object
) -> None:
    from scripts.orca_taskctl import main

    intent_path = _intent(tmp_path)
    capsule_dir = tmp_path / "capsules"
    captured: list[list[str]] = []

    def fake_run_command(cmd: list[str], cwd: Path | None = None, timeout: int = 30):
        captured.append(list(cmd))
        return 0, json.dumps({"ok": True, "result": {"taskId": "task_created_20261206"}}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", fake_run_command)
    monkeypatch.setattr("scripts.orca_taskctl.verify_skill_receipt", lambda: {"ok": True})
    monkeypatch.chdir(tmp_path)

    code = main(
        [
            "create",
            "--intent",
            str(intent_path),
            "--run-id",
            "run_20261206",
            "--capsule-dir",
            str(capsule_dir),
            "--json",
        ]
    )

    assert code == 0
    task_creates = [cmd for cmd in captured if "task-create" in cmd]
    assert len(task_creates) == 1
    assert "--from" not in task_creates[0]


def test_capsule_file_exists() -> None:
    root = Path(__file__).parents[1]
    assert (root / CAPSULE_PATHS[0]).is_file()
