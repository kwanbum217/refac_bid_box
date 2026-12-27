from __future__ import annotations

import json
from pathlib import Path

SENDER_HANDLE = "term_sender_20261206"
INTENT_BODY = """role: builder
risk: high
objective: >
  판정 규칙 후보를 반영한다.
cause: >
  승인된 판정 규칙 후보가 아직 규칙 표에 반영되지 않았다.
preserve_behavior:
  - "기존 규칙의 판정 결과가 유지된다."
scope:
  - scripts/judge_autopilot.py
required_write_files:
  - scripts/judge_autopilot.py
acceptance:
  - 후보가 규칙 표에 반영된다.
constraints:
  - constraint: "승격 게이트 범위 밖 파일은 고치지 않는다."
    reason: "범위 밖 변경은 게이트가 거부한다."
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
            "--allow-core",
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
            "--allow-core",
            "--json",
        ]
    )

    assert code == 0
    task_creates = [cmd for cmd in captured if "task-create" in cmd]
    assert len(task_creates) == 1
    assert "--from" not in task_creates[0]


def test_create_rejects_operational_builder_without_counterexamples(
    tmp_path: Path, monkeypatch: object, capsys: object
) -> None:
    from scripts.orca_taskctl import main

    intent_path = tmp_path / ".orca" / "intents" / "intent.yaml"
    intent_path.parent.mkdir(parents=True)
    intent_path.write_text(INTENT_BODY + "industry_scope: core4\n", encoding="utf-8")
    captured: list[list[str]] = []

    def fake_run_command(cmd: list[str], cwd: Path | None = None, timeout: int = 30):
        captured.append(list(cmd))
        return 0, json.dumps({"ok": True, "result": {"taskId": "task_created_20261227"}}), ""

    monkeypatch.setattr("scripts.orca_taskctl._run_command", fake_run_command)
    monkeypatch.setattr("scripts.orca_taskctl.verify_skill_receipt", lambda: {"ok": True})
    monkeypatch.chdir(tmp_path)

    code = main(
        [
            "create",
            "--intent",
            str(intent_path),
            "--run-id",
            "run_20261227",
            "--capsule-dir",
            str(tmp_path / "capsules"),
            "--allow-core",
            "--json",
        ]
    )

    assert code == 2
    assert "counterexamples" in capsys.readouterr().err
    assert not [cmd for cmd in captured if "task-create" in cmd]
