"""운영 투표자 설정이 합의 조건(서로 다른 계열 3명)을 채울 수 있는지 확인합니다."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "config" / "judge_voters.json"


def test_enabled_voters_have_one_spare_family() -> None:
    from scripts.judge_vote_dispatch import load_voter_config

    voters, _ = load_voter_config(CONFIG_PATH)

    assert len({voter.family for voter in voters}) >= 4


def test_openai_voter_does_not_use_codex_account() -> None:
    """codex 계정 한도가 소진돼도 openai 계열 투표가 멈추지 않아야 합니다."""
    from scripts.judge_vote_dispatch import load_voter_config

    voters, default_timeout = load_voter_config(CONFIG_PATH)
    voter = next(item for item in voters if item.family == "openai")

    assert voter.agent == "pi"
    assert voter.model == "coarena/gpt-6-luna"
    assert voter.timeout_seconds is not None
    assert voter.timeout_seconds > default_timeout


def test_replaced_voters_are_not_enabled() -> None:
    """지시를 어긴 투표자와 공급사가 내린 모델 이름이 되돌아오지 않아야 합니다."""
    from scripts.judge_vote_dispatch import load_voter_config

    voters, _ = load_voter_config(CONFIG_PATH)
    models = {voter.model for voter in voters}

    assert not any("nemotron" in model for model in models)
    assert "opencode/deepseek-v4.1-free" not in models
    assert {"opencode/deepseek-v4.1-flash-free", "opencode/mimo-v2.6-flash-free"} <= models


def test_reserve_voters_are_configured_in_measured_order() -> None:
    payload = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    enabled = [item["model"] for item in payload.get("reserves", []) if item.get("enabled", True)]

    assert enabled == [
        "nvidia/nemotron-3.5-super-vl:free",
        "prime-intellect/intellect-4:free",
        "particle-ai/particle-1:free",
    ]


def test_vote_stage_timeout_covers_all_voters_in_sequence() -> None:
    """투표자는 한 명씩 차례로 돌므로 단계 제한은 예비까지 더한 합보다 길어야 합니다."""
    from scripts.judge_vote_dispatch import load_voter_config

    voters, default_timeout = load_voter_config(CONFIG_PATH)
    config = json.loads((ROOT / "config" / "judge_autopilot.json").read_text(encoding="utf-8"))
    payload = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    reserves = [item for item in payload.get("reserves", []) if item.get("enabled", True)]
    assert reserves
    total = sum(voter.timeout_seconds or default_timeout for voter in voters) + sum(
        item.get("timeout_seconds", default_timeout) for item in reserves
    )

    assert int(config["timeouts"].get("gold_vote", config["timeouts"]["command"])) > total


def test_vote_stage_uses_its_own_timeout() -> None:
    from scripts.judge_autopilot import Autopilot

    autopilot: Any = object.__new__(Autopilot)
    autopilot.config = {"domain": "d", "timeouts": {"command": 30, "gold_vote": 6000}}
    autopilot.context = {"gold": {"batch_dir": "b"}}
    autopilot.repo_root = ROOT
    autopilot._configured_command = lambda *_args: ["true"]
    seen: dict[str, Any] = {}
    autopilot._run = lambda _command, **kwargs: seen.update(kwargs)

    autopilot._stage_gold_vote()

    assert seen["timeout"] == 6000
