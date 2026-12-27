#!/usr/bin/env python3
"""
scripts/premerge_tests_modified_trailer.py

main 병합 커밋 메시지(prepare-commit-msg)에 승인 기록을 더합니다.
병합 대상 커밋의 Level 1 증거에 선언된 tests_modifiable 중 이번 병합이 실제로 바꾸거나
지운 파일만 Tests-Modified 트레일러로 적습니다. 시험이 약해졌는지는 판정하지 않으며
CI 의 scripts/test_outcome_compare.py 가 이 기록을 읽습니다.
MERGE_HEAD 가 없거나 main 이 아니면 아무것도 하지 않습니다.
"""

from __future__ import annotations

import subprocess  # nosec B404 - 고정된 인자 목록으로만 git 을 호출합니다
import sys
from pathlib import Path

_repo_root = Path(__file__).resolve().parent.parent
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))

from scripts.premerge_level1_gate import load_commit_evidence  # noqa: E402
from scripts.test_outcome_compare import APPROVE_KEY  # noqa: E402

TARGET_BRANCH = "main"


def _git_output(*args: str) -> str:
    proc = subprocess.run(  # nosec B603 B607
        ["git", *args], capture_output=True, encoding="utf-8", check=False
    )
    return proc.stdout if proc.returncode == 0 else ""


def merge_heads() -> list[str]:
    path = Path(_git_output("rev-parse", "--git-path", "MERGE_HEAD").strip())
    return path.read_text(encoding="utf-8").split() if path.is_file() else []


def declared_tests(heads: list[str]) -> set[str]:
    declared: set[str] = set()
    for head in heads:
        evidence, errors = load_commit_evidence(head)
        if evidence is None:
            print("\n".join(errors), file=sys.stderr)
            continue
        declared.update(evidence.get("tests_modifiable") or [])
    return declared


def changed_by_merge() -> set[str]:
    output = _git_output(
        "diff", "--cached", "--name-only", "-z", "--no-renames", "--diff-filter=MDT", "HEAD"
    )
    return {path for path in output.split("\0") if path.startswith("tests/")}


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    heads = merge_heads()
    if not heads or _git_output("branch", "--show-current").strip() != TARGET_BRANCH:
        return 0

    paths = sorted(declared_tests(heads) & changed_by_merge())
    if not paths:
        return 0
    if not args:
        print(
            "오류 [premerge-tests-modified]: 커밋 메시지 파일 경로가 없습니다.",
            file=sys.stderr,
        )
        return 1
    trailers = [token for path in paths for token in ("--trailer", f"{APPROVE_KEY}: {path}")]
    proc = subprocess.run(  # nosec B603 B607
        [
            "git",
            "interpret-trailers",
            "--in-place",
            "--no-divider",
            "--if-exists",
            "addIfDifferent",
            *trailers,
            args[0],
        ],
        check=False,
    )
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
