#!/usr/bin/env python3
"""
scripts/frontend_verify.py

주요 화면 브라우저 여정을 한 번 실행하고 FRONTEND_VERIFY_V1 증거를 남기는 실행기입니다.
대상은 tests/e2e/test_core4_journey.py 와 tests/e2e/test_react_spa.py 이며, 실패한 여정을
다시 실행해 통과로 바꾸지 않습니다. 결과는 항상 .orca/evidence/frontend_verify.json 에
기록하고, --record 를 주면 git 공통 디렉터리의 .cache/frontend_verify_evidence.json 에도
같은 증거를 기록해 main 병합 게이트가 사용하게 합니다.
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import subprocess  # nosec B404 - 고정된 인자 목록으로만 git 및 pytest 를 호출합니다
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

Runner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]

SCHEMA = "FRONTEND_VERIFY_V1"
DEFAULT_EVIDENCE_PATH = Path(".orca/evidence/frontend_verify.json")
SHARED_EVIDENCE_PATH = Path(".cache/frontend_verify_evidence.json")
JOURNEY_TEST_FILES = (
    "tests/e2e/test_core4_journey.py",
    "tests/e2e/test_react_spa.py",
)
JOURNEY_COMMAND = [
    "uv",
    "run",
    "pytest",
    *JOURNEY_TEST_FILES,
    "-v",
    "--tb=short",
]
SCREENSHOT_DIR = Path("test-results")
FAILED_OUTCOMES = frozenset({"failed", "error"})
SKIPPED_OUTCOMES = frozenset({"skipped"})
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_VERBOSE_LINE_RE = re.compile(
    r"^(tests/[^\s]+::[^\s]+)\s+(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\b"
)
_SKIPPED_REASON_RE = re.compile(r"^\((?P<reason>.*?)\)")

_OUTCOME_ALIASES = {
    "PASSED": "passed",
    "FAILED": "failed",
    "ERROR": "error",
    "SKIPPED": "skipped",
    "XFAIL": "xfail",
    "XPASS": "xpass",
}


def run_process(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """셸 없이 고정 토큰 인자 목록으로 프로세스를 실행합니다."""
    return subprocess.run(  # nosec B603 - 호출부가 고정 토큰 목록을 전달합니다
        list(cmd),
        capture_output=True,
        text=True,
        check=False,
    )


def _git_output(runner: Runner, args: Sequence[str]) -> str | None:
    proc = runner(["git", *args])
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def head_commit(runner: Runner) -> str:
    return _git_output(runner, ["rev-parse", "HEAD"]) or ""


def head_tree(runner: Runner) -> str:
    return _git_output(runner, ["rev-parse", "HEAD^{tree}"]) or ""


def worktree_is_clean(runner: Runner) -> bool:
    proc = runner(["git", "status", "--porcelain"])
    return proc.returncode == 0 and not proc.stdout.strip()


def resolve_shared_evidence_path(runner: Runner) -> Path:
    """git 공통 디렉터리 기준 공유 증거 경로를 계산합니다."""
    common = _git_output(runner, ["rev-parse", "--git-common-dir"])
    if not common:
        return SHARED_EVIDENCE_PATH
    common_dir = Path(common)
    if common_dir.name == ".git":
        return common_dir.parent / SHARED_EVIDENCE_PATH
    return common_dir / SHARED_EVIDENCE_PATH


def parse_journey_outcomes(pytest_output: str) -> list[dict[str, str]]:
    """pytest -v 출력에서 여정별 nodeid 와 outcome 을 순서대로 추출합니다."""
    cleaned = _ANSI_RE.sub("", pytest_output)
    journeys: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw_line in cleaned.splitlines():
        match = _VERBOSE_LINE_RE.match(raw_line.strip())
        if not match:
            continue
        nodeid, status = match.group(1), match.group(2)
        if nodeid in seen:
            continue
        seen.add(nodeid)
        journey = {"nodeid": nodeid, "outcome": _OUTCOME_ALIASES[status]}
        if status == "SKIPPED":
            remainder = raw_line.strip()[match.end() :].strip()
            reason_match = _SKIPPED_REASON_RE.match(remainder)
            if reason_match and reason_match.group("reason").strip():
                journey["reason"] = reason_match.group("reason").strip()
        journeys.append(journey)
    return journeys


def summarize_journeys(journeys: Sequence[dict[str, str]]) -> dict[str, int]:
    """여정 결과를 passed, failed, skipped, other 로 나눠 셉니다."""
    counts = {"passed": 0, "failed": 0, "skipped": 0, "other": 0}
    for journey in journeys:
        outcome = journey.get("outcome")
        if outcome == "passed":
            counts["passed"] += 1
        elif outcome in FAILED_OUTCOMES:
            counts["failed"] += 1
        elif outcome in SKIPPED_OUTCOMES:
            counts["skipped"] += 1
        else:
            counts["other"] += 1
    return counts


def sanitize_artifact_name(name: str) -> str:
    """tests/e2e/conftest.py 와 같은 규칙으로 산출물 파일명을 정제합니다."""
    return re.sub(r"[^\w\-.]", "_", name)


def failure_screenshot_path(nodeid: str) -> str:
    """실패한 여정에 conftest 가 저장하는 전체 페이지 스크린샷 경로입니다."""
    test_name = nodeid.rsplit("::", 1)[-1]
    safe_name = sanitize_artifact_name(test_name)
    return (SCREENSHOT_DIR / f"{safe_name}.png").as_posix()


def failure_screenshots(journeys: Sequence[dict[str, str]]) -> list[str]:
    paths: list[str] = []
    for journey in journeys:
        if journey.get("outcome") in FAILED_OUTCOMES:
            path = failure_screenshot_path(journey.get("nodeid", ""))
            if path not in paths:
                paths.append(path)
    return paths


def build_evidence(
    *,
    commit: str,
    tree: str,
    worktree_clean: bool,
    journeys: list[dict[str, str]],
    exit_code: int,
    executed_at: str | None = None,
) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "commit": commit,
        "tree": tree,
        "worktree_clean": worktree_clean,
        "executed_at": executed_at or datetime.datetime.now(datetime.UTC).isoformat(),
        "journeys": journeys,
        "counts": summarize_journeys(journeys),
        "failure_screenshots": failure_screenshots(journeys),
        "exit_code": exit_code,
    }


def write_evidence(path: Path, evidence: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def run_frontend_verify(
    *,
    evidence_path: Path | None = None,
    shared_evidence_path: Path | None = None,
    record: bool = False,
    runner: Runner = run_process,
) -> tuple[int, dict[str, Any], Path]:
    """브라우저 여정을 한 번 실행하고 증거 파일을 기록합니다."""
    commit = head_commit(runner)
    tree = head_tree(runner)
    clean = worktree_is_clean(runner)

    proc = runner(JOURNEY_COMMAND)
    combined = f"{proc.stdout}\n{proc.stderr}"
    journeys = parse_journey_outcomes(combined)
    evidence = build_evidence(
        commit=commit,
        tree=tree,
        worktree_clean=clean,
        journeys=journeys,
        exit_code=proc.returncode,
    )

    target = evidence_path or DEFAULT_EVIDENCE_PATH
    write_evidence(target, evidence)
    if record:
        shared_target = shared_evidence_path or resolve_shared_evidence_path(runner)
        write_evidence(shared_target, evidence)
    return proc.returncode, evidence, target


def parse_arguments(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="주요 화면 브라우저 여정을 실행하고 FRONTEND_VERIFY_V1 증거를 기록합니다."
    )
    parser.add_argument(
        "--record",
        action="store_true",
        help="git 공통 디렉터리의 .cache/frontend_verify_evidence.json 에도 증거를 기록합니다.",
    )
    parser.add_argument(
        "--evidence-path",
        type=Path,
        default=None,
        help=f"로컬 증거 JSON 경로 (기본값: {DEFAULT_EVIDENCE_PATH})",
    )
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None,
    runner: Runner = run_process,
) -> int:
    args = parse_arguments(argv)
    exit_code, evidence, target = run_frontend_verify(
        evidence_path=args.evidence_path,
        record=args.record,
        runner=runner,
    )
    counts = evidence.get("counts") or summarize_journeys(evidence["journeys"])
    print(
        f"[frontend-verify] exit_code={exit_code} journeys={len(evidence['journeys'])} "
        f"passed={counts['passed']} failed={counts['failed']} "
        f"skipped={counts['skipped']} other={counts['other']} evidence={target}"
    )
    for journey in evidence["journeys"]:
        if journey.get("outcome") not in SKIPPED_OUTCOMES:
            continue
        reason = journey.get("reason")
        suffix = f" ({reason})" if reason else ""
        print(f"[frontend-verify] skipped: {journey['nodeid']}{suffix}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
