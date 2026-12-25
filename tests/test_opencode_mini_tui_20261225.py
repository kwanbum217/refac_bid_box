"""opencode 대화형 워커가 mini 화면에서 지정 모델을 직접 받는지 검증합니다."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from scripts.orca_opencode_launch import build_command, main

FREE = "opencode/space-bunny-free"
DEEPSEEK = "opencode-go/deepseek-v4.1-flash"


@pytest.fixture(autouse=True)
def _isolated_worker(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    monkeypatch.delenv("OPENCODE_CONFIG_CONTENT", raising=False)


def test_interactive_command_uses_mini_with_direct_model():
    assert build_command(FREE, "지시문") == [
        "opencode",
        "mini",
        "--standalone",
        "--model",
        FREE,
        "--prompt",
        "지시문",
    ]


@pytest.mark.parametrize("variant", ["low", "high", "max"])
def test_interactive_variant_travels_in_model_id(variant: str):
    """mini 는 config 의 variant 를 보내지 않으므로 모델 ID 접미사로 넘깁니다."""
    cmd = build_command(DEEPSEEK, "지시문", variant=variant)
    assert "--model" in cmd
    assert cmd[cmd.index("--model") + 1] == f"{DEEPSEEK}#{variant}"
    assert "--variant" not in cmd


@pytest.mark.parametrize(
    ("model", "expected_model_arg"),
    [(FREE, FREE), (DEEPSEEK, f"{DEEPSEEK}#high")],
)
@patch("scripts.orca_opencode_launch.os.execvpe")
def test_main_execs_mini_with_requested_model(
    mock_exec: MagicMock, model: str, expected_model_arg: str, tmp_path: Path, capsys
):
    preamble = tmp_path / "preamble_mini.txt"
    preamble.write_text("지시문", encoding="utf-8")

    assert main(["--model", model, "--preamble", str(preamble), "--no-commit-notice"]) == 0

    cmd, env = mock_exec.call_args[0][1], mock_exec.call_args[0][2]
    assert cmd[:3] == ["opencode", "mini", "--standalone"]
    assert "--model" in cmd
    assert cmd[cmd.index("--model") + 1] == expected_model_arg
    assert json.loads(env["OPENCODE_CONFIG_CONTENT"])["model"] == model
    assert "opencode mini --standalone" in capsys.readouterr().out
