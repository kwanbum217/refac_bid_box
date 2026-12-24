#!/usr/bin/env python3
"""
scripts/frontend_verify.py

주요 화면 브라우저 여정을 한 번 실행하고 FRONTEND_VERIFY_V1 증거를 남기는 실행기입니다.
대상은 tests/e2e 디렉터리 전체의 test_*.py 파일이며, 실패한 여정을
다시 실행해 통과로 바꾸지 않습니다. 새 여정 파일이 추가되면 자동으로 포함됩니다.
결과는 항상 .orca/evidence/frontend_verify.json 에 기록하고, --record 를 주면
git 공통 디렉터리의 .cache/frontend_verify_evidence.json 에도 같은 증거를 기록해
main 병합 게이트가 사용하게 합니다.
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import subprocess  # nosec B404 - 고정된 인자 목록으로만 git 및 pytest 를 호출합니다
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

Runner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]

SCHEMA = "FRONTEND_VERIFY_V1"
DEFAULT_EVIDENCE_PATH = Path(".orca/evidence/frontend_verify.json")
SHARED_EVIDENCE_PATH = Path(".cache/frontend_verify_evidence.json")
JOURNEY_COMMAND = [
    "uv",
    "run",
    "pytest",
    "tests/e2e",
    "-v",
    "--tb=short",
]
SCREENSHOT_DIR = Path("test-results")
FAILED_OUTCOMES = frozenset({"failed", "error"})
SKIPPED_OUTCOMES = frozenset({"skipped"})
PLUGIN_MODULE = "scripts.frontend_verify"
REPORT_OPTION = "--frontend-verify-report"
REPORT_SCHEMA = "FRONTEND_VERIFY_PYTEST_REPORT_V1"
FRONTEND_DEPENDENCY_HINT = (
    "[frontend-verify] frontend/node_modules 가 없습니다. React 화면 여정은 건너뛰어지고 "
    "병합 게이트에서 막히므로 먼저 `npm --prefix frontend ci` 를 실행한 뒤 다시 실행하십시오."
)
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_SERIAL_LINE_RE = re.compile(
    r"^(?P<nodeid>tests/[^\s]+::[^\s]+)\s+"
    r"(?P<status>PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\b(?P<rest>.*)$"
)
_XDIST_LINE_RE = re.compile(
    r"^(?:\[gw\d+\]\s*)?\[\s*\d+%\]\s*"
    r"(?P<status>PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\s+"
    r"(?P<nodeid>tests/[^\s]+::[^\s]+)(?P<rest>.*)$"
)
_SKIPPED_REASON_RE = re.compile(r"^\((?P<reason>.*?)\)")
_SUMMARY_TOKEN_RE = re.compile(
    r"(?P<count>\d+)\s+(?P<label>passed|failed|skipped|xfailed|xpassed|errors?|warnings?|deselected|rerun)\b"
)
_SUMMARY_OUTCOME_KEYS = ("passed", "failed", "skipped", "xfail", "xpass", "error")

_OUTCOME_ALIASES = {
    "PASSED": "passed",
    "FAILED": "failed",
    "ERROR": "error",
    "SKIPPED": "skipped",
    "XFAIL": "xfail",
    "XPASS": "xpass",
}
_PLUGIN_JOURNEYS: dict[str, dict[str, str]] = {}
_PLUGIN_XDIST_JOURNEYS: dict[str, dict[str, str]] = {}
_PLUGIN_WORKER_ERRORS: list[str] = []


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
    """pytest -v 출력에서 직렬·xdist 여정별 nodeid 와 outcome 을 순서대로 추출합니다."""
    cleaned = _ANSI_RE.sub("", pytest_output)
    journeys: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        match = _SERIAL_LINE_RE.match(line) or _XDIST_LINE_RE.match(line)
        if not match:
            continue
        nodeid = match.group("nodeid")
        status = match.group("status")
        if nodeid in seen:
            continue
        seen.add(nodeid)
        journey = {"nodeid": nodeid, "outcome": _OUTCOME_ALIASES[status]}
        if status == "SKIPPED":
            remainder = (match.group("rest") or "").strip()
            reason_match = _SKIPPED_REASON_RE.match(remainder)
            if reason_match and reason_match.group("reason").strip():
                journey["reason"] = reason_match.group("reason").strip()
        journeys.append(journey)
    return journeys


def parse_pytest_summary(pytest_output: str) -> dict[str, int] | None:
    """pytest 마지막 요약 줄에서 결과 종류별 건수를 읽습니다. 요약 줄이 없으면 None 입니다."""
    cleaned = _ANSI_RE.sub("", pytest_output)
    for line in reversed(cleaned.splitlines()):
        stripped = line.strip()
        if not stripped:
            continue
        has_duration = " in " in stripped or bool(re.search(r"\d+(?:\.\d+)?s", stripped))
        if not has_duration:
            continue
        matches = list(_SUMMARY_TOKEN_RE.finditer(stripped))
        if not matches:
            continue
        summary: dict[str, int] = {}
        for match in matches:
            label = match.group("label")
            count = int(match.group("count"))
            key = {
                "passed": "passed",
                "failed": "failed",
                "skipped": "skipped",
                "xfailed": "xfail",
                "xpassed": "xpass",
                "error": "error",
                "errors": "error",
            }.get(label)
            if key is None:
                continue
            summary[key] = summary.get(key, 0) + count
        if summary:
            return summary
    return None


def load_pytest_report(path: Path) -> tuple[list[dict[str, str]], list[str]]:
    """pytest 플러그인이 남긴 여정별 결과 JSON 을 읽습니다."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("결과 파일 최상위가 객체가 아닙니다")
    raw_journeys = data.get("journeys")
    if not isinstance(raw_journeys, list):
        raise ValueError("결과 파일에 journeys 배열이 없습니다")
    journeys: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw_journeys:
        if not isinstance(item, dict):
            raise ValueError("여정 항목이 객체가 아닙니다")
        nodeid = item.get("nodeid")
        outcome = item.get("outcome")
        if not isinstance(nodeid, str) or not nodeid:
            raise ValueError("여정 nodeid 가 문자열이 아닙니다")
        if outcome not in {"passed", "failed", "error", "skipped", "xfail", "xpass"}:
            raise ValueError(f"알 수 없는 여정 outcome 입니다: {outcome!r}")
        if nodeid in seen:
            continue
        seen.add(nodeid)
        journey = {"nodeid": nodeid, "outcome": str(outcome)}
        reason = item.get("reason")
        if isinstance(reason, str) and reason.strip():
            journey["reason"] = reason.strip()
        journeys.append(journey)
    raw_errors = data.get("worker_errors", [])
    if not isinstance(raw_errors, list):
        raise ValueError("worker_errors 가 배열이 아닙니다")
    worker_errors = [str(error).strip() for error in raw_errors if str(error).strip()]
    return journeys, worker_errors


def _report_reason(report: Any) -> str | None:
    longrepr = getattr(report, "longrepr", None)
    if isinstance(longrepr, tuple) and len(longrepr) >= 3:
        reason = str(longrepr[2]).strip()
    elif longrepr is not None:
        reason = str(longrepr).strip()
    else:
        return None
    if reason.startswith("Skipped: "):
        reason = reason[len("Skipped: ") :].strip()
    first_line = reason.splitlines()[0].strip() if reason else ""
    return first_line or None


def _record_pytest_report(report: Any) -> None:
    nodeid = getattr(report, "nodeid", None)
    if not isinstance(nodeid, str) or "::" not in nodeid:
        return
    when = getattr(report, "when", "")
    outcome = getattr(report, "outcome", "")
    wasxfail = hasattr(report, "wasxfail")
    recorded: str | None = None
    reason: str | None = None
    if when == "setup":
        if outcome == "failed":
            recorded = "error"
        elif outcome == "skipped":
            recorded = "xfail" if wasxfail else "skipped"
            if recorded == "skipped":
                reason = _report_reason(report)
        else:
            return
    elif when == "call":
        if outcome == "failed":
            recorded = "failed"
        elif outcome == "skipped":
            recorded = "xfail" if wasxfail else "skipped"
            if recorded == "skipped":
                reason = _report_reason(report)
        elif outcome == "passed":
            recorded = "xpass" if wasxfail else "passed"
        else:
            return
    elif when == "teardown":
        if outcome == "failed":
            recorded = "error"
        else:
            return
    else:
        return
    existing = _PLUGIN_JOURNEYS.get(nodeid)
    if existing is not None:
        existing_outcome = existing.get("outcome")
        if existing_outcome in {"failed", "error"} and recorded != "error":
            return
    journey: dict[str, str] = {"nodeid": nodeid, "outcome": recorded}
    if reason:
        journey["reason"] = reason
    _PLUGIN_JOURNEYS[nodeid] = journey


def pytest_addoption(parser: Any) -> None:
    parser.addoption(
        REPORT_OPTION,
        action="store",
        default=None,
        help="화면 검증 실행기가 여정별 결과 JSON 을 기록할 경로입니다.",
    )


def pytest_sessionstart(session: Any) -> None:
    _PLUGIN_JOURNEYS.clear()
    _PLUGIN_XDIST_JOURNEYS.clear()
    _PLUGIN_WORKER_ERRORS.clear()


def pytest_runtest_logreport(report: Any) -> None:
    _record_pytest_report(report)


def pytest_testnodedown(node: Any, error: Any) -> None:
    worker_output = getattr(node, "workeroutput", None) or {}
    for item in worker_output.get("frontend_verify_journeys", []) or []:
        if not isinstance(item, dict):
            continue
        nodeid = item.get("nodeid")
        outcome = item.get("outcome")
        if isinstance(nodeid, str) and isinstance(outcome, str):
            _PLUGIN_XDIST_JOURNEYS[nodeid] = item
    if error:
        _PLUGIN_WORKER_ERRORS.append(str(error).strip() or "xdist worker 오류")


def pytest_sessionfinish(session: Any, exitstatus: int) -> None:
    config = session.config
    report_path = config.getoption("frontend_verify_report", None)
    if not report_path:
        return
    if hasattr(config, "workerinput"):
        config.workeroutput["frontend_verify_journeys"] = list(_PLUGIN_JOURNEYS.values())
        return
    combined = dict(_PLUGIN_XDIST_JOURNEYS)
    combined.update(_PLUGIN_JOURNEYS)
    payload: dict[str, Any] = {
        "schema": REPORT_SCHEMA,
        "journeys": [combined[nodeid] for nodeid in sorted(combined)],
    }
    if _PLUGIN_WORKER_ERRORS:
        payload["worker_errors"] = sorted(_PLUGIN_WORKER_ERRORS)
    path = Path(str(report_path))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def missing_frontend_dependencies(root: Path | None = None) -> bool:
    frontend = (root or Path.cwd()) / "frontend"
    return (frontend / "package.json").is_file() and not (frontend / "node_modules").is_dir()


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
    target = evidence_path or DEFAULT_EVIDENCE_PATH

    if missing_frontend_dependencies():
        print(FRONTEND_DEPENDENCY_HINT)
        evidence = build_evidence(
            commit=commit,
            tree=tree,
            worktree_clean=clean,
            journeys=[],
            exit_code=1,
        )
        write_evidence(target, evidence)
        if record:
            shared_target = shared_evidence_path or resolve_shared_evidence_path(runner)
            write_evidence(shared_target, evidence)
        return 1, evidence, target

    target.parent.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".pytest-report-") as report_dir:
        report_path = Path(report_dir) / "journeys.json"
        command = [
            *JOURNEY_COMMAND,
            "-p",
            PLUGIN_MODULE,
            REPORT_OPTION,
            str(report_path),
        ]
        proc = runner(command)
        combined = f"{proc.stdout}\n{proc.stderr}"
        journeys: list[dict[str, str]] = []
        if report_path.is_file():
            try:
                journeys, worker_errors = load_pytest_report(report_path)
            except (OSError, ValueError, TypeError) as exc:
                problems.append(f"pytest 결과 파일을 읽지 못했습니다: {exc}")
            else:
                for error in worker_errors:
                    problems.append(f"xdist worker 오류: {error}")
        else:
            journeys = parse_journey_outcomes(combined)

        journeys.sort(key=lambda journey: str(journey.get("nodeid", "")))
        if not journeys:
            problems.append("확인한 여정이 0건입니다")

        summary = parse_pytest_summary(combined)
        if summary is not None:
            summary_total = sum(summary.get(key, 0) for key in _SUMMARY_OUTCOME_KEYS)
            if summary_total != len(journeys):
                problems.append(
                    f"pytest 요약 결과 수({summary_total})와 기록한 여정 수({len(journeys)})가 다릅니다"
                )
            if summary.get("error", 0) > 0:
                problems.append(f"pytest 오류가 {summary.get('error', 0)}건 있습니다")
        if "ERROR collecting" in combined:
            problems.append("pytest 수집 오류가 있습니다")

        failed_count = sum(1 for journey in journeys if journey.get("outcome") in FAILED_OUTCOMES)
        if failed_count > 0:
            problems.append(f"실패한 여정이 {failed_count}건 있습니다")

        exit_code = proc.returncode
        if problems and exit_code == 0:
            exit_code = 1
        for problem in problems:
            print(f"[frontend-verify] {problem}")

    evidence = build_evidence(
        commit=commit,
        tree=tree,
        worktree_clean=clean,
        journeys=journeys,
        exit_code=exit_code,
    )
    write_evidence(target, evidence)
    if record:
        shared_target = shared_evidence_path or resolve_shared_evidence_path(runner)
        write_evidence(shared_target, evidence)
    return exit_code, evidence, target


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
