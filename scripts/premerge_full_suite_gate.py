#!/usr/bin/env python3
"""
scripts/premerge_full_suite_gate.py

main 브랜치 병합 시 전량 테스트 실행 및 통과 증거를 기계적으로 검증하는 게이트 스크립트입니다.
pre-commit 프레임워크의 prepare-commit-msg 스테이지에서 실행되어, 병합 커밋(commit source == "merge")
생성 시점에 전량 테스트 통과 증거 없이 수동 git merge 또는 도구 병합이 이루어지는 것을
fail-closed 방식으로 차단합니다. 일반 커밋(message, template, squash, commit 등)은 즉시 통과합니다.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import json
import os
import re
import shlex
import subprocess  # nosec B404 - 고정된 인자 목록으로만 git 및 pytest를 호출합니다
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

Runner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]

DEFAULT_EVIDENCE_PATH = Path(".cache/premerge_full_suite_evidence.json")
BATCH_EVIDENCE_PATH = Path(".cache/premerge_full_suite_evidence.batch.json")
BYPASS_ENV_VAR = "BYPASS_PREMERGE_FULL_SUITE_GATE"
GITHUB_FULL_SUITE_EVIDENCE_ENV_VAR = "PREMERGE_GITHUB_FULL_SUITE_EVIDENCE"
GITHUB_CI_WORKFLOW = "ci.yml"
# Windows 시험은 windows-daily.yml 하루 1회 실행으로 분리되어 병합 조건이 아닙니다.
GITHUB_REQUIRED_PLATFORMS = ("ubuntu-latest",)
GITHUB_REQUIRED_PYTHON = "3.11"
CANONICAL_FULL_SUITE_CMD = ["uv", "run", "pytest", "tests/", "-q", "-m", "not data_assets"]
MAX_FAILED_TESTS_RECORDED = 50
MAX_FAILED_TESTS_IN_MESSAGE = 10
MAX_FAILED_TEST_MESSAGES_RECORDED = 20
MAX_FAILED_TEST_MESSAGE_CHARS = 300
PYTEST_WARNING_BUDGET = 0
MAX_WARNINGS_RECORDED = 10
MAX_WARNINGS_IN_MESSAGE = 10
MAX_WARNING_MESSAGE_CHARS = 300
WARNING_SUMMARY_MARKER = "warnings summary"
UNPARSED_WARNING_MESSAGE = "(문구를 해석하지 못한 경고)"
E2E_WARNING_PREFIX = "tests/e2e"
FAILURE_RECORD_DIR = Path(".cache/premerge_failures")
FAILURE_RECORD_MAX_FILES = 50
FAILURE_RECORD_OUTPUT_TAIL_LINES = 200
FAILURE_RECORD_NAME_RE = re.compile(r"^\d{8}T\d{12}Z_[0-9a-f]{8}\.json$")
_URL_CREDENTIAL_RE = re.compile(r"(?i)([a-z][a-z0-9+.\-]*://)([^/\s:@\"']+):([^/\s@\"']+)@")
_SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)\b([A-Za-z0-9_.-]*(?:KEY|TOKEN|PASSWORD|SECRET|WEBHOOK)[A-Za-z0-9_.-]*)"
    r"(\s*[:=]\s*)([\"']?)([^\s\"',;]+)(\3)"
)


def run_process(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """셸 없이 고정 토큰 인자 목록으로 프로세스를 실행합니다."""
    return subprocess.run(  # nosec B603 - 호출부가 고정 토큰 목록을 전달합니다
        list(cmd),
        capture_output=True,
        text=True,
        check=False,
    )


def _scope_helpers() -> Any:
    """조율 도구 시험 범위 판정 모듈을 불러옵니다."""
    from scripts import orca_test_scope as test_scope

    return test_scope


def is_bypass_active() -> bool:
    """우회 환경변수가 설정되어 있는지 단일 판정합니다."""
    val = os.environ.get(BYPASS_ENV_VAR, "").strip().lower()
    return val in {"1", "true", "yes"}


def is_github_full_suite_evidence_enabled() -> bool:
    """GitHub 전량 시험 증거 수용 경로가 켜져 있는지 판정합니다(기본 꺼짐)."""
    val = os.environ.get(GITHUB_FULL_SUITE_EVIDENCE_ENV_VAR, "").strip().lower()
    return val in {"1", "true", "yes"}


def expected_github_full_suite_job_names() -> list[str]:
    """GitHub 증거에서 모두 성공해야 하는 조각 및 누락 대조 job 이름을 돌려줍니다."""
    from scripts.ci_shard_tests import CROSS_PLATFORM_SHARD_IDS

    names: list[str] = []
    for platform in GITHUB_REQUIRED_PLATFORMS:
        for shard_id in CROSS_PLATFORM_SHARD_IDS:
            names.append(f"Test shard ({platform}, py{GITHUB_REQUIRED_PYTHON}, {shard_id})")
        names.append(f"Test shard verify ({platform}, py{GITHUB_REQUIRED_PYTHON})")
    return names


def _github_failure(message: str) -> tuple[int, str]:
    return 1, f"[premerge-gate] GitHub 전량 시험 증거 거부: {message}"


def verify_github_full_suite_evidence(
    *,
    commit_sha: str,
    merge_tree: str,
    runner: Runner = run_process,
) -> tuple[int, str]:
    """GitHub 조각 CI 증거가 병합 결과 트리와 정확히 일치하고 전부 성공했는지 검증합니다."""
    if not commit_sha:
        return _github_failure("시험할 커밋 SHA 가 비어 있습니다.")
    if not merge_tree:
        return _github_failure("병합 결과 트리를 계산하지 못했습니다.")

    tested_tree = _get_tree_sha_runner(runner, f"{commit_sha}^{{tree}}")
    if not tested_tree:
        return _github_failure(f"시험한 커밋의 트리를 확인할 수 없습니다: {commit_sha}")
    if tested_tree != merge_tree:
        return _github_failure(
            f"시험한 커밋 트리({tested_tree[:8]})가 "
            f"병합 결과 트리({merge_tree[:8]})와 일치하지 않습니다."
        )

    list_cmd = [
        "gh",
        "run",
        "list",
        "--workflow",
        GITHUB_CI_WORKFLOW,
        "--commit",
        commit_sha,
        "--limit",
        "10",
        "--json",
        "databaseId,headSha,status,conclusion",
    ]
    try:
        list_proc = runner(list_cmd)
    except (OSError, subprocess.SubprocessError) as exc:
        return _github_failure(f"실행 조회 실패: {exc}")
    if list_proc.returncode != 0:
        detail = (list_proc.stderr or "").strip() or "gh run list 실패"
        return _github_failure(f"실행 조회 실패: {detail}")
    try:
        runs = json.loads(list_proc.stdout or "[]")
    except json.JSONDecodeError as exc:
        return _github_failure(f"실행 목록 응답 해석 실패: {exc}")
    if not isinstance(runs, list):
        return _github_failure("실행 목록 응답이 배열이 아닙니다.")

    matching = [
        run
        for run in runs
        if isinstance(run, dict) and str(run.get("headSha") or "").lower() == commit_sha.lower()
    ]
    if not matching:
        return _github_failure(f"커밋 {commit_sha[:12]} 의 GitHub CI 실행을 찾지 못했습니다.")

    def _run_id(item: dict[str, Any]) -> int:
        try:
            return int(item.get("databaseId") or 0)
        except (TypeError, ValueError):
            return 0

    latest = max(matching, key=_run_id)
    latest_status = str(latest.get("status") or "")
    if latest_status != "completed":
        return _github_failure(
            f"실행이 아직 진행 중입니다(status: {latest_status or '알 수 없음'})."
        )
    if latest.get("conclusion") != "success":
        return _github_failure(
            f"실행이 성공하지 못했습니다(conclusion: {latest.get('conclusion') or '없음'})."
        )
    run_id = str(latest.get("databaseId") or "")
    if not run_id:
        return _github_failure("실행 ID 가 없습니다.")

    try:
        view_proc = runner(
            [
                "gh",
                "run",
                "view",
                run_id,
                "--json",
                "headSha,status,conclusion,jobs",
            ]
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return _github_failure(f"실행 상세 조회 실패: {exc}")
    if view_proc.returncode != 0:
        detail = (view_proc.stderr or "").strip() or "gh run view 실패"
        return _github_failure(f"실행 상세 조회 실패: {detail}")
    try:
        run_data = json.loads(view_proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        return _github_failure(f"실행 상세 응답 해석 실패: {exc}")
    if not isinstance(run_data, dict):
        return _github_failure("실행 상세 응답이 객체가 아닙니다.")
    if str(run_data.get("headSha") or "").lower() != commit_sha.lower():
        return _github_failure("실행 상세의 커밋 SHA 가 시험 대상 커밋과 다릅니다.")
    if str(run_data.get("status") or "") != "completed":
        return _github_failure(
            f"실행 상세가 완료 상태가 아닙니다(status: {run_data.get('status') or '알 수 없음'})."
        )
    if run_data.get("conclusion") != "success":
        return _github_failure(
            f"실행 상세 결론이 성공이 아닙니다(conclusion: {run_data.get('conclusion') or '없음'})."
        )

    raw_jobs = run_data.get("jobs")
    jobs = [job for job in raw_jobs if isinstance(job, dict)] if isinstance(raw_jobs, list) else []
    by_name: dict[str, dict[str, Any]] = {}
    for job in jobs:
        name = str(job.get("name") or "")
        if name:
            by_name[name] = job
    failures: list[str] = []
    for expected_name in expected_github_full_suite_job_names():
        job = by_name.get(expected_name)
        if job is None:
            failures.append(f"필수 job 이 없습니다: {expected_name}")
            continue
        if str(job.get("status") or "") != "completed":
            failures.append(f"job 이 진행 중입니다: {expected_name}")
            continue
        if job.get("conclusion") != "success":
            failures.append(
                f"job 이 성공하지 못했습니다: {expected_name} "
                f"(conclusion: {job.get('conclusion') or '없음'})"
            )
    if failures:
        return _github_failure("\n".join(failures[:10]))
    return 0, (
        "[premerge-gate] GitHub 전량 시험 증거 검증 통과 "
        f"(commit: {commit_sha[:8]}, tree: {merge_tree[:8]}, run: {run_id})"
    )


def is_full_suite_command(command: str) -> tuple[bool, str]:
    """테스트 실행 명령이 개별 파일/노드가 아닌 전량 테스트(tests/)를 대상으로 하는지 검증합니다."""
    if not command or not command.strip():
        return False, "증거에 테스트 실행 명령(command)이 누락되었거나 비어 있습니다."

    try:
        tokens = shlex.split(command)
    except ValueError as exc:
        return False, f"명령 구문 분석 실패: {exc}"

    if not any("pytest" in tok for tok in tokens):
        return False, f"pytest 실행 명령이 아닙니다: {command}"

    # 개별 테스트 파일(.py)이나 노드 ID(::)가 인자로 포함되어 있는지 검사
    for tok in tokens:
        if tok.endswith(".py") or ".py::" in tok or "::" in tok:
            return False, f"전체 테스트가 아닌 특정 파일/테스트 대상 실행입니다: {tok}"

    # tests 전체 디렉터리가 대상에 포함되어 있는지 검사
    has_tests_target = any(tok in {"tests", "tests/", "./tests", "./tests/"} for tok in tokens)
    if not has_tests_target:
        return False, f"전체 테스트 디렉터리(tests/)가 대상에 포함되지 않았습니다: {command}"

    return True, ""


def _canonical_full_suite_command() -> str:
    return " ".join(CANONICAL_FULL_SUITE_CMD)


def _recent_main_full_suite_pass(
    runner: Runner, records_dir: Path, base_ref: str
) -> dict[str, Any] | None:
    return _scope_helpers().find_main_full_suite_pass(
        Path.cwd(),
        runner=runner,
        records_dir=records_dir,
        base_ref=base_ref or "main",
        canonical_command=_canonical_full_suite_command(),
    )


def _decide_test_scope(
    changed_files: list[str] | None,
    *,
    runner: Runner,
    records_dir: Path,
    base_ref: str,
) -> Any:
    scope = _scope_helpers()
    excluded = scope.load_excluded_tests(Path.cwd())
    daily_full_pass = False
    if (
        excluded
        and changed_files is not None
        and not scope.find_sensitive_changes(changed_files, excluded)
    ):
        daily_full_pass = _recent_main_full_suite_pass(runner, records_dir, base_ref) is not None
    return scope.decide_scope(
        changed_files=changed_files,
        daily_full_pass=daily_full_pass,
        excluded_tests=excluded,
    )


def _validate_reduced_evidence(
    command_str: str,
    changed_files: list[str] | None,
    *,
    runner: Runner,
    records_dir: Path,
    base_ref: str,
) -> tuple[bool, str]:
    scope = _scope_helpers()
    excluded = scope.load_excluded_tests(Path.cwd())
    valid, reason = scope.reduced_command_matches(command_str, CANONICAL_FULL_SUITE_CMD, excluded)
    if not valid:
        return False, reason
    if changed_files is None:
        return (
            False,
            "병합 결과의 변경 파일을 확인할 수 없어 축소 시험 증거를 검증할 수 없습니다.",
        )
    sensitive = scope.find_sensitive_changes(changed_files, excluded)
    if sensitive:
        preview = ", ".join(sensitive[:5])
        return False, (
            "조율 도구 관련 파일이 바뀐 병합의 축소 시험 증거는 사용할 수 없습니다 "
            f"({len(sensitive)}건: {preview})."
        )
    if _recent_main_full_suite_pass(runner, records_dir, base_ref) is None:
        return False, (
            "최근 24시간 안에 조율 도구 시험까지 포함한 main 전량 통과 기록이 없어 "
            "축소 시험 증거를 검증할 수 없습니다."
        )
    return True, ""


def parse_pytest_counts(summary: str) -> dict[str, int]:
    """pytest 요약 줄에서 passed, failed, skipped 건수를 추출합니다."""
    counts = {"passed": 0, "failed": 0, "skipped": 0}
    for match in re.finditer(r"(\d+)\s+(passed|failed|skipped|error|errors)", summary):
        val = int(match.group(1))
        key = match.group(2)
        if key.startswith("error"):
            key = "failed"
        counts[key] = counts.get(key, 0) + val
    return counts


SUMMARY_HEADER_MARKER = "short test summary info"
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*m")


def extract_failed_nodeids(output: str) -> list[str]:
    """pytest short test summary info 의 FAILED/ERROR 줄에서 실패 nodeid 만 추출합니다.

    줄 앞뒤 공백과 ' - ' 뒤 실패 메시지를 버리고, 중복을 제거하되 출현 순서를 유지합니다.
    요약 머리줄이 있으면 마지막 머리줄 뒤만 훑어 테스트 본문 로그나 traceback 의
    'FAILED ' 로 시작하는 줄을 잡지 않습니다. 색상 코드(ANSI escape)는 판정 전에 제거합니다.
    """
    lines = [ANSI_ESCAPE_RE.sub("", raw_line) for raw_line in output.splitlines()]
    header_indexes = [i for i, line in enumerate(lines) if SUMMARY_HEADER_MARKER in line]
    if header_indexes:
        lines = lines[header_indexes[-1] + 1 :]
    nodeids: list[str] = []
    seen: set[str] = set()
    for raw_line in lines:
        line = raw_line.strip()
        if not (line.startswith("FAILED ") or line.startswith("ERROR ")):
            continue
        nodeid = line.split(" ", 1)[1].split(" - ", 1)[0].strip()
        if not nodeid or nodeid in seen:
            continue
        seen.add(nodeid)
        nodeids.append(nodeid)
    return nodeids


def extract_failed_test_messages(
    output: str,
    *,
    max_tests: int = MAX_FAILED_TEST_MESSAGES_RECORDED,
    max_chars: int = MAX_FAILED_TEST_MESSAGE_CHARS,
) -> dict[str, str]:
    """pytest short test summary 에서 실패 시험별 단언 메시지 첫 줄을 추출합니다.

    노드 ID 와 메시지를 함께 남겨야 원인 확정이 막힐 때 증거만으로 추적할 수 있습니다.
    항목 수와 길이를 상한으로 잘라 증거 JSON 이 비대해지지 않게 합니다.
    """
    lines = [ANSI_ESCAPE_RE.sub("", raw_line) for raw_line in output.splitlines()]
    header_indexes = [i for i, line in enumerate(lines) if SUMMARY_HEADER_MARKER in line]
    if header_indexes:
        lines = lines[header_indexes[-1] + 1 :]
    messages: dict[str, str] = {}
    for raw_line in lines:
        line = raw_line.strip()
        if not (line.startswith("FAILED ") or line.startswith("ERROR ")):
            continue
        rest = line.split(" ", 1)[1]
        nodeid, separator, detail = rest.partition(" - ")
        nodeid = nodeid.strip()
        if not nodeid or nodeid in messages:
            continue
        first_line = detail.splitlines()[0].strip() if separator and detail.strip() else ""
        messages[nodeid] = first_line[:max_chars]
        if len(messages) >= max_tests:
            break
    return messages


def parse_pytest_warning_count(summary_line: str) -> int:
    """pytest 요약 줄에서 경고 수를 읽습니다. 0건이면 요약 줄에 warnings 문구가 없습니다."""
    clean = ANSI_ESCAPE_RE.sub("", summary_line)
    matches = re.findall(r"(?<![\w.])(\d+)\s+warnings?\b", clean)
    return int(matches[-1]) if matches else 0


def _record_exceeds_warning_budget(record: dict[str, Any]) -> bool:
    """실행 기록의 요약 줄에 예산을 넘는 경고가 있으면 재사용할 수 없습니다."""
    return parse_pytest_warning_count(str(record.get("summary") or "")) > PYTEST_WARNING_BUDGET


def extract_pytest_warnings(
    output: str,
    *,
    max_chars: int = MAX_WARNING_MESSAGE_CHARS,
) -> list[dict[str, str]]:
    """pytest warnings summary 에서 시험 이름과 경고 문구를 추출합니다.

    문구 형식을 알아보지 못한 묶음도 버리지 않고 시험 이름으로 남겨, 경고가 0건으로
    읽히지 않게 합니다.
    """
    lines = [ANSI_ESCAPE_RE.sub("", raw_line) for raw_line in output.splitlines()]
    header_indexes = [i for i, line in enumerate(lines) if WARNING_SUMMARY_MARKER in line]
    if not header_indexes:
        return []
    section = lines[header_indexes[-1] + 1 :]
    entries: list[dict[str, str]] = []
    active_tests: list[str] = []
    block_start = 0

    def close_block() -> None:
        if active_tests and len(entries) == block_start:
            entries.extend(
                {"test": test_name, "message": UNPARSED_WARNING_MESSAGE}
                for test_name in active_tests
            )

    for raw_line in section:
        stripped = raw_line.strip()
        if not stripped:
            close_block()
            active_tests = []
            block_start = len(entries)
            continue
        if stripped.startswith("-- Docs:") or stripped.startswith("="):
            break
        if re.match(
            r"^\d+\s+(?:passed|failed|error|errors|skipped|xfailed|xpassed|deselected)\b",
            stripped,
        ):
            break
        if not raw_line[:1].isspace():
            active_tests.append(stripped)
            continue
        if not active_tests:
            continue
        if re.search(r":\d+:\s+[\w.]*(?:Warning|Error):", stripped):
            for test_name in active_tests:
                entries.append({"test": test_name, "message": stripped[:max_chars]})
    close_block()
    return entries


def _is_e2e_warning(test_name: str) -> bool:
    normalized = test_name.strip().replace("\\", "/")
    return normalized == E2E_WARNING_PREFIX or normalized.startswith(f"{E2E_WARNING_PREFIX}/")


def analyze_pytest_warnings(output: str, summary_line: str) -> dict[str, Any]:
    """요약 줄과 warnings summary 를 합쳐 예산 판정에 쓸 경고 정보를 만듭니다.

    tests/e2e 경고는 CI 처럼 예산에서 제외합니다. xdist 는 같은 경고를 여러 번 셀 수
    있으므로 건수는 참고값이고 판정은 0건 여부로 합니다.
    """
    summary_count = parse_pytest_warning_count(summary_line)
    entries = extract_pytest_warnings(output)
    e2e_entries = [entry for entry in entries if _is_e2e_warning(entry["test"])]
    local_entries = [entry for entry in entries if not _is_e2e_warning(entry["test"])]
    warnings = len(local_entries) if entries else summary_count
    return {
        "warnings": warnings,
        "warning_details": local_entries[:MAX_WARNINGS_RECORDED],
        "e2e_warnings": len(e2e_entries),
        "summary_warnings": summary_count,
    }


def warning_evidence_fields(warning_info: dict[str, Any]) -> dict[str, Any]:
    """증거 JSON 에 추가할 경고 예산 필드를 만듭니다."""
    return {
        "warnings": int(warning_info.get("warnings", 0)),
        "warning_budget": PYTEST_WARNING_BUDGET,
        "warning_details": list(warning_info.get("warning_details", []))[:MAX_WARNINGS_RECORDED],
        "e2e_warnings": int(warning_info.get("e2e_warnings", 0)),
    }


def verify_warning_budget(evidence: dict[str, Any]) -> tuple[int, str] | None:
    """증거의 경고 수가 예산을 넘으면 실패로 판정합니다.

    기존 증거에는 warnings 필드가 없으므로 그 경우에는 기존처럼 통과시킵니다.
    """
    if "warnings" not in evidence or evidence.get("warnings") is None:
        return None
    raw_warnings = evidence.get("warnings")
    if isinstance(raw_warnings, bool):
        return (
            1,
            f"전량 테스트 증거의 warnings 값이 올바르지 않습니다 (warnings: {raw_warnings!r}).",
        )
    try:
        warnings = int(raw_warnings)
    except (TypeError, ValueError):
        return (
            1,
            f"전량 테스트 증거의 warnings 값이 올바르지 않습니다 (warnings: {raw_warnings!r}).",
        )
    if warnings < 0:
        return 1, f"전량 테스트 증거의 warnings 값이 음수입니다 (warnings: {warnings})."
    if warnings > PYTEST_WARNING_BUDGET:
        return 1, (
            "전량 테스트 증거의 경고 수가 예산을 초과했습니다 "
            f"(warnings: {warnings}, budget: {PYTEST_WARNING_BUDGET})."
        )
    return None


def format_warning_budget_failure(
    warning_info: dict[str, Any],
    summary_line: str,
    *,
    prefix: str,
    scope_detail: str = "",
) -> str:
    """경고 예산 초과 시 원인 시험과 문구를 최대 10건까지 담은 메시지를 만듭니다."""
    warnings = int(warning_info.get("warnings", 0))
    details = list(warning_info.get("warning_details", []))[:MAX_WARNINGS_IN_MESSAGE]
    lines = [
        f"[premerge-gate] {prefix}경고 예산 초과 (경고 {warnings}건, 예산 {PYTEST_WARNING_BUDGET}건).",
        f"증거가 기록되었으나 실패 상태입니다: {summary_line}{scope_detail}",
    ]
    if details:
        lines.append("경고 원인:")
        for detail in details:
            lines.append(f"  - {detail.get('test', '')}: {detail.get('message', '')}")
        remaining = warnings - len(details)
        if remaining > 0:
            lines.append(f"  ... 외 {remaining}건")
    return "\n".join(lines)


def resolve_evidence_path(
    evidence_path: Path | None = None,
    runner: Runner = run_process,
) -> Path:
    """전량 테스트 증거 파일 경로를 해소합니다.

    지정되지 않았거나 기본 경로인 경우, git rev-parse --git-common-dir 를 기준으로
    주 저장소(main repo)의 .cache/premerge_full_suite_evidence.json 공통 위치를 반환합니다.
    이를 통해 워크트리에서 --record 한 증거를 주 저장소의 병합 훅에서 즉시 공유할 수 있습니다.
    """
    if evidence_path is not None and evidence_path != DEFAULT_EVIDENCE_PATH:
        return evidence_path

    proc = runner(["git", "rev-parse", "--git-common-dir"])
    if proc.returncode == 0 and proc.stdout.strip():
        common_dir_str = proc.stdout.strip()
        common_dir = Path(common_dir_str)
        if not common_dir.is_absolute():
            common_dir = (Path.cwd() / common_dir).resolve()
        else:
            common_dir = common_dir.resolve()

        if common_dir.name == ".git":
            repo_root = common_dir.parent
            return repo_root / DEFAULT_EVIDENCE_PATH
        return common_dir / DEFAULT_EVIDENCE_PATH

    return (Path.cwd() / DEFAULT_EVIDENCE_PATH).resolve()


def resolve_batch_evidence_path(
    evidence_path: Path | None = None,
    runner: Runner = run_process,
) -> Path:
    """묶음 전량 테스트 증거 파일 경로를 해소합니다.

    단일 브랜치 증거(.cache/premerge_full_suite_evidence.json)와 분리된
    .cache/premerge_full_suite_evidence.batch.json 을 기본값으로 사용합니다.
    """
    if evidence_path is not None and evidence_path != BATCH_EVIDENCE_PATH:
        return evidence_path

    proc = runner(["git", "rev-parse", "--git-common-dir"])
    if proc.returncode == 0 and proc.stdout.strip():
        common_dir_str = proc.stdout.strip()
        common_dir = Path(common_dir_str)
        if not common_dir.is_absolute():
            common_dir = (Path.cwd() / common_dir).resolve()
        else:
            common_dir = common_dir.resolve()

        if common_dir.name == ".git":
            repo_root = common_dir.parent
            return repo_root / BATCH_EVIDENCE_PATH
        return common_dir / BATCH_EVIDENCE_PATH

    return (Path.cwd() / BATCH_EVIDENCE_PATH).resolve()


def write_batch_evidence_atomic(path: Path, data: dict[str, Any]) -> None:
    """묶음 증거 JSON 을 원자적으로 기록해 부분 재작성 상태를 남기지 않습니다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp")
    try:
        tmp_path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp_path, path)
    except OSError:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


def load_batch_evidence(evidence_path: Path) -> tuple[dict[str, Any] | None, list[str]]:
    """묶음 전량 테스트 증거 파일을 읽습니다."""
    if not evidence_path.exists():
        return None, ["묶음 전량 테스트 증거 파일이 존재하지 않습니다."]
    try:
        data = json.loads(evidence_path.read_text(encoding="utf-8"))
    except OSError as exc:
        return None, [f"묶음 전량 테스트 증거 파일을 읽을 수 없습니다 ({evidence_path}): {exc}"]
    except json.JSONDecodeError as exc:
        return None, [
            f"묶음 전량 테스트 증거 JSON 형식이 올바르지 않습니다 ({evidence_path}): {exc.msg}"
        ]
    if not isinstance(data, dict):
        return None, ["묶음 전량 테스트 증거 데이터가 JSON 객체(dict) 형식이 아닙니다."]
    return data, []


def _records_helpers():
    """공용 실행 기록 모듈을 지연 import 합니다."""
    try:
        from scripts import orca_run_verification as verification_records
    except ImportError:
        root = Path(__file__).resolve().parent.parent
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from scripts import orca_run_verification as verification_records
    return verification_records


def _get_tree_sha_runner(runner: Runner, ref: str) -> str:
    """runner 로 ref 의 tree 해시를 조회하고 40~64자 hex 일 때만 돌려줍니다."""
    proc = runner(["git", "rev-parse", ref])
    tree = (proc.stdout or "").strip()
    if proc.returncode == 0 and re.fullmatch(r"[0-9a-fA-F]{40,64}", tree):
        return tree
    return ""


def _get_merge_result_tree(runner: Runner) -> str:
    """병합 중 인덱스가 나타내는 병합 결과 트리(git write-tree)를 조회합니다."""
    proc = runner(["git", "write-tree"])
    tree = (proc.stdout or "").strip()
    if proc.returncode == 0 and re.fullmatch(r"[0-9a-fA-F]{40,64}", tree):
        return tree
    return ""


def _worktree_clean_runner(runner: Runner) -> bool:
    """runner 로 작업 트리가 깨끗한지 확인합니다."""
    proc = runner(["git", "status", "--porcelain"])
    return proc.returncode == 0 and not (proc.stdout or "").strip()


def _merge_result_worktree_clean_runner(runner: Runner) -> bool:
    """--no-commit 병합 트리에서 결과 밖 변경이나 미추적 파일이 없는지 확인합니다."""
    diff = runner(["git", "diff", "--quiet"])
    if diff.returncode != 0:
        return False
    untracked = runner(["git", "ls-files", "--others", "--exclude-standard"])
    return untracked.returncode == 0 and not (untracked.stdout or "").strip()


def _resolve_records_dir_runner(runner: Runner) -> Path:
    """runner 의 git-common-dir 기준으로 공용 실행 기록 디렉터리를 해소합니다."""
    proc = runner(["git", "rev-parse", "--git-common-dir"])
    common = (proc.stdout or "").strip() if proc.returncode == 0 else ""
    helper = _records_helpers()
    return helper.verification_records_dir(Path.cwd(), git_common_dir=common)


def get_merge_head_sha(runner: Runner = run_process) -> tuple[str | None, str]:
    """prepare-commit-msg 훅 문맥에서 병합 대상 커밋(MERGE_HEAD) SHA를 조회합니다.

    1) `git rev-parse --verify MERGE_HEAD`로 조회하고,
    2) `git rev-parse --git-path MERGE_HEAD`로 파일 경로를 획득하여 직접 읽습니다.
    """
    # 1. git rev-parse --verify MERGE_HEAD
    verify_proc = runner(["git", "rev-parse", "--verify", "MERGE_HEAD"])
    if verify_proc.returncode == 0 and verify_proc.stdout.strip():
        return verify_proc.stdout.strip(), ""

    # 2. git rev-parse --git-path MERGE_HEAD 파일 직접 읽기
    path_proc = runner(["git", "rev-parse", "--git-path", "MERGE_HEAD"])
    if path_proc.returncode == 0 and path_proc.stdout.strip():
        merge_head_file_str = path_proc.stdout.strip()
        merge_head_path = Path(merge_head_file_str)
        if not merge_head_path.is_absolute():
            merge_head_path = (Path.cwd() / merge_head_path).resolve()

        if merge_head_path.exists():
            try:
                content = merge_head_path.read_text(encoding="utf-8").strip()
                lines = [line.strip() for line in content.splitlines() if line.strip()]
                if lines:
                    sha = lines[0]
                    sha_proc = runner(["git", "rev-parse", "--verify", f"{sha}^{{commit}}"])
                    if sha_proc.returncode == 0 and sha_proc.stdout.strip():
                        return sha_proc.stdout.strip(), ""
                    if re.fullmatch(r"[0-9a-fA-F]{7,64}", sha):
                        return sha, ""
            except OSError as exc:
                return None, f"MERGE_HEAD 파일({merge_head_path})을 읽을 수 없습니다: {exc}"

    return None, (
        "병합 대상 커밋(MERGE_HEAD)을 확인할 수 없습니다.\n"
        "prepare-commit-msg 단계가 아니거나 병합 커밋 생성이 진행 중이 아닙니다."
    )


def load_evidence(evidence_path: Path) -> tuple[dict[str, Any] | None, list[str]]:
    """전량 테스트 증거 파일을 읽고 fail-closed 방식으로 구조를 검증합니다."""
    if not evidence_path.exists():
        return None, [
            f"전량 테스트 증거 파일이 존재하지 않습니다 ({evidence_path}).\n"
            f"병합 전에 작업 브랜치에서 전량 테스트를 실행하고 증거를 기록하십시오:\n"
            f"  python3 scripts/premerge_full_suite_gate.py --record"
        ]

    try:
        data = json.loads(evidence_path.read_text(encoding="utf-8"))
    except OSError as exc:
        return None, [f"전량 테스트 증거 파일을 읽을 수 없습니다 ({evidence_path}): {exc}"]
    except json.JSONDecodeError as exc:
        return None, [
            f"전량 테스트 증거 JSON 형식이 올바르지 않습니다 ({evidence_path}): {exc.msg}"
        ]

    if not isinstance(data, dict):
        return None, ["전량 테스트 증거 데이터가 JSON 객체(dict) 형식이 아닙니다."]

    return data, []


def mask_failure_record_secrets(text: str) -> str:
    """실패 기록에 남기기 전에 URL 자격증명과 비밀 이름의 대입 값을 가립니다."""
    masked = _URL_CREDENTIAL_RE.sub(r"\1***@", text)
    return _SECRET_ASSIGNMENT_RE.sub(r"\1\2\3***\3", masked)


def resolve_failure_records_dir(runner: Runner = run_process) -> Path:
    """git 공통 디렉터리 기준 주 저장소의 실패 기록 디렉터리를 구합니다."""
    try:
        proc = runner(["git", "rev-parse", "--git-common-dir"])
    except (OSError, subprocess.SubprocessError):
        proc = None
    if proc is not None and proc.returncode == 0 and proc.stdout.strip():
        common = Path(proc.stdout.strip())
        if not common.is_absolute():
            common = Path.cwd() / common
        common = common.resolve()
        repo_root = common.parent if common.name == ".git" else common
        return repo_root / FAILURE_RECORD_DIR
    return (Path.cwd() / FAILURE_RECORD_DIR).resolve()


def _prune_failure_records(records_dir: Path, keep: int = FAILURE_RECORD_MAX_FILES) -> None:
    try:
        candidates = [
            item
            for item in records_dir.iterdir()
            if item.is_file() and FAILURE_RECORD_NAME_RE.fullmatch(item.name)
        ]
    except OSError:
        return
    candidates.sort(key=lambda item: item.name, reverse=True)
    for old in candidates[keep:]:
        with contextlib.suppress(OSError):
            old.unlink()


def save_failure_record(
    *,
    command: str,
    branches: Sequence[str],
    merge_heads: Sequence[str],
    final_tree: str,
    counts: dict[str, int],
    failed_nodeids: Sequence[str],
    failed_test_messages: dict[str, str],
    output: str,
    exit_code: int,
    executed_at: str,
    runner: Runner = run_process,
) -> Path | None:
    """실패한 전량 시험의 이름과 오류를 원인 조사용으로 남깁니다.

    저장에 실패해도 게이트 판정과 종료 코드를 바꾸지 않도록 예외를 올리지 않습니다.
    """
    try:
        records_dir = resolve_failure_records_dir(runner=runner)
        records_dir.mkdir(parents=True, exist_ok=True)
        now = datetime.datetime.now(UTC_TZ)
        stamp = now.strftime("%Y%m%dT%H%M%S%fZ")
        tree_key = str(final_tree or "").strip().lower()[:8]
        if not re.fullmatch(r"[0-9a-f]{8}", tree_key):
            tree_key = "00000000"
        record_path = records_dir / f"{stamp}_{tree_key}.json"
        tail_lines = output.splitlines()[-FAILURE_RECORD_OUTPUT_TAIL_LINES:]
        record_data = {
            "command": mask_failure_record_secrets(command),
            "branches": [mask_failure_record_secrets(str(branch)) for branch in branches],
            "merge_heads": [str(head) for head in merge_heads],
            "final_tree": final_tree,
            "exit_code": exit_code,
            "passed": int(counts.get("passed", 0) or 0),
            "failed": int(counts.get("failed", 0) or 0),
            "skipped": int(counts.get("skipped", 0) or 0),
            "failed_tests": list(failed_nodeids),
            "failed_test_messages": {
                str(nodeid): mask_failure_record_secrets(str(message))
                for nodeid, message in failed_test_messages.items()
            },
            "output_tail": [mask_failure_record_secrets(line) for line in tail_lines],
            "output_tail_text": mask_failure_record_secrets("\n".join(tail_lines)),
            "executed_at": executed_at,
            "recorded_at": executed_at,
            "purpose": "원인 조사용 실패 기록이며 병합 증거로 사용하지 않습니다.",
        }
        tmp_path = record_path.with_name(f".{record_path.name}.tmp")
        try:
            tmp_path.write_text(
                json.dumps(record_data, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            os.replace(tmp_path, record_path)
        except OSError:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
            raise
        _prune_failure_records(records_dir)
        return record_path
    except Exception as exc:  # 저장 실패가 게이트 판정을 바꾸지 않습니다
        reason = " ".join(str(exc).split()) or exc.__class__.__name__
        print(f"[premerge-gate] 실패 기록 저장 실패: {reason}", file=sys.stderr)
        return None


def verify_premerge_gate(
    *,
    target_branch: str = "main",
    evidence_path: Path | None = None,
    source_commit: str | None = None,
    commit_source: str | None = "merge",
    runner: Runner = run_process,
    no_reuse: bool = False,
) -> tuple[int, str]:
    """main 브랜치 병합 시점에 전량 테스트 통과 증거를 검증합니다."""
    # 1. 단일 우회 수단 검사
    if is_bypass_active():
        warning_msg = (
            f"[경고] {BYPASS_ENV_VAR} 환경변수가 설정되어 전량 테스트 게이트를 우회합니다."
        )
        print(warning_msg, file=sys.stderr)
        return 0, warning_msg

    # 2. 커밋 소스(commit_source) 검사: prepare-commit-msg 단계에서 commit_source가 "merge"가 아니면
    # (예: 일반 커밋인 "message", "template", "commit", "squash", "none" 등) 즉시 통과
    if commit_source is not None and commit_source != "merge" and not source_commit:
        return 0, (
            f"[premerge-gate] 커밋 소스('{commit_source}')가 병합('merge')이 아니므로 검사를 건너뜁니다."
        )

    # 3. 현재 브랜치 확인 (main 브랜치 병합 커밋만 게이트 대상)
    current_branch_proc = runner(["git", "branch", "--show-current"])
    if current_branch_proc.returncode != 0:
        return 1, f"현재 브랜치를 확인할 수 없습니다: {current_branch_proc.stderr.strip()}"

    current_branch = current_branch_proc.stdout.strip()
    if current_branch != target_branch:
        return 0, (
            f"[premerge-gate] 현재 브랜치('{current_branch}')가 "
            f"게이트 대상 브랜치('{target_branch}')가 아니므로 검사를 건너뜁니다."
        )

    # 4. 병합 대상 커밋(source_commit / MERGE_HEAD) 확인
    merge_sha = source_commit
    if not merge_sha:
        head_sha, err_msg = get_merge_head_sha(runner=runner)
        if head_sha is None:
            return 1, err_msg
        merge_sha = head_sha
    else:
        sha_proc = runner(["git", "rev-parse", "--verify", f"{merge_sha}^{{commit}}"])
        if sha_proc.returncode != 0 or not sha_proc.stdout.strip():
            return (
                1,
                f"지정된 소스 커밋({merge_sha})을 확인할 수 없습니다: {sha_proc.stderr.strip()}",
            )
        merge_sha = sha_proc.stdout.strip()

    if runner is run_process:
        from scripts.ci_main_status_gate import check_main_ci_status

        ci_repair_reason = os.environ.get("CI_REPAIR_REASON", "").strip() or None
        status_code, status_message = check_main_ci_status(
            base=target_branch,
            head=merge_sha,
            runner=runner,
            ci_repair_reason=ci_repair_reason,
        )
        if status_code != 0:
            return status_code, status_message
        if ci_repair_reason:
            print(status_message, file=sys.stdout)

    # 4b. 병합 결과 트리 기준 실행 기록 재사용 검사
    merge_tree = _get_merge_result_tree(runner)
    if is_github_full_suite_evidence_enabled():
        return verify_github_full_suite_evidence(
            commit_sha=merge_sha,
            merge_tree=merge_tree,
            runner=runner,
        )
    if not no_reuse and merge_tree:
        helper = _records_helpers()
        records_dir = _resolve_records_dir_runner(runner)
        reused_record = helper.find_reusable_record(
            Path.cwd(),
            tree=merge_tree,
            command=" ".join(CANONICAL_FULL_SUITE_CMD),
            records_dir=records_dir,
        )
        if reused_record is not None and not _record_exceeds_warning_budget(reused_record):
            reused_at = str(reused_record.get("executed_at") or "")
            return (
                0,
                "[premerge-gate] 전량 테스트 기록 재사용 ("
                f"reused {reused_at}, tree: {merge_tree[:8]}, exit_code: 0)",
            )

    # 5. 증거 경로 해소 및 로드
    resolved_path = resolve_evidence_path(evidence_path, runner=runner)
    evidence, errors = load_evidence(resolved_path)
    if errors:
        single_message = "전량 테스트 게이트 검증 실패:\n" + "\n".join(errors)
    elif evidence is None:
        single_message = "전량 테스트 증거가 없습니다."
    else:
        single_code, single_message = _verify_single_evidence(
            evidence, merge_sha, merge_tree, runner, target_branch=target_branch
        )
        if single_code == 0:
            return single_code, single_message

    batch_path = resolve_batch_evidence_path(None, runner=runner)
    batch_evidence, batch_errors = load_batch_evidence(batch_path)
    if not batch_errors and batch_evidence is not None:
        batch_code, batch_message = _verify_batch_evidence(
            batch_evidence, merge_sha, merge_tree, runner, target_branch=target_branch
        )
        if batch_code == 0:
            return batch_code, batch_message

    return 1, single_message


def _verify_single_evidence(
    evidence: dict[str, Any],
    merge_sha: str,
    merge_tree: str,
    runner: Runner,
    *,
    target_branch: str = "main",
) -> tuple[int, str]:
    """단일 브랜치 증거의 기존 검증 규칙을 적용합니다."""
    # 6. 전량 테스트 대상 검증 (개별 파일/부분 테스트 증거 기각)
    command_str = str(evidence.get("command", "")).strip()
    scope_name = str(evidence.get("scope", "full") or "full").strip()
    if scope_name not in {"full", "reduced"}:
        return 1, f"증거의 scope 속성이 올바르지 않습니다: {scope_name}"
    if scope_name == "reduced":
        records_dir = _resolve_records_dir_runner(runner)
        base_tree = _get_tree_sha_runner(runner, "HEAD^{tree}")
        changed_files = _scope_helpers().changed_files_between_trees(runner, base_tree, merge_tree)
        reduced_ok, reduced_reason = _validate_reduced_evidence(
            command_str,
            changed_files,
            runner=runner,
            records_dir=records_dir,
            base_ref=target_branch,
        )
        if not reduced_ok:
            return 1, (
                "축소 전량 테스트 증거가 아닙니다. "
                f"{reduced_reason}\n"
                f"  실행 명령: {command_str or '(없음)'}"
            )
    else:
        is_full_suite, cmd_err = is_full_suite_command(command_str)
        if not is_full_suite:
            return 1, (
                f"전량 테스트 증거가 아닙니다. 개별 파일이나 하위 집합만 실행된 증거는 병합 게이트를 통과할 수 없습니다.\n"
                f"  사유: {cmd_err}\n"
                f"  실행 명령: {command_str or '(없음)'}\n"
                f"전량 테스트 증거를 다시 생성하십시오:\n"
                f"  python3 scripts/premerge_full_suite_gate.py --record"
            )

    if evidence.get("suite") != "full" or evidence.get("target") != "tests/":
        return 1, (
            "증거의 suite 속성이 'full' 또는 target 속성이 'tests/'가 아닙니다. "
            "전량 테스트 증거가 필요합니다."
        )

    # 7. 증거 필드 검증: exit_code == 0 및 경고 예산
    ev_exit_code = evidence.get("exit_code")
    if ev_exit_code != 0:
        return 1, f"전량 테스트 증거의 종료 코드가 0이 아닙니다 (exit_code: {ev_exit_code})."
    warning_failure = verify_warning_budget(evidence)
    if warning_failure is not None:
        return warning_failure

    # 8. 증거 필드 검증: 병합 결과 트리 또는 커밋 일치 여부
    ev_commit = str(evidence.get("commit", "")).strip()
    if not ev_commit:
        return 1, "전량 테스트 증거에 커밋 해시(commit)가 누락되었거나 비어 있습니다."

    ev_commit_proc = runner(["git", "rev-parse", "--verify", f"{ev_commit}^{{commit}}"])
    if ev_commit_proc.returncode != 0 or not ev_commit_proc.stdout.strip():
        resolved_ev_commit = ev_commit
    else:
        resolved_ev_commit = ev_commit_proc.stdout.strip()

    # 증거 커밋이 병합 대상(MERGE_HEAD)과 같으면 기존 동작대로 통과합니다.
    # main 이 브랜치 분기 뒤 앞서 나가 병합 결과 트리가 달라도 작업 브랜치 HEAD 로
    # 기록한 증거는 유효합니다. 병합 결과 트리 일치는 아래 재사용 판정에서만 요구합니다.
    commit_verified = resolved_ev_commit == merge_sha
    tree_verified = False
    # 병합 결과 트리(--merge-result-tree)로 기록한 증거는 commit 이 base HEAD 이고
    # 실제 시험한 트리는 tree 필드에 있습니다. commit 의 트리를 다시 계산하면 base
    # 트리가 나와 정상 증거를 거부합니다(2026-12-21). 기록된 tree 를 먼저 대조합니다.
    recorded_tree = str(evidence.get("tree", "")).strip()
    if not commit_verified and merge_tree and recorded_tree == merge_tree:
        tree_verified = True
    elif not commit_verified and merge_tree:
        ev_tree = _get_tree_sha_runner(runner, f"{ev_commit}^{{tree}}")
        if ev_tree:
            if ev_tree != merge_tree:
                return 1, (
                    f"전량 테스트 증거의 트리({ev_tree[:8]})가 "
                    f"병합 결과 트리({merge_tree[:8]})와 일치하지 않습니다."
                )
            tree_verified = True

    if not commit_verified and not tree_verified:
        return 1, (
            f"전량 테스트 증거의 커밋({resolved_ev_commit})이 "
            f"병합 대상 커밋({merge_sha})과 일치하지 않습니다."
        )

    return 0, f"[premerge-gate] 전량 테스트 증거 검증 통과 (commit: {merge_sha[:8]}, exit_code: 0)"


def _is_hex_sha(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-fA-F]{40,64}", value.strip()))


def _verify_batch_evidence(
    evidence: dict[str, Any],
    merge_sha: str,
    merge_tree: str,
    runner: Runner,
    *,
    target_branch: str = "main",
) -> tuple[int, str]:
    """묶음 병합 기록의 정확한 한 단계만 통과시킵니다."""
    if evidence.get("kind") != "batch":
        return 1, "묶음 전량 테스트 증거의 kind 가 batch 가 아닙니다."

    command_str = str(evidence.get("command", "")).strip()
    scope_name = str(evidence.get("scope", "full") or "full").strip()
    if scope_name not in {"full", "reduced"}:
        return 1, f"묶음 증거의 scope 속성이 올바르지 않습니다: {scope_name}"
    if scope_name != "reduced":
        is_full_suite, cmd_err = is_full_suite_command(command_str)
        if not is_full_suite:
            return 1, f"묶음 증거가 전량 테스트 증거가 아닙니다: {cmd_err}"

    if evidence.get("suite") != "full" or evidence.get("target") != "tests/":
        return 1, "묶음 증거의 suite/target 이 전량 테스트가 아닙니다."

    if evidence.get("exit_code") != 0:
        return (
            1,
            f"묶음 최종 전량 테스트의 종료 코드가 0이 아닙니다 (exit_code: {evidence.get('exit_code')}).",
        )
    warning_failure = verify_warning_budget(evidence)
    if warning_failure is not None:
        return warning_failure

    if evidence.get("worktree_clean") is not True:
        return 1, "묶음 증거의 worktree_clean 이 참이 아닙니다."

    base_tree = str(evidence.get("base_tree", "")).strip()
    if not _is_hex_sha(base_tree):
        return 1, "묶음 증거에 base_tree 가 없습니다."

    final_tree = str(evidence.get("final_tree", "")).strip()
    if not _is_hex_sha(final_tree):
        return 1, "묶음 증거에 final_tree 가 없습니다."

    raw_steps = evidence.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        return 1, "묶음 증거에 단계 기록(steps)이 없습니다."

    steps: list[dict[str, str]] = []
    seen_branches: set[str] = set()
    for raw_step in raw_steps:
        if not isinstance(raw_step, dict):
            return 1, "묶음 증거의 단계 기록 형식이 올바르지 않습니다."
        branch = str(raw_step.get("branch", "")).strip()
        merge_head = str(raw_step.get("merge_head", "")).strip()
        tree = str(raw_step.get("tree", "")).strip()
        if not branch or not _is_hex_sha(merge_head) or not _is_hex_sha(tree):
            return 1, "묶음 증거의 단계 기록에 branch/merge_head/tree 가 올바르지 않습니다."
        if branch in seen_branches:
            return 1, f"묶음 증거에 중복 브랜치 단계가 있습니다: {branch}"
        seen_branches.add(branch)
        steps.append({"branch": branch, "merge_head": merge_head, "tree": tree})

    branches = evidence.get("branches")
    if not isinstance(branches, list) or [str(item).strip() for item in branches] != [
        step["branch"] for step in steps
    ]:
        return 1, "묶음 증거의 branches 와 단계 순서가 일치하지 않습니다."

    if final_tree != steps[-1]["tree"]:
        return 1, "묶음 증거의 final_tree 가 마지막 단계 트리와 일치하지 않습니다."

    if scope_name == "reduced":
        records_dir = _resolve_records_dir_runner(runner)
        changed_files = _scope_helpers().changed_files_across_steps(runner, base_tree, steps)
        reduced_ok, reduced_reason = _validate_reduced_evidence(
            command_str,
            changed_files,
            runner=runner,
            records_dir=records_dir,
            base_ref=target_branch,
        )
        if not reduced_ok:
            return 1, (
                "묶음 축소 전량 테스트 증거가 아닙니다. "
                f"{reduced_reason}\n"
                f"  실행 명령: {command_str or '(없음)'}"
            )

    matches = [
        index for index, step in enumerate(steps) if step["merge_head"].lower() == merge_sha.lower()
    ]
    if len(matches) != 1:
        return 1, f"묶음 기록에 병합 대상 커밋({merge_sha[:8]})의 단계가 정확히 하나가 아닙니다."
    index = matches[0]
    step = steps[index]
    if not merge_tree or step["tree"].lower() != merge_tree.lower():
        return 1, (
            f"병합 결과 트리({(merge_tree or '(없음)')[:8]})가 "
            f"묶음 기록의 단계 트리({step['tree'][:8]})와 일치하지 않습니다."
        )

    head_tree = _get_tree_sha_runner(runner, "HEAD^{tree}")
    expected_parent_tree = base_tree if index == 0 else steps[index - 1]["tree"]
    if head_tree and head_tree.lower() != expected_parent_tree.lower():
        return 1, (
            "현재 HEAD 트리가 묶음 기록의 병합 순서와 일치하지 않습니다 "
            f"(HEAD tree {head_tree[:8]}, 기대 {expected_parent_tree[:8]})."
        )

    return 0, (
        f"[premerge-gate] 묶음 전량 테스트 증거 검증 통과 "
        f"(step {index + 1}/{len(steps)}, branch: {step['branch']}, exit_code: 0)"
    )


UTC_TZ = getattr(datetime, "UTC", datetime.timezone.utc)  # noqa: UP017


def record_evidence(
    *,
    evidence_path: Path | None = None,
    runner: Runner = run_process,
    no_reuse: bool = False,
    merge_result_tree: bool = False,
) -> tuple[int, str]:
    """현재 HEAD 커밋에 대해 전량 테스트를 실행하고 공통 증거 파일에 기록합니다.

    merge_result_tree 가 참이면 --no-commit 병합 인덱스가 나타내는 병합 결과 트리를
    기준으로 기록합니다. 이때 HEAD 커밋은 병합 대상 브랜치 커밋을 가리킵니다.
    """
    head_proc = runner(["git", "rev-parse", "--verify", "HEAD"])
    if head_proc.returncode != 0 or not head_proc.stdout.strip():
        return 1, f"현재 HEAD 커밋을 확인할 수 없습니다: {head_proc.stderr.strip()}"
    head_sha = head_proc.stdout.strip()

    branch_proc = runner(["git", "branch", "--show-current"])
    branch_name = branch_proc.stdout.strip() if branch_proc.returncode == 0 else ""

    target_path = resolve_evidence_path(evidence_path, runner=runner)

    cmd = list(CANONICAL_FULL_SUITE_CMD)
    canonical_cmd = " ".join(cmd)
    helper = _records_helpers()
    if merge_result_tree:
        head_tree = _get_merge_result_tree(runner)
        if not head_tree:
            return 1, "병합 결과 트리(git write-tree)를 확인할 수 없습니다."
        clean_before = _merge_result_worktree_clean_runner(runner)
    else:
        head_tree = _get_tree_sha_runner(runner, "HEAD^{tree}")
        clean_before = _worktree_clean_runner(runner)
    records_dir = _resolve_records_dir_runner(runner)
    reused_record = None
    if not no_reuse and head_tree and clean_before:
        reused_record = helper.find_reusable_record(
            Path.cwd(),
            tree=head_tree,
            command=canonical_cmd,
            records_dir=records_dir,
        )
        if reused_record is not None and _record_exceeds_warning_budget(reused_record):
            reused_record = None

    if reused_record is not None:
        reused_at = str(reused_record.get("executed_at") or "")
        summary_line = str(reused_record.get("summary") or "")
        evidence_data = {
            "suite": "full",
            "target": "tests/",
            "commit": head_sha,
            "branch": branch_name,
            "tree": head_tree,
            "worktree_clean": True,
            "exit_code": 0,
            "passed": int(reused_record.get("passed", 0) or 0),
            "failed": int(reused_record.get("failed", 0) or 0),
            "skipped": int(reused_record.get("skipped", 0) or 0),
            "summary": summary_line,
            "command": canonical_cmd,
            "failed_tests": [],
            "failed_tests_truncated": False,
            "failed_test_messages": {},
            **warning_evidence_fields(
                {
                    "warnings": 0,
                    "warning_details": [],
                    "e2e_warnings": 0,
                }
            ),
            "recorded_at": reused_at,
            "executed_at": reused_at,
            "reused": True,
            "reused_at": reused_at,
        }
        try:
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_text(
                json.dumps(evidence_data, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        except OSError as exc:
            return 1, f"증거 파일 작성 실패 ({target_path}): {exc}"
        return 0, (
            f"[premerge-gate] 전량 테스트 통과 및 증거 기록 완료 "
            f"(reused {reused_at})\n"
            f"  commit: {head_sha[:8]}\n"
            f"  summary: {summary_line}\n"
            f"  file: {target_path}"
        )

    if merge_result_tree:
        base_tree = _get_tree_sha_runner(runner, "HEAD^{tree}")
        changed_files = _scope_helpers().changed_files_between_trees(runner, base_tree, head_tree)
    else:
        changed_files = _scope_helpers().changed_files_from_base(runner, "main")
    decision = _decide_test_scope(
        changed_files, runner=runner, records_dir=records_dir, base_ref="main"
    )
    if decision.reduced:
        cmd = _scope_helpers().build_reduced_command(
            CANONICAL_FULL_SUITE_CMD, decision.excluded_tests
        )
    else:
        cmd = list(CANONICAL_FULL_SUITE_CMD)
    command_str = " ".join(cmd)
    print(_scope_helpers().format_scope_message(decision))

    print(
        f"[premerge-gate] 전량 테스트 실행 중: {command_str}"
        if not decision.reduced
        else f"[premerge-gate] 축소 전량 테스트 실행 중: {command_str}"
    )
    executed_at = datetime.datetime.now(UTC_TZ).isoformat()

    test_proc = runner(cmd)
    clean_after = (
        _merge_result_worktree_clean_runner(runner)
        if merge_result_tree
        else _worktree_clean_runner(runner)
    )
    combined_output = test_proc.stdout + "\n" + test_proc.stderr
    summary_line = ""
    for line in reversed(combined_output.splitlines()):
        line_clean = line.strip()
        if line_clean and (
            "passed" in line_clean or "failed" in line_clean or "error" in line_clean
        ):
            summary_line = line_clean
            break

    counts = parse_pytest_counts(summary_line)
    warning_info = analyze_pytest_warnings(combined_output, summary_line)
    warning_budget_exceeded = (
        test_proc.returncode == 0 and int(warning_info["warnings"]) > PYTEST_WARNING_BUDGET
    )
    gate_exit_code = (
        test_proc.returncode if test_proc.returncode != 0 else (1 if warning_budget_exceeded else 0)
    )

    failed_nodeids = extract_failed_nodeids(combined_output)
    failed_tests_truncated = len(failed_nodeids) > MAX_FAILED_TESTS_RECORDED
    recorded_failed_tests = failed_nodeids[:MAX_FAILED_TESTS_RECORDED]
    failed_test_messages = extract_failed_test_messages(combined_output)

    if test_proc.returncode != 0:
        save_failure_record(
            command=command_str,
            branches=[branch_name],
            merge_heads=[head_sha],
            final_tree=head_tree,
            counts=counts,
            failed_nodeids=failed_nodeids,
            failed_test_messages=failed_test_messages,
            output=combined_output,
            exit_code=test_proc.returncode,
            executed_at=executed_at,
            runner=runner,
        )

    target_path.parent.mkdir(parents=True, exist_ok=True)
    evidence_data = {
        "suite": "full",
        "target": "tests/",
        "scope": "reduced" if decision.reduced else "full",
        "commit": head_sha,
        "branch": branch_name,
        "tree": head_tree,
        "worktree_clean": bool(clean_before and clean_after),
        "exit_code": gate_exit_code,
        "passed": counts["passed"],
        "failed": counts["failed"],
        "skipped": counts["skipped"],
        "summary": summary_line,
        "command": command_str,
        "failed_tests": recorded_failed_tests,
        "failed_tests_truncated": failed_tests_truncated,
        "failed_test_messages": failed_test_messages,
        **warning_evidence_fields(warning_info),
        "recorded_at": executed_at,
        "executed_at": executed_at,
    }
    if decision.reduced:
        evidence_data["excluded_tests"] = list(decision.excluded_tests)
        evidence_data["excluded_test_count"] = len(decision.excluded_tests)
        evidence_data["scope_reason"] = decision.reason

    try:
        target_path.write_text(
            json.dumps(evidence_data, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        return 1, f"증거 파일 작성 실패 ({target_path}): {exc}"

    if head_tree:
        helper.record_command_result(
            Path.cwd(),
            tree=head_tree,
            command=command_str,
            exit_code=gate_exit_code,
            worktree_clean=bool(clean_before and clean_after),
            executed_at=executed_at,
            summary=summary_line,
            passed=counts["passed"],
            failed=counts["failed"],
            skipped=counts["skipped"],
            records_dir=records_dir,
        )

    scope_detail = (
        f"\n  scope: reduced (제외 {len(decision.excluded_tests)}개, 사유: {decision.reason})"
        if decision.reduced
        else ""
    )
    if test_proc.returncode != 0:
        lines = [
            f"[premerge-gate] 전량 테스트 실패 (종료 코드: {test_proc.returncode}).",
            f"증거가 기록되었으나 실패 상태입니다: {summary_line}{scope_detail}",
        ]
        if failed_nodeids:
            lines.append("실패한 테스트:")
            lines.extend(f"  - {nodeid}" for nodeid in failed_nodeids[:MAX_FAILED_TESTS_IN_MESSAGE])
            remaining = len(failed_nodeids) - MAX_FAILED_TESTS_IN_MESSAGE
            if remaining > 0:
                lines.append(f"  ... 외 {remaining}건")
        return test_proc.returncode, "\n".join(lines)
    if warning_budget_exceeded:
        return 1, format_warning_budget_failure(
            warning_info,
            summary_line,
            prefix="전량 테스트는 통과했으나 ",
            scope_detail=scope_detail,
        )

    return 0, (
        f"[premerge-gate] 전량 테스트 통과 및 증거 기록 완료{scope_detail}\n"
        f"  commit: {head_sha[:8]}\n"
        f"  summary: {summary_line}\n"
        f"  file: {target_path}"
    )


def record_batch_evidence(
    *,
    plan_path: Path,
    evidence_path: Path | None = None,
    runner: Runner = run_process,
    no_reuse: bool = False,
) -> tuple[int, str]:
    """현재 트리에서 전량 테스트를 한 번 실행하고 묶음 증거를 기록합니다."""
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except OSError as exc:
        return 1, f"묶음 계획 파일을 읽을 수 없습니다 ({plan_path}): {exc}"
    except json.JSONDecodeError as exc:
        return 1, f"묶음 계획 JSON 형식이 올바르지 않습니다 ({plan_path}): {exc.msg}"
    if not isinstance(plan, dict):
        return 1, "묶음 계획 데이터가 JSON 객체(dict) 형식이 아닙니다."

    raw_steps = plan.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        return 1, "묶음 계획에 단계 기록(steps)이 없습니다."
    steps: list[dict[str, str]] = []
    for raw_step in raw_steps:
        if not isinstance(raw_step, dict):
            return 1, "묶음 계획 단계 기록 형식이 올바르지 않습니다."
        step = {
            "branch": str(raw_step.get("branch", "")).strip(),
            "merge_head": str(raw_step.get("merge_head", "")).strip(),
            "tree": str(raw_step.get("tree", "")).strip(),
        }
        if (
            not step["branch"]
            or not _is_hex_sha(step["merge_head"])
            or not _is_hex_sha(step["tree"])
        ):
            return 1, "묶음 계획 단계에 branch/merge_head/tree 가 올바르지 않습니다."
        steps.append(step)

    base_tree = str(plan.get("base_tree", "")).strip()
    if not _is_hex_sha(base_tree):
        return 1, "묶음 계획에 base_tree 가 없습니다."

    head_proc = runner(["git", "rev-parse", "--verify", "HEAD"])
    if head_proc.returncode != 0 or not head_proc.stdout.strip():
        return 1, f"현재 HEAD 커밋을 확인할 수 없습니다: {head_proc.stderr.strip()}"
    head_sha = head_proc.stdout.strip()

    head_tree = _get_tree_sha_runner(runner, "HEAD^{tree}")
    if not head_tree:
        return 1, "현재 HEAD 트리를 확인할 수 없습니다."
    planned_final_tree = str(plan.get("final_tree") or steps[-1]["tree"]).strip()
    if planned_final_tree.lower() != head_tree.lower():
        return 1, (
            "현재 HEAD 트리가 묶음 계획의 최종 트리와 일치하지 않습니다 "
            f"(HEAD {head_tree[:8]}, 계획 {planned_final_tree[:8]})."
        )

    branch_proc = runner(["git", "branch", "--show-current"])
    branch_name = branch_proc.stdout.strip() if branch_proc.returncode == 0 else ""
    target_path = resolve_batch_evidence_path(evidence_path, runner=runner)

    base_ref = str(plan.get("base") or "main")
    records_dir = _resolve_records_dir_runner(runner)
    changed_files = _scope_helpers().changed_files_across_steps(runner, base_tree, steps)
    decision = _decide_test_scope(
        changed_files, runner=runner, records_dir=records_dir, base_ref=base_ref
    )
    if decision.reduced:
        cmd = _scope_helpers().build_reduced_command(
            CANONICAL_FULL_SUITE_CMD, decision.excluded_tests
        )
    else:
        cmd = list(CANONICAL_FULL_SUITE_CMD)
    command_str = " ".join(cmd)
    print(_scope_helpers().format_scope_message(decision))
    print(
        f"[premerge-gate] 묶음 전량 테스트 실행 중: {command_str}"
        if not decision.reduced
        else f"[premerge-gate] 묶음 축소 전량 테스트 실행 중: {command_str}"
    )
    executed_at = datetime.datetime.now(UTC_TZ).isoformat()
    clean_before = _worktree_clean_runner(runner)
    test_proc = runner(cmd)
    clean_after = _worktree_clean_runner(runner)
    combined_output = test_proc.stdout + "\n" + test_proc.stderr
    summary_line = ""
    for line in reversed(combined_output.splitlines()):
        line_clean = line.strip()
        if line_clean and (
            "passed" in line_clean or "failed" in line_clean or "error" in line_clean
        ):
            summary_line = line_clean
            break
    counts = parse_pytest_counts(summary_line)
    warning_info = analyze_pytest_warnings(combined_output, summary_line)
    warning_budget_exceeded = (
        test_proc.returncode == 0 and int(warning_info["warnings"]) > PYTEST_WARNING_BUDGET
    )
    gate_exit_code = (
        test_proc.returncode if test_proc.returncode != 0 else (1 if warning_budget_exceeded else 0)
    )
    failed_nodeids = extract_failed_nodeids(combined_output)
    failed_tests_truncated = len(failed_nodeids) > MAX_FAILED_TESTS_RECORDED
    failed_test_messages = extract_failed_test_messages(combined_output)

    if test_proc.returncode != 0:
        save_failure_record(
            command=command_str,
            branches=[step["branch"] for step in steps],
            merge_heads=[step["merge_head"] for step in steps],
            final_tree=head_tree,
            counts=counts,
            failed_nodeids=failed_nodeids,
            failed_test_messages=failed_test_messages,
            output=combined_output,
            exit_code=test_proc.returncode,
            executed_at=executed_at,
            runner=runner,
        )

    evidence_data = {
        "kind": "batch",
        "suite": "full",
        "target": "tests/",
        "scope": "reduced" if decision.reduced else "full",
        "command": command_str,
        "base": str(plan.get("base") or "main"),
        "base_tree": base_tree,
        "branches": [step["branch"] for step in steps],
        "steps": steps,
        "final_tree": head_tree,
        "tree": head_tree,
        "commit": head_sha,
        "branch": branch_name,
        "worktree_clean": bool(clean_before and clean_after),
        "exit_code": gate_exit_code,
        "passed": counts["passed"],
        "failed": counts["failed"],
        "skipped": counts["skipped"],
        "summary": summary_line,
        "failed_tests": failed_nodeids[:MAX_FAILED_TESTS_RECORDED],
        "failed_tests_truncated": failed_tests_truncated,
        "failed_test_messages": failed_test_messages,
        **warning_evidence_fields(warning_info),
        "recorded_at": executed_at,
        "executed_at": executed_at,
    }
    if decision.reduced:
        evidence_data["excluded_tests"] = list(decision.excluded_tests)
        evidence_data["excluded_test_count"] = len(decision.excluded_tests)
        evidence_data["scope_reason"] = decision.reason
    try:
        write_batch_evidence_atomic(target_path, evidence_data)
    except OSError as exc:
        return 1, f"묶음 증거 파일 작성 실패 ({target_path}): {exc}"

    helper = _records_helpers()
    helper.record_command_result(
        Path.cwd(),
        tree=head_tree,
        command=command_str,
        exit_code=gate_exit_code,
        worktree_clean=bool(clean_before and clean_after),
        executed_at=executed_at,
        summary=summary_line,
        passed=counts["passed"],
        failed=counts["failed"],
        skipped=counts["skipped"],
        records_dir=records_dir,
    )

    scope_detail = (
        f"\n  scope: reduced (제외 {len(decision.excluded_tests)}개, 사유: {decision.reason})"
        if decision.reduced
        else ""
    )
    if test_proc.returncode != 0:
        lines = [
            f"[premerge-gate] 묶음 전량 테스트 실패 (종료 코드: {test_proc.returncode}).",
            f"증거가 기록되었으나 실패 상태입니다: {summary_line}{scope_detail}",
        ]
        if failed_nodeids:
            lines.append("실패한 테스트:")
            lines.extend(f"  - {nodeid}" for nodeid in failed_nodeids[:MAX_FAILED_TESTS_IN_MESSAGE])
        return test_proc.returncode, "\n".join(lines)
    if warning_budget_exceeded:
        return 1, format_warning_budget_failure(
            warning_info,
            summary_line,
            prefix="묶음 전량 테스트는 통과했으나 ",
            scope_detail=scope_detail,
        )
    return 0, (
        f"[premerge-gate] 묶음 전량 테스트 통과 및 증거 기록 완료{scope_detail}\n"
        f"  commit: {head_sha[:8]}\n"
        f"  branches: {', '.join(step['branch'] for step in steps)}\n"
        f"  summary: {summary_line}\n"
        f"  file: {target_path}"
    )


def install_git_hooks(runner: Runner = run_process) -> tuple[int, str]:
    """pre-commit 및 prepare-commit-msg git hook 을 모두 설치합니다."""
    git_dir_proc = runner(["git", "rev-parse", "--git-dir"])
    git_common_proc = runner(["git", "rev-parse", "--git-common-dir"])
    warning_str = ""
    if (
        git_dir_proc.returncode == 0
        and git_common_proc.returncode == 0
        and git_dir_proc.stdout.strip() != git_common_proc.stdout.strip()
    ):
        warning_str = (
            "\n[주의] 워크트리 환경에서 hook을 설치하면 INSTALL_PYTHON이 워크트리 venv를 가리켜 "
            "워크트리 삭제 시 훅이 손상될 수 있습니다. 주 저장소 루트에서 설치를 수행하십시오.\n"
        )

    cmd = [
        "uv",
        "run",
        "pre-commit",
        "install",
        "--hook-type",
        "pre-commit",
        "--hook-type",
        "prepare-commit-msg",
    ]
    proc = runner(cmd)
    if proc.returncode != 0:
        return proc.returncode, f"git hook 설치 실패:\n{proc.stderr.strip() or proc.stdout.strip()}"
    return (
        0,
        f"[premerge-gate] pre-commit 및 prepare-commit-msg 훅이 정상 설치되었습니다.{warning_str}",
    )


def parse_arguments(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="main 브랜치 병합 시 전량 테스트 통과 증거를 검증하는 게이트"
    )
    parser.add_argument(
        "commit_msg_file",
        nargs="?",
        default=None,
        help="커밋 메시지 파일 경로 (prepare-commit-msg 훅 1번째 인자)",
    )
    parser.add_argument(
        "commit_source",
        nargs="?",
        default=None,
        help="커밋 소스 유형 (prepare-commit-msg 훅 2번째 인자: merge, message, template, commit, squash 등)",
    )
    parser.add_argument(
        "commit_sha",
        nargs="?",
        default=None,
        help="커밋 SHA (prepare-commit-msg 훅 3번째 인자)",
    )
    parser.add_argument(
        "--record",
        action="store_true",
        help="현재 HEAD 커밋에 대해 전량 테스트를 실행하고 증거 파일을 기록합니다.",
    )
    parser.add_argument(
        "--merge-result-tree",
        action="store_true",
        help="현재 인덱스의 병합 결과 트리(git write-tree) 기준으로 전량 테스트 증거를 기록합니다.",
    )
    parser.add_argument(
        "--batch-plan",
        type=Path,
        default=None,
        help="묶음 병합 계획 JSON 경로. --record 와 함께 쓰면 묶음 증거를 기록합니다.",
    )
    parser.add_argument(
        "--install-hooks",
        action="store_true",
        help="pre-commit 및 prepare-commit-msg 훅을 Git 저장소에 설치합니다.",
    )
    parser.add_argument(
        "--target-branch",
        default="main",
        help="게이트를 강제할 대상 브랜치 이름 (기본값: main)",
    )
    parser.add_argument(
        "--evidence-path",
        type=Path,
        default=None,
        help=f"전량 테스트 증거 JSON 파일 경로 (기본값: 주 저장소 {DEFAULT_EVIDENCE_PATH})",
    )
    parser.add_argument(
        "--source-commit",
        help="검증할 소스 커밋 SHA (미지정 시 git MERGE_HEAD 사용)",
    )
    parser.add_argument(
        "--no-reuse",
        action="store_true",
        help="같은 tree 의 전량 테스트 실행 기록이 있어도 재사용하지 않고 다시 실행합니다.",
    )
    parser.add_argument(
        "--commit-source",
        dest="opt_commit_source",
        default=None,
        help="명시적 커밋 소스 지정 (merge, message 등)",
    )
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None,
    runner: Runner = run_process,
) -> int:
    args = parse_arguments(argv)

    if args.install_hooks:
        code, message = install_git_hooks(runner=runner)
    elif args.record and args.batch_plan is not None:
        code, message = record_batch_evidence(
            plan_path=args.batch_plan,
            evidence_path=args.evidence_path,
            runner=runner,
            no_reuse=args.no_reuse,
        )
    elif args.record:
        code, message = record_evidence(
            evidence_path=args.evidence_path,
            runner=runner,
            no_reuse=args.no_reuse,
            merge_result_tree=args.merge_result_tree,
        )
    else:
        commit_src: str | None
        if args.opt_commit_source:
            commit_src = args.opt_commit_source
        elif args.commit_source:
            commit_src = args.commit_source
        elif args.commit_msg_file:
            commit_src = "none"
        else:
            commit_src = "merge"

        code, message = verify_premerge_gate(
            target_branch=args.target_branch,
            evidence_path=args.evidence_path,
            source_commit=args.source_commit,
            commit_source=commit_src,
            runner=runner,
            no_reuse=args.no_reuse,
        )

    stream = sys.stdout if code == 0 else sys.stderr
    print(message, file=stream)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
