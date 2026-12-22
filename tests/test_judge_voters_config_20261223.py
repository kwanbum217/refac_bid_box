"""운영 투표자 설정이 합의 조건(서로 다른 계열 3명)을 채울 수 있는지 확인합니다."""

from __future__ import annotations

from pathlib import Path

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
