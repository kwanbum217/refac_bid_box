"""main CI 장기 실패 병합 게이트 회귀 시험."""

from __future__ import annotations

import datetime as dt
import importlib
import json
import subprocess

UTC = dt.UTC


class FakeRunner:
    def __init__(self, runs, jobs=None, changed=None, gh_error=False):
        self.runs = runs
        self.jobs = jobs or []
        self.changed = changed or []
        self.gh_error = gh_error
        self.calls = []

    def __call__(self, command):
        self.calls.append(list(command))
        if command[:3] == ["git", "diff", "--name-only"]:
            return subprocess.CompletedProcess(command, 0, "\n".join(self.changed), "")
        if command[:3] == ["gh", "run", "list"]:
            if self.gh_error:
                return subprocess.CompletedProcess(command, 1, "", "offline")
            return subprocess.CompletedProcess(command, 0, json.dumps(self.runs), "")
        if command[:3] == ["gh", "run", "view"]:
            return subprocess.CompletedProcess(command, 0, json.dumps({"jobs": self.jobs}), "")
        raise AssertionError(f"unexpected command: {command}")


def load_gate():
    try:
        gate = importlib.import_module("scripts.ci_main_status_gate")
    except ImportError:
        gate = None
    assert gate is not None
    return gate


def test_gate_blocks_feature_merge_after_main_ci_is_red_for_24_hours() -> None:
    gate = load_gate()
    runner = FakeRunner(
        [
            {"databaseId": 20, "conclusion": "failure", "createdAt": "2026-12-18T00:00:00Z"},
            {"databaseId": 19, "conclusion": "success", "createdAt": "2026-12-16T00:00:00Z"},
        ],
        jobs=[{"name": "Test (windows-latest, 3.11)", "conclusion": "failure"}],
        changed=["src/api.py"],
    )

    code, message = gate.check_main_ci_status(
        base="main",
        head="MERGE_HEAD",
        runner=runner,
        now=dt.datetime(2026, 12, 18, 12, 0, tzinfo=UTC),
    )

    assert code == 1
    assert "Test (windows-latest, 3.11)" in message


def test_gate_allows_ci_repair_and_offline_merge() -> None:
    gate = load_gate()
    failing = [
        {"databaseId": 20, "conclusion": "failure", "createdAt": "2026-12-18T00:00:00Z"},
        {"databaseId": 19, "conclusion": "success", "createdAt": "2026-12-16T00:00:00Z"},
    ]
    repair_runner = FakeRunner(failing, changed=["Dockerfile"])
    offline_runner = FakeRunner([], gh_error=True, changed=["src/api.py"])

    repair = gate.check_main_ci_status(
        base="main",
        head="MERGE_HEAD",
        runner=repair_runner,
        now=dt.datetime(2026, 12, 18, 12, 0, tzinfo=UTC),
    )
    offline = gate.check_main_ci_status(
        base="main",
        head="MERGE_HEAD",
        runner=offline_runner,
        now=dt.datetime(2026, 12, 18, 12, 0, tzinfo=UTC),
    )

    assert repair[0] == 0
    assert offline[0] == 0
    assert "경고" in offline[1]

    explicit_runner = FakeRunner(failing, changed=["scripts/ci_main_status_gate.py"])
    explicit = gate.check_main_ci_status(
        base="main",
        head="MERGE_HEAD",
        runner=explicit_runner,
        now=dt.datetime(2026, 12, 18, 12, 0, tzinfo=UTC),
        ci_repair_reason="CI 장기 실패 복구 코드 변경",
    )
    assert explicit[0] == 0


def test_gate_requires_explicit_reason_for_non_allowlisted_paths() -> None:
    gate = load_gate()
    failing = [
        {"databaseId": 20, "conclusion": "failure", "createdAt": "2026-12-18T00:00:00Z"},
        {"databaseId": 19, "conclusion": "success", "createdAt": "2026-12-16T00:00:00Z"},
    ]

    for path in (".github/ISSUE_TEMPLATE/bug.yml", "scripts/x.py"):
        runner = FakeRunner(
            failing,
            jobs=[{"name": "Test (windows-latest, 3.11)", "conclusion": "failure"}],
            changed=[path],
        )
        code, message = gate.check_main_ci_status(
            base="main",
            head="MERGE_HEAD",
            runner=runner,
            now=dt.datetime(2026, 12, 18, 12, 0, tzinfo=UTC),
        )
        assert code == 1
        assert "기능 병합을 차단" in message


def test_gate_allows_only_named_ci_repair_paths_without_reason() -> None:
    gate = load_gate()
    failing = [
        {"databaseId": 20, "conclusion": "failure", "createdAt": "2026-12-18T00:00:00Z"},
        {"databaseId": 19, "conclusion": "success", "createdAt": "2026-12-16T00:00:00Z"},
    ]

    for path in (
        ".github/workflows/ci.yml",
        ".github/vulnerability-allowlist.yml",
        "Dockerfile",
        ".dockerignore",
    ):
        runner = FakeRunner(failing, changed=[path])
        code, _message = gate.check_main_ci_status(
            base="main",
            head="MERGE_HEAD",
            runner=runner,
            now=dt.datetime(2026, 12, 18, 12, 0, tzinfo=UTC),
        )
        assert code == 0


def test_gate_allows_feature_merge_when_ci_failure_is_under_24_hours() -> None:
    gate = load_gate()
    runner = FakeRunner(
        [{"databaseId": 20, "conclusion": "failure", "createdAt": "2026-12-18T00:00:00Z"}],
        changed=["src/api.py"],
    )

    code, _message = gate.check_main_ci_status(
        base="main",
        head="MERGE_HEAD",
        runner=runner,
        now=dt.datetime(2026, 12, 18, 12, 0, tzinfo=UTC),
    )

    assert code == 0
