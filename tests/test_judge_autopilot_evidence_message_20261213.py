"""게이트 증거 커밋 제목이 평가 커밋마다 달라 반복 금지 검사에 걸리지 않는지 확인한다.

2026-12-13 후보 브랜치를 두 번 rebase 한 뒤 세 번째 게이트가 같은 제목 반복으로 거부됐다.
"""

from __future__ import annotations


def test_evidence_subjects_differ_per_commit_and_pass_validator() -> None:
    from scripts.judge_autopilot import gate_evidence_commit_message
    from scripts.validate_commit_message import validate_commit_message

    first = gate_evidence_commit_message("a" * 40)
    second = gate_evidence_commit_message("b" * 40)

    assert first != second
    ok, _ = validate_commit_message(second, recent_subjects=[first, first.replace("a", "c")])
    assert ok
