"""2026-12-12~13 판정 엔진 재실행에서 드러난 실행기 결함 회귀 시험.

1. 빌더 허용 범위에 규칙 표 해시 시험이 없어 빌더가 버전 증가·해시 갱신을 빠뜨렸다.
2. 섀도 적재가 공통 명령 제한 1800초를 넘어(22,409행, 84분) 실패했다.
"""

from __future__ import annotations

from pathlib import Path

import pytest


def _bare(timeouts: dict[str, int]):
    from scripts.judge_autopilot import Autopilot

    autopilot = Autopilot.__new__(Autopilot)
    autopilot.config = {"timeouts": timeouts}
    return autopilot


def test_builder_scope_includes_rule_table_hash_test(tmp_path: Path) -> None:
    from scripts.judge_autopilot import Autopilot

    autopilot = Autopilot.__new__(Autopilot)
    autopilot.repo_root = tmp_path
    text = Autopilot._builder_intent(autopilot, [{"normalized_phrase": "x"}], tmp_path / "e.json")

    assert "  - tests/test_judge_stage3a_rule_table_20261205.py" in text


def test_shadow_stage_uses_own_timeout() -> None:
    autopilot = _bare({"command": 1800, "shadow": 10800})

    assert autopilot._stage_timeout("shadow") == 10800
    assert autopilot._stage_timeout("gate") == 1800


def test_stage_timeout_falls_back_and_rejects_non_positive() -> None:
    from scripts.judge_autopilot import AutopilotError

    assert _bare({"command": 900})._stage_timeout("shadow") == 900
    with pytest.raises(AutopilotError):
        _bare({"command": 900, "shadow": 0})._stage_timeout("shadow")


def test_repo_config_gives_shadow_longer_than_measured_run() -> None:
    import json

    config = json.loads(
        (Path(__file__).parents[1] / "config/judge_autopilot.json").read_text(encoding="utf-8")
    )
    assert int(config["timeouts"]["shadow"]) > 84 * 60
