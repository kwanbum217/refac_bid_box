"""scripts/validate_agent_rules.py git 조회 시간 초과 처리 회귀 시험.

부하로 git 조회가 시간 초과한 것과 커밋이 실제로 없는 것을 구분하지 못하면
정상 저장소가 "커밋을 찾을 수 없음" 확정 실패로 막힙니다. 실제 부하는 만들지 않고
subprocess.run 을 가짜로 바꿔 시간 초과를 재현합니다.
"""

from __future__ import annotations

import subprocess
from pathlib import Path


def _completed(stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["git"], 0, stdout=stdout, stderr="")


def _write_current_state(root: Path, source_commit: str = "deadbee") -> Path:
    path = root / "docs" / "context" / "CURRENT_STATE.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# state\n"
        "> updated_at: 2026-12-21\n"
        f"> source_commit: `{source_commit}`\n"
        "G1 G2 G3\n"
        "docs/ops/x.md\n",
        encoding="utf-8",
    )
    return path


def test_git_timeout_warns_instead_of_missing_commit_failure(tmp_path, monkeypatch):
    """부하로 git 조회가 시간 초과하면 커밋 부재 실패가 아니라 판정 불가 경고입니다."""
    from scripts import validate_agent_rules

    _write_current_state(tmp_path)
    timeouts: list[float | None] = []

    def fake_run(argv, **kwargs):
        if "rev-parse" in argv:
            return _completed("false\n")
        timeouts.append(kwargs.get("timeout"))
        raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))

    monkeypatch.setattr(validate_agent_rules.subprocess, "run", fake_run)
    res = validate_agent_rules.check_current_state_sections(tmp_path)

    assert res.ok
    assert res.warn
    assert "시간 초과" in res.detail
    assert "찾을 수 없습니다" not in res.detail
    assert timeouts == [
        validate_agent_rules.GIT_PROBE_TIMEOUT_SECONDS,
        validate_agent_rules.GIT_PROBE_RETRY_TIMEOUT_SECONDS,
    ]


def test_commits_behind_head_retries_timeout_with_longer_limit(tmp_path, monkeypatch):
    """첫 git 조회가 시간 초과하면 더 긴 상한으로 한 번 재시도해 결과를 얻습니다."""
    from scripts import validate_agent_rules

    timeouts: list[float | None] = []

    def fake_run(argv, **kwargs):
        timeouts.append(kwargs.get("timeout"))
        if len(timeouts) == 1:
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))
        if "rev-list" in argv:
            return _completed("3\n")
        return _completed("")

    monkeypatch.setattr(validate_agent_rules.subprocess, "run", fake_run)
    behind = validate_agent_rules._commits_behind_head(tmp_path, "deadbee")

    assert behind == 3
    assert timeouts[0] == validate_agent_rules.GIT_PROBE_TIMEOUT_SECONDS
    assert timeouts[1] == validate_agent_rules.GIT_PROBE_RETRY_TIMEOUT_SECONDS
    assert validate_agent_rules.GIT_PROBE_RETRY_TIMEOUT_SECONDS > (
        validate_agent_rules.GIT_PROBE_TIMEOUT_SECONDS
    )


def test_missing_commit_in_full_history_still_fails(tmp_path, monkeypatch):
    """커밋이 실제로 없으면(CalledProcessError) 기존대로 확정 실패입니다."""
    from scripts import validate_agent_rules

    _write_current_state(tmp_path)

    def fake_run(argv, **kwargs):
        if "rev-parse" in argv:
            return _completed("false\n")
        raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(validate_agent_rules.subprocess, "run", fake_run)
    res = validate_agent_rules.check_current_state_sections(tmp_path)

    assert not res.ok
    assert not res.warn
    assert "찾을 수 없습니다" in res.detail


def test_freshness_ref_timeout_is_not_silently_replaced_with_head(tmp_path, monkeypatch):
    """_freshness_ref 시간 초과를 HEAD 기준으로 바꿔치지 않고 판정 불가로 올립니다."""
    from scripts import validate_agent_rules

    def fake_run(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))

    monkeypatch.setattr(validate_agent_rules.subprocess, "run", fake_run)
    raised = False
    try:
        validate_agent_rules._freshness_ref(tmp_path)
    except subprocess.TimeoutExpired:
        raised = True
    assert raised


def test_current_branch_name_retries_timeout(tmp_path, monkeypatch):
    """브랜치 조회도 시간 초과하면 한 번 더 긴 상한으로 재시도합니다."""
    from scripts import validate_agent_rules

    timeouts: list[float | None] = []

    def fake_run(argv, **kwargs):
        timeouts.append(kwargs.get("timeout"))
        if len(timeouts) == 1:
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))
        return subprocess.CompletedProcess(argv, 0, stdout="feature/work\n", stderr="")

    monkeypatch.setattr(validate_agent_rules.subprocess, "run", fake_run)
    branch = validate_agent_rules._current_branch_name(tmp_path)

    assert branch == "feature/work"
    assert timeouts == [
        validate_agent_rules.GIT_PROBE_TIMEOUT_SECONDS,
        validate_agent_rules.GIT_PROBE_RETRY_TIMEOUT_SECONDS,
    ]


def test_symbolic_ref_timeout_keeps_freshness_enforcement(tmp_path, monkeypatch):
    """브랜치 판정 실패는 detached 와 같이 강제 쪽으로 기웁니다(기존 신선도 강제 유지)."""
    from scripts import validate_agent_rules

    timeouts: list[float | None] = []

    def fake_run(argv, **kwargs):
        timeouts.append(kwargs.get("timeout"))
        raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))

    monkeypatch.setattr(validate_agent_rules.subprocess, "run", fake_run)
    enforced = validate_agent_rules._enforces_source_commit_freshness(tmp_path)

    assert enforced is True
    assert len(timeouts) == 2


def test_handoff_doc_location_timeout_warns(tmp_path, monkeypatch):
    """다른 검사 함수의 git 조회 시간 초과도 실패가 아니라 경고(판정 불가)입니다."""
    from scripts import validate_agent_rules

    def fake_run(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))

    monkeypatch.setattr(validate_agent_rules.subprocess, "run", fake_run)
    res = validate_agent_rules.check_handoff_doc_locations(tmp_path)

    assert res.ok
    assert res.warn
    assert "시간 초과" in res.detail
