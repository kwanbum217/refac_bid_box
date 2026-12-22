"""tests/test_premerge_warning_budget_20261223.py

로컬 병합 전 전량 시험 게이트가 CI 와 같은 경고 예산(0건)을 적용하는지
가짜 pytest 출력으로 검증합니다. 실제 전량 시험은 실행하지 않습니다.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import premerge_full_suite_gate as gate

REPO_ROOT = Path(__file__).resolve().parent.parent
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"


def _make_runner(
    *,
    branch: str = "feature/warning-budget",
    head_sha: str = "aabbcc1122334455",
    head_tree: str = "",
    pytest_exit_code: int = 0,
    pytest_stdout: str = "3216 passed, 31 skipped in 55.0s",
    calls: list[list[str]] | None = None,
    merge_head: str | None = None,
):
    def mock_runner(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        cmd_list = list(cmd)
        if calls is not None:
            calls.append(cmd_list)
        if cmd_list == ["git", "branch", "--show-current"]:
            return subprocess.CompletedProcess(cmd_list, 0, stdout=f"{branch}\n", stderr="")
        if cmd_list == ["git", "rev-parse", "--verify", "HEAD"]:
            return subprocess.CompletedProcess(cmd_list, 0, stdout=f"{head_sha}\n", stderr="")
        if cmd_list == ["git", "rev-parse", "--verify", "MERGE_HEAD"]:
            if merge_head is None:
                return subprocess.CompletedProcess(
                    cmd_list, 1, stdout="", stderr="fatal: Needed a single revision"
                )
            return subprocess.CompletedProcess(cmd_list, 0, stdout=f"{merge_head}\n", stderr="")
        if cmd_list == ["git", "rev-parse", "--git-path", "MERGE_HEAD"]:
            return subprocess.CompletedProcess(
                cmd_list, 1, stdout="", stderr="fatal: not a git path"
            )
        if cmd_list == ["git", "rev-parse", "HEAD^{tree}"]:
            return subprocess.CompletedProcess(cmd_list, 0, stdout=f"{head_tree}\n", stderr="")
        if cmd_list == ["git", "rev-parse", "--git-common-dir"]:
            return subprocess.CompletedProcess(cmd_list, 0, stdout=".git\n", stderr="")
        if cmd_list[:3] == ["uv", "run", "pytest"]:
            return subprocess.CompletedProcess(
                cmd_list, pytest_exit_code, stdout=pytest_stdout, stderr=""
            )
        return subprocess.CompletedProcess(cmd_list, 0, stdout="", stderr="")

    return mock_runner


def _warnings_output(
    entries: list[tuple[str, str]],
    summary: str,
) -> str:
    lines = ["=============================== warnings summary ==============================="]
    for test_name, message in entries:
        lines.append(test_name)
        lines.append(f"  /tmp/project/src/module.py:12: UserWarning: {message}")
        lines.append(f"    warnings.warn({message!r})")
        lines.append("")
    lines.append("-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html")
    lines.append(summary)
    return "\n".join(lines)


def test_warning_budget_constant_matches_ci_workflow() -> None:
    """예산 상수는 한 곳에 있고 CI workflow 의 PYTEST_WARNING_BUDGET 값과 같아야 합니다."""
    workflow_text = CI_WORKFLOW.read_text(encoding="utf-8")
    match = re.search(r"PYTEST_WARNING_BUDGET:\s*'(\d+)'", workflow_text)
    assert match is not None, "CI workflow 에서 PYTEST_WARNING_BUDGET 값을 찾지 못했습니다."
    assert int(match.group(1)) == gate.PYTEST_WARNING_BUDGET
    assert gate.PYTEST_WARNING_BUDGET == 0


def test_parse_pytest_warning_count_handles_color_singular_and_passed_text() -> None:
    """색상 코드, 단수/복수, passed 문구 속 글자를 구분해 경고 수를 읽습니다."""
    assert gate.parse_pytest_warning_count("3216 passed, 31 skipped in 55.0s") == 0
    assert gate.parse_pytest_warning_count("10 passed, 1 warning in 0.10s") == 1
    assert gate.parse_pytest_warning_count("\x1b[33m10 passed, 3 warnings\x1b[0m in 0.10s") == 3
    assert gate.parse_pytest_warning_count("tests/test_123_warnings.py::test_passed") == 0
    assert gate.parse_pytest_warning_count("3 passed, warnings are not counted") == 0


def test_analyze_pytest_warnings_excludes_tests_e2e() -> None:
    """tests/e2e 에서만 난 경고는 예산 판정에서 빠지고 로컬 경고만 남습니다."""
    e2e_only = _warnings_output(
        [
            ("tests/e2e/test_browser.py::test_one", "e2e only"),
            ("tests\\e2e\\test_browser.py::test_two", "e2e windows path"),
        ],
        "39 passed, 5 skipped, 2 warnings in 25.0s",
    )
    e2e_info = gate.analyze_pytest_warnings(e2e_only, "39 passed, 5 skipped, 2 warnings in 25.0s")
    assert e2e_info["warnings"] == 0
    assert e2e_info["warning_details"] == []
    assert e2e_info["e2e_warnings"] == 2

    mixed = _warnings_output(
        [
            ("tests/e2e/test_browser.py::test_one", "e2e only"),
            ("tests/test_local.py::test_bad", "our warning"),
        ],
        "40 passed, 2 warnings in 25.0s",
    )
    mixed_info = gate.analyze_pytest_warnings(mixed, "40 passed, 2 warnings in 25.0s")
    assert mixed_info["warnings"] == 1
    assert mixed_info["e2e_warnings"] == 1
    assert mixed_info["warning_details"] == [
        {
            "test": "tests/test_local.py::test_bad",
            "message": "/tmp/project/src/module.py:12: UserWarning: our warning",
        }
    ]


def test_record_evidence_warning_budget_exceeded_fails_and_records_details(
    tmp_path: Path,
) -> None:
    """시험이 통과해도 경고가 예산을 넘으면 실패하고 원인을 최대 10건 남깁니다."""
    entries = [
        (f"tests/test_local.py::test_warning_{index}", f"warning number {index}")
        for index in range(12)
    ]
    summary = "3216 passed, 31 skipped, 12 warnings in 55.0s"
    output = _warnings_output(entries, summary)
    evidence_path = tmp_path / "warning_evidence.json"
    runner = _make_runner(pytest_exit_code=0, pytest_stdout=output)

    code, message = gate.record_evidence(evidence_path=evidence_path, runner=runner)

    assert code == 1
    assert "경고 예산 초과" in message
    assert "tests/test_local.py::test_warning_0" in message
    assert "warning number 0" in message
    assert "... 외 2건" in message
    assert "test_warning_10" not in message

    data, errors = gate.load_evidence(evidence_path)
    assert not errors
    assert data is not None
    assert data["exit_code"] == 1
    assert data["failed_tests"] == []
    assert data["warnings"] == 12
    assert data["warning_budget"] == 0
    assert data["e2e_warnings"] == 0
    assert len(data["warning_details"]) == 10
    assert data["warning_details"][0]["test"] == "tests/test_local.py::test_warning_0"


def test_record_evidence_e2e_only_warnings_pass(tmp_path: Path) -> None:
    """tests/e2e 경고만 있으면 CI 처럼 예산에서 빼고 통과합니다."""
    output = _warnings_output(
        [("tests/e2e/test_browser.py::test_one", "e2e warning")],
        "40 passed, 2 skipped, 1 warning in 25.0s",
    )
    evidence_path = tmp_path / "e2e_only.json"
    runner = _make_runner(pytest_exit_code=0, pytest_stdout=output)

    code, message = gate.record_evidence(evidence_path=evidence_path, runner=runner)

    assert code == 0
    assert "증거 기록 완료" in message
    data, _ = gate.load_evidence(evidence_path)
    assert data is not None
    assert data["exit_code"] == 0
    assert data["warnings"] == 0
    assert data["e2e_warnings"] == 1
    assert data["warning_details"] == []


def test_record_evidence_zero_warnings_records_warning_fields(tmp_path: Path) -> None:
    """경고가 없으면 증거에 warnings 0 필드를 남기고 기존처럼 통과합니다."""
    evidence_path = tmp_path / "zero.json"
    runner = _make_runner(pytest_exit_code=0, pytest_stdout="3216 passed in 55.0s")

    code, _ = gate.record_evidence(evidence_path=evidence_path, runner=runner)

    assert code == 0
    data, _ = gate.load_evidence(evidence_path)
    assert data is not None
    assert data["exit_code"] == 0
    assert data["warnings"] == 0
    assert data["warning_budget"] == 0
    assert data["warning_details"] == []
    assert data["failed_tests"] == []


def test_record_evidence_test_failure_is_not_replaced_by_warning_check(tmp_path: Path) -> None:
    """시험 실패는 경고 예산보다 먼저 실패로 판정되고 failed_tests 기록이 유지됩니다."""
    output = "\n".join(
        [
            "=================== short test summary info ===================",
            "FAILED tests/test_local.py::test_boom - AssertionError: broken",
            _warnings_output(
                [("tests/test_local.py::test_boom", "side warning")],
                "1 failed, 12 passed, 1 warning in 1.0s",
            ),
        ]
    )
    evidence_path = tmp_path / "fail_with_warning.json"
    runner = _make_runner(pytest_exit_code=1, pytest_stdout=output)

    code, message = gate.record_evidence(evidence_path=evidence_path, runner=runner)

    assert code == 1
    assert "전량 테스트 실패" in message
    assert "경고 예산 초과" not in message
    data, _ = gate.load_evidence(evidence_path)
    assert data is not None
    assert data["exit_code"] == 1
    assert data["failed"] == 1
    assert data["failed_tests"] == ["tests/test_local.py::test_boom"]
    assert data["failed_test_messages"]["tests/test_local.py::test_boom"] == (
        "AssertionError: broken"
    )


def test_verify_accepts_legacy_evidence_without_warnings_field(tmp_path: Path) -> None:
    """warnings 필드가 없는 기존 증거는 기존처럼 통과시켜 진행 중 병합을 막지 않습니다."""
    target_sha = "c0ffee1234567890"
    evidence_path = tmp_path / "legacy.json"
    evidence_path.write_text(
        json.dumps(
            {
                "suite": "full",
                "target": "tests/",
                "command": " ".join(gate.CANONICAL_FULL_SUITE_CMD),
                "commit": target_sha,
                "exit_code": 0,
                "summary": "3216 passed, 31 skipped in 55.0s",
            }
        ),
        encoding="utf-8",
    )
    runner = _make_runner(branch="main", head_sha=target_sha, merge_head=target_sha)

    code, message = gate.verify_premerge_gate(
        target_branch="main",
        evidence_path=evidence_path,
        runner=runner,
    )

    assert code == 0
    assert "검증 통과" in message


def test_verify_rejects_evidence_with_warnings_over_budget(tmp_path: Path) -> None:
    """기존 exit_code 0 증거라도 warnings 필드가 예산을 넘으면 병합을 거부합니다."""
    target_sha = "c0ffee1234567890"
    evidence_path = tmp_path / "warning_over.json"
    evidence_path.write_text(
        json.dumps(
            {
                "suite": "full",
                "target": "tests/",
                "command": " ".join(gate.CANONICAL_FULL_SUITE_CMD),
                "commit": target_sha,
                "exit_code": 0,
                "summary": "3216 passed, 1 warning in 55.0s",
                "warnings": 1,
            }
        ),
        encoding="utf-8",
    )
    runner = _make_runner(branch="main", head_sha=target_sha, merge_head=target_sha)

    code, message = gate.verify_premerge_gate(
        target_branch="main",
        evidence_path=evidence_path,
        runner=runner,
    )

    assert code == 1
    assert "경고 수가 예산을 초과" in message


def test_verify_batch_evidence_rejects_warnings_over_budget() -> None:
    """묶음 증거 검증도 warnings 필드가 예산을 넘으면 거부합니다."""
    steps = [
        {
            "branch": "feature/a",
            "merge_head": "b" * 40,
            "tree": "c" * 40,
        }
    ]
    evidence = {
        "kind": "batch",
        "suite": "full",
        "target": "tests/",
        "scope": "full",
        "command": " ".join(gate.CANONICAL_FULL_SUITE_CMD),
        "base_tree": "a" * 40,
        "branches": ["feature/a"],
        "steps": steps,
        "final_tree": "c" * 40,
        "worktree_clean": True,
        "exit_code": 0,
        "warnings": 2,
    }
    runner = _make_runner(head_tree="c" * 40)

    code, message = gate._verify_batch_evidence(
        evidence,
        "b" * 40,
        "c" * 40,
        runner,
        target_branch="main",
    )

    assert code == 1
    assert "경고 수가 예산을 초과" in message


def test_record_batch_evidence_warning_budget_exceeded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """묶음 전량 시험도 경고가 예산을 넘으면 실패 증거를 남기고 종료합니다."""
    plan_path = tmp_path / "batch_plan.json"
    plan = {
        "base": "main",
        "base_tree": "a" * 40,
        "steps": [
            {
                "branch": "feature/a",
                "merge_head": "b" * 40,
                "tree": "c" * 40,
            }
        ],
        "final_tree": "c" * 40,
    }
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    evidence_path = tmp_path / "batch_evidence.json"

    output = _warnings_output(
        [("tests/test_local.py::test_batch_warning", "batch warning")],
        "100 passed, 1 warning in 5.0s",
    )
    runner = _make_runner(
        branch="feature/a",
        head_sha="b" * 40,
        head_tree="c" * 40,
        pytest_exit_code=0,
        pytest_stdout=output,
    )
    recorded: list[dict[str, object]] = []

    class FakeRecords:
        @staticmethod
        def verification_records_dir(repo: Path, *, git_common_dir: str = "") -> Path:
            return tmp_path / "records"

        @staticmethod
        def record_command_result(repo: Path, **kwargs: object) -> dict[str, object]:
            recorded.append(kwargs)
            return kwargs

    class FakeScope:
        @staticmethod
        def changed_files_across_steps(
            runner_arg: object, start_tree: str, steps_arg: object
        ) -> list[str]:
            return ["src/module.py"]

        @staticmethod
        def format_scope_message(decision: object) -> str:
            return "[scope] full"

    monkeypatch.setattr(gate, "_records_helpers", lambda: FakeRecords)
    monkeypatch.setattr(gate, "_scope_helpers", lambda: FakeScope)
    monkeypatch.setattr(gate, "_worktree_clean_runner", lambda runner_arg: True)
    monkeypatch.setattr(
        gate,
        "_decide_test_scope",
        lambda changed_files, *, runner, records_dir, base_ref: SimpleNamespace(
            reduced=False, excluded_tests=[], reason="all changed files require full suite"
        ),
    )

    code, message = gate.record_batch_evidence(
        plan_path=plan_path,
        evidence_path=evidence_path,
        runner=runner,
    )

    assert code == 1
    assert "묶음 전량 테스트는 통과했으나 경고 예산 초과" in message
    assert "tests/test_local.py::test_batch_warning" in message
    data, errors = gate.load_batch_evidence(evidence_path)
    assert not errors
    assert data is not None
    assert data["kind"] == "batch"
    assert data["exit_code"] == 1
    assert data["warnings"] == 1
    assert data["warning_details"][0]["test"] == "tests/test_local.py::test_batch_warning"
    assert data["failed_tests"] == []
    assert recorded
    assert recorded[-1]["exit_code"] == 1


def test_record_evidence_reused_warning_summary_is_not_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """재사용 기록 요약에 경고가 있으면 그대로 통과시키지 않고 다시 실행해 판정합니다."""
    evidence_path = tmp_path / "reuse.json"
    calls: list[list[str]] = []
    warning_output = _warnings_output(
        [("tests/test_local.py::test_reused_warning", "reused warning")],
        "3216 passed, 1 warning in 55.0s",
    )
    runner = _make_runner(
        branch="feature/reuse",
        head_sha="a" * 40,
        head_tree="d" * 40,
        pytest_exit_code=0,
        pytest_stdout=warning_output,
        calls=calls,
    )
    recorded: list[dict[str, object]] = []

    class FakeRecords:
        @staticmethod
        def find_reusable_record(repo: Path, **kwargs: object) -> dict[str, object]:
            return {
                "executed_at": "2026-12-23T00:00:00+00:00",
                "summary": "3216 passed, 1 warning in 55.0s",
                "passed": 3216,
                "failed": 0,
                "skipped": 0,
            }

        @staticmethod
        def verification_records_dir(repo: Path, *, git_common_dir: str = "") -> Path:
            return tmp_path / "records"

        @staticmethod
        def record_command_result(repo: Path, **kwargs: object) -> dict[str, object]:
            recorded.append(kwargs)
            return kwargs

    monkeypatch.setattr(gate, "_records_helpers", lambda: FakeRecords)
    monkeypatch.setattr(gate, "_worktree_clean_runner", lambda runner_arg: True)
    monkeypatch.setattr(
        gate,
        "_decide_test_scope",
        lambda changed_files, *, runner, records_dir, base_ref: SimpleNamespace(
            reduced=False, excluded_tests=[], reason="full suite"
        ),
    )

    code, message = gate.record_evidence(evidence_path=evidence_path, runner=runner)

    assert any(cmd[:3] == ["uv", "run", "pytest"] for cmd in calls)
    assert code == 1
    assert "경고 예산 초과" in message
    data, _ = gate.load_evidence(evidence_path)
    assert data is not None
    assert data.get("reused") is not True
    assert data["exit_code"] == 1
    assert data["warnings"] == 1
    assert recorded
    assert recorded[-1]["exit_code"] == 1


@pytest.mark.parametrize(
    ("summary", "expected_reuse"),
    [("3216 passed, 2 warnings in 55.0s", False), ("3216 passed in 55.0s", True)],
)
def test_verify_gate_reuses_merge_tree_record_only_without_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, summary: str, expected_reuse: bool
) -> None:
    """병합 결과 트리 기록에 경고가 있으면 재사용하지 않고 증거 검증으로 넘어갑니다."""
    base_runner = _make_runner(branch="main", merge_head="b" * 40)

    def runner(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        if list(cmd) == ["git", "write-tree"]:
            return subprocess.CompletedProcess(list(cmd), 0, stdout="c" * 40 + "\n", stderr="")
        return base_runner(cmd)

    class FakeRecords:
        @staticmethod
        def find_reusable_record(repo: Path, **kwargs: object) -> dict[str, object]:
            return {"executed_at": "2026-12-23T00:00:00+00:00", "summary": summary}

    monkeypatch.setattr(gate, "_records_helpers", lambda: FakeRecords)
    monkeypatch.setattr(gate, "_resolve_records_dir_runner", lambda _runner: tmp_path)
    monkeypatch.delenv(gate.BYPASS_ENV_VAR, raising=False)
    monkeypatch.delenv(gate.GITHUB_FULL_SUITE_EVIDENCE_ENV_VAR, raising=False)
    exit_code, message = gate.verify_premerge_gate(
        runner=runner, evidence_path=tmp_path / "missing.json"
    )
    assert (exit_code == 0) is expected_reuse, message
    assert ("기록 재사용" in message) is expected_reuse


def test_unparsed_warning_block_is_not_lost_next_to_e2e_warning() -> None:
    """문구를 해석하지 못한 경고가 e2e 경고에 가려 0건으로 읽히지 않습니다."""
    summary = "10 passed, 2 warnings in 1.00s"
    output = "\n".join(
        [
            "=============================== warnings summary ===============================",
            "tests/e2e/test_page.py::test_open",
            "  /site/lib.py:3: DeprecationWarning: old",
            "    warnings.warn(",
            "",
            "tests/test_local.py::test_custom",
            "  형식이 다른 경고 문구",
            "",
            "-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html",
            summary,
        ]
    )
    info = gate.analyze_pytest_warnings(output, summary)
    assert info["warnings"] == 1
    assert info["e2e_warnings"] == 1
    assert info["warning_details"][0]["test"] == "tests/test_local.py::test_custom"
