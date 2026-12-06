from __future__ import annotations

import subprocess
from pathlib import Path


def test_health_check_retries_until_server_is_ready(tmp_path: Path) -> None:
    from scripts.judge_autopilot import AutopilotError
    from tests.test_judge_autopilot_20261205 import _autopilot

    autopilot = _autopilot(tmp_path)
    sleeps: list[float] = []
    autopilot._sleeper = sleeps.append
    outcomes = iter(
        [
            AutopilotError("헬스체크 실패: Remote end closed connection without response"),
            AutopilotError("헬스체크 실패: Connection refused"),
            None,
        ]
    )

    def once(url: str, timeout: float) -> None:
        outcome = next(outcomes)
        if outcome is not None:
            raise outcome

    autopilot._health_check_once = once

    # 재시작 직후 연결이 끊겨도 배포를 멈추지 않고 준비될 때까지 다시 묻는다.
    autopilot._health_check("http://127.0.0.1:8000/api/v1/health/ready", 120)

    assert len(sleeps) == 2


def test_health_check_raises_last_error_after_timeout(tmp_path: Path) -> None:
    import pytest

    from scripts.judge_autopilot import AutopilotError
    from tests.test_judge_autopilot_20261205 import _autopilot

    autopilot = _autopilot(tmp_path)
    autopilot._sleeper = lambda _seconds: None

    def once(url: str, timeout: float) -> None:
        raise AutopilotError("헬스체크 실패: Connection refused")

    autopilot._health_check_once = once

    with pytest.raises(AutopilotError, match="Connection refused"):
        autopilot._health_check("http://127.0.0.1:8000/api/v1/health/ready", 9)


def test_shadow_allows_refetch_for_uncached_notices(tmp_path: Path) -> None:
    from tests.test_judge_autopilot_20261205 import _autopilot

    autopilot = _autopilot(tmp_path)
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    autopilot.context["builder"] = {"worktree": str(candidate)}
    versions = iter(["r14", "r15"])
    autopilot._read_rule_version = lambda _repo: next(versions)
    autopilot._git_output = lambda *args, **kwargs: "abc"
    seen: list[list[str]] = []

    def run(command, **_kwargs):
        seen.append([str(item) for item in command])
        return subprocess.CompletedProcess(command, 0, "{}", "")

    autopilot._run = run

    autopilot._stage_shadow()

    shadow = next(argv for argv in seen if any(a.endswith("judge_shadow_load.py") for a in argv))
    # 캐시 없는 공고 18건 때문에 열세 번째 실행이 섀도 단계에서 멈췄다.
    assert "--allow-refetch" in shadow
