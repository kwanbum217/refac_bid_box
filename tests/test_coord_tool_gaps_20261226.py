"""조율 도구 빈틈: tests_modifiable 전달과 게이트 6 건수 불일치 설명."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from scripts import summarize_worker_done
from scripts.orca_contract import parse_capsule_list
from scripts.orca_scope_guard import check_test_integrity_violations
from scripts.orca_taskctl import expand_intent_to_capsule, parse_intent

INTENT = """schema: ORCA_TASK_INTENT_V1
role: builder
objective: 시험을 고친다
scope:
  - scripts/a.py
  - tests/test_a.py
"""


def _capsule(intent_text: str) -> str:
    return expand_intent_to_capsule(parse_intent(intent_text), task_id="task_x", run_id="run_x")


def test_tests_modifiable_reaches_capsule(tmp_path: Path) -> None:
    capsule = _capsule(INTENT + "tests_modifiable:\n  - tests/test_a.py\n")

    modifiable = parse_capsule_list(capsule, "tests_modifiable")
    assert modifiable == ["tests/test_a.py"]
    assert check_test_integrity_violations(tmp_path, ["M\ttests/test_a.py"], modifiable) == []


def test_tests_modifiable_outside_scope_is_rejected() -> None:
    with pytest.raises(ValueError, match="tests_modifiable"):
        _capsule(INTENT + "tests_modifiable:\n  - tests/test_other.py\n")


def test_capsule_without_tests_modifiable_has_no_key() -> None:
    assert "tests_modifiable" not in _capsule(INTENT)


def _summarize(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reported: dict[str, int],
    actual: dict[str, int],
) -> dict[str, Any]:
    reason = "건수 불일치: 'uv run pytest' 보고 건수와 실제 건수가 다름 (예시)"
    detail = {
        "command": "uv run pytest",
        "status": "fail",
        "reason": reason,
        "actual_exit_code": 0,
        "reported_counts": reported,
        "actual_counts": actual,
    }
    monkeypatch.setattr(
        summarize_worker_done,
        "verify_verification_truth",
        lambda **_: (False, [reason], [detail]),
    )
    report = tmp_path / "worker_done.json"
    report.write_text('{"verification": []}', encoding="utf-8")
    return summarize_worker_done.summarize_worker_report(report, repo_path=tmp_path, max_chars=4000)


def test_skip_to_pass_mismatch_is_explained_and_still_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    summary = _summarize(
        tmp_path,
        monkeypatch,
        {"passed": 16928, "skipped": 52},
        {"passed": 16933, "skipped": 47},
    )

    mismatch = [v for v in summary["violations"] if v.startswith("건수 불일치:")]
    assert len(mismatch) == 1
    assert "건너뜀이 5건 줄고 통과가 같은 수만큼 늘었습니다" in mismatch[0]
    assert summary["verification_details"][0]["reason"] == mismatch[0]
    assert summary["verification_details"][0]["status"] == "fail"
    assert summary["exit_code"] != 0


@pytest.mark.parametrize(
    "actual",
    [
        {"passed": 16933, "skipped": 52},
        {"passed": 16930, "skipped": 47},
        {"passed": 16923, "skipped": 57},
    ],
)
def test_other_mismatches_are_not_explained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, actual: dict[str, int]
) -> None:
    summary = _summarize(tmp_path, monkeypatch, {"passed": 16928, "skipped": 52}, actual)

    assert not any("건너뜀이" in v for v in summary["violations"])
    assert summary["exit_code"] != 0
