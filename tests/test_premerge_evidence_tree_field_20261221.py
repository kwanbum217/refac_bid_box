"""병합 결과 트리로 기록한 증거는 기록된 tree 필드로 대조합니다.

2026-12-21 병합 체인이 base 위에 브랜치를 병합한 임시 워크트리에서 전량 시험을
기록하자 증거 commit 이 base HEAD 가 되었습니다. 훅은 commit 의 트리(base 트리)를
병합 결과 트리와 비교해 정상 증거를 거부했고, 뒤처진 브랜치 병합이 모두 막혔습니다.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path

from tests.test_premerge_full_suite_gate import make_mock_runner

BASE_SHA = "b" * 40
BRANCH_SHA = "f" * 40
BASE_TREE = "1" * 40
MERGE_TREE = "2" * 40


def _runner(merge_tree: str):
    inner = make_mock_runner(branch="main", merge_head=BRANCH_SHA, head_sha=BASE_SHA)

    def run(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        argv = list(cmd)
        if argv == ["git", "write-tree"]:
            return subprocess.CompletedProcess(argv, 0, stdout=f"{merge_tree}\n", stderr="")
        if argv == ["git", "rev-parse", f"{BASE_SHA}^{{tree}}"]:
            return subprocess.CompletedProcess(argv, 0, stdout=f"{BASE_TREE}\n", stderr="")
        return inner(argv)

    return run


def _evidence(tmp_path: Path, tree: str) -> Path:
    from scripts.premerge_full_suite_gate import CANONICAL_FULL_SUITE_CMD

    path = tmp_path / "evidence.json"
    path.write_text(
        json.dumps(
            {
                "suite": "full",
                "target": "tests/",
                "command": " ".join(CANONICAL_FULL_SUITE_CMD),
                "commit": BASE_SHA,
                "tree": tree,
                "exit_code": 0,
                "summary": "10 passed in 1.0s",
            }
        ),
        encoding="utf-8",
    )
    return path


def test_merge_result_tree_evidence_with_base_commit_passes(tmp_path: Path) -> None:
    from scripts.premerge_full_suite_gate import verify_premerge_gate

    code, msg = verify_premerge_gate(
        evidence_path=_evidence(tmp_path, MERGE_TREE), runner=_runner(MERGE_TREE), no_reuse=True
    )
    assert code == 0, msg


def test_evidence_tree_field_mismatch_still_rejected(tmp_path: Path) -> None:
    from scripts.premerge_full_suite_gate import verify_premerge_gate

    code, msg = verify_premerge_gate(
        evidence_path=_evidence(tmp_path, "3" * 40), runner=_runner(MERGE_TREE), no_reuse=True
    )
    assert code == 1
    assert "일치하지 않습니다" in msg
