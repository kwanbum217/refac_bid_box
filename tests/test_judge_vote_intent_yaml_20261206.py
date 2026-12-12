from __future__ import annotations

import json
import subprocess
from pathlib import Path


def _capture_intent(tmp_path: Path) -> str:
    from scripts.judge_vote_dispatch import dispatch_batch
    from tests.test_judge_vote_dispatch_20261205 import _write_config, _write_request

    batch_dir = tmp_path / "data" / "judge" / "batch"
    batch_dir.mkdir(parents=True)
    _write_request(batch_dir)
    config_path = _write_config(tmp_path / "config" / "judge_voters.json")
    captured: list[str] = []

    def runner(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if any("orca_taskctl.py" in item for item in cmd):
            intent_path = Path(cmd[cmd.index("--intent") + 1])
            captured.append(intent_path.read_text(encoding="utf-8"))
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="stop")
        return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

    dispatch_batch(
        batch_dir=batch_dir,
        config_path=config_path,
        run_id="run_intent",
        cwd=tmp_path,
        command_runner=runner,
        sender="term_intent",
    )
    assert captured
    return captured[0]


def test_vote_intent_is_parsed_by_taskctl_without_defaults(tmp_path: Path) -> None:
    from scripts.orca_taskctl import parse_intent

    parsed = parse_intent(_capture_intent(tmp_path))

    assert parsed["role"] == "investigator"
    assert "합의 골드 요청" in parsed["objective"]
    assert parsed["scope"]
    assert parsed["scope"][0].endswith(".json")
    assert parsed["required_write_files"] == parsed["scope"][:1]
    assert parsed["scope"][1].endswith("/")
    assert parsed["read_scope"]
    assert parsed["read_scope"][0].endswith("request.json")
    assert parsed["ground_truth"]
    assert "votes_rel=" in parsed["ground_truth"][0]


def test_rendered_intent_neutralizes_quotes_and_newlines() -> None:
    from scripts.judge_vote_dispatch import render_intent_yaml
    from scripts.orca_taskctl import parse_intent

    text = render_intent_yaml(
        {"role": "investigator", "objective": 'a "b"\nc', "scope": ['x "y".json']}
    )
    parsed = parse_intent(text)

    assert parsed["objective"] == "a 'b' c"
    assert parsed["scope"] == ["x 'y'.json"]


def test_builder_intent_candidate_json_stays_inside_folded_block(tmp_path: Path) -> None:
    from scripts.judge_autopilot import Autopilot
    from scripts.orca_taskctl import parse_intent

    autopilot = Autopilot.__new__(Autopilot)
    autopilot.repo_root = tmp_path
    selected = [{"normalized_phrase": "적격심사 세부기준", "verdict": "qualification", "count": 2}]

    parsed = parse_intent(
        Autopilot._builder_intent(autopilot, selected, tmp_path / "data" / "expect.json")
    )

    assert parsed["role"] == "builder"
    assert parsed["risk"] == "high"
    assert json.dumps(selected, ensure_ascii=False) in parsed["context"]
    assert any(item.endswith("method_reclass.py") for item in parsed["scope"])
