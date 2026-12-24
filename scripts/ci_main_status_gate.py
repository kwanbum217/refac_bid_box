#!/usr/bin/env python3
"""main CI 가 24시간 넘게 실패 중일 때 기능 병합을 차단합니다.

병합 판정은 main 브랜치의 CI 워크플로(`ci.yml`) 결과만 봅니다. 하루 1회 작업인
`windows-daily.yml`, `macos-daily.yml`, `clock-forward-daily.yml` 은 병합 조건이
아니므로 조회하지 않습니다.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess  # nosec B404 - git 및 gh 고정 인자 호출
import sys
from collections.abc import Callable, Sequence

Runner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]
FAILURE_WINDOW = dt.timedelta(hours=24)
UTC = dt.timezone.utc  # noqa: UP017 - 시스템 python3 3.9 병합 훅 호환
CI_WORKFLOW_NAME = "ci.yml"
# 병합 조건이 아닌 워크플로. ci.yml 조회 결과에 섞이지 않게 명시합니다.
NON_GATING_WORKFLOWS = (
    "windows-daily.yml",
    "macos-daily.yml",
    "clock-forward-daily.yml",
)


def run_process(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(command), capture_output=True, text=True, check=False, timeout=30
        )  # nosec B603 - 고정된 git 및 gh 인자 목록만 호출합니다
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(command, 127, "", str(exc))


def is_repair_change(path: str) -> bool:
    normalized = path.replace("\\", "/").removeprefix("./")
    return (
        normalized.startswith(".github/workflows/") and normalized.endswith(".yml")
    ) or normalized in {
        ".github/vulnerability-allowlist.yml",
        "Dockerfile",
        ".dockerignore",
    }


def parse_time(value: str) -> dt.datetime:
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def check_main_ci_status(
    *,
    base: str = "main",
    head: str = "MERGE_HEAD",
    runner: Runner = run_process,
    now: dt.datetime | None = None,
    ci_repair_reason: str | None = None,
) -> tuple[int, str]:
    """병합 변경과 main CI 상태에 따라 (종료 코드, 설명)을 반환합니다."""
    if ci_repair_reason and ci_repair_reason.strip():
        return 0, f"[main-ci-gate] CI 복구 사유로 통과: {ci_repair_reason.strip()}"

    diff = runner(["git", "diff", "--name-only", f"{base}...{head}"])
    if diff.returncode != 0:
        return 1, f"[main-ci-gate] 병합 변경 파일 확인 실패: {diff.stderr.strip()}"
    changed = [line.strip() for line in diff.stdout.splitlines() if line.strip()]
    if changed and all(is_repair_change(path) for path in changed):
        return 0, "[main-ci-gate] 변경 파일이 CI 복구 범위에 있어 통과합니다."

    try:
        runs_proc = runner(
            [
                "gh",
                "run",
                "list",
                "--workflow",
                CI_WORKFLOW_NAME,
                "--branch",
                "main",
                "--limit",
                "100",
                "--json",
                "databaseId,conclusion,createdAt",
            ]
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 0, f"[main-ci-gate] 경고: gh 실행 불가로 오프라인 통과합니다: {exc}"
    if runs_proc.returncode != 0:
        detail = runs_proc.stderr.strip() or "gh run list 실패"
        return 0, f"[main-ci-gate] 경고: GitHub 조회 실패로 오프라인 통과합니다: {detail}"

    try:
        runs = json.loads(runs_proc.stdout)
        if not isinstance(runs, list):
            raise ValueError("응답이 배열이 아닙니다")
        parsed_runs = [
            (run, parse_time(str(run["createdAt"])))
            for run in runs
            if isinstance(run, dict) and run.get("createdAt")
        ]
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        return 0, f"[main-ci-gate] 경고: GitHub 응답 해석 실패로 오프라인 통과합니다: {exc}"

    if not parsed_runs:
        return 0, "[main-ci-gate] 확인 가능한 main CI 실행이 없어 통과합니다."
    latest, latest_at = max(parsed_runs, key=lambda item: item[1])
    if latest.get("conclusion") != "failure":
        return 0, "[main-ci-gate] main CI 최신 실행이 실패 상태가 아니어서 통과합니다."

    successes = [
        created_at
        for run, created_at in parsed_runs
        if run.get("conclusion") == "success" and created_at <= latest_at
    ]
    red_since = max(successes) if successes else min(created_at for _, created_at in parsed_runs)
    current_time = now or dt.datetime.now(UTC)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=UTC)
    elapsed = current_time.astimezone(UTC) - red_since
    if elapsed <= FAILURE_WINDOW:
        return 0, f"[main-ci-gate] main CI 실패 지속 시간이 24시간 이내라 통과합니다 ({elapsed})."

    run_id = str(latest.get("databaseId") or "")
    try:
        jobs_proc = runner(["gh", "run", "view", run_id, "--json", "jobs"])
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, f"[main-ci-gate] 실패 job 조회 실패로 기능 병합을 차단합니다: {exc}"
    if jobs_proc.returncode != 0:
        detail = jobs_proc.stderr.strip() or "gh run view 실패"
        return 1, f"[main-ci-gate] 실패 job 조회 실패로 기능 병합을 차단합니다: {detail}"
    try:
        jobs_data = json.loads(jobs_proc.stdout)
        if not isinstance(jobs_data, dict) or not isinstance(jobs_data.get("jobs"), list):
            raise ValueError("jobs 배열이 없습니다")
        jobs = jobs_data["jobs"]
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        return 1, (
            f"[main-ci-gate] 실패 job 조회 결과를 해석할 수 없어 기능 병합을 차단합니다: {exc}"
        )

    failed_jobs: list[str] = []
    cancelled_jobs: list[str] = []
    unknown_jobs: list[str] = []
    for job in jobs:
        if not isinstance(job, dict):
            unknown_jobs.append("형식이 다른 job 항목")
            continue
        job_name = str(job.get("name") or "이름 미확인 작업")
        conclusion = job.get("conclusion")
        if conclusion == "failure":
            failed_jobs.append(job_name)
        elif conclusion == "cancelled":
            cancelled_jobs.append(job_name)
        elif conclusion not in {"success", "skipped", "neutral"}:
            unknown_jobs.append(f"{job_name}({conclusion})")

    hours = elapsed.total_seconds() / 3600
    if not failed_jobs and not unknown_jobs and cancelled_jobs:
        names = ", ".join(cancelled_jobs)
        return 0, (
            f"[main-ci-gate] main CI 실행 {run_id} 은 실패 상태이지만 실패한 작업이 없고 "
            f"취소된 작업만 있습니다({names}). 시험 실패로 세지 않아 기능 병합을 차단하지 "
            f"않습니다. 마지막 성공 이후 {hours:.1f}시간."
        )

    if failed_jobs or unknown_jobs:
        failed_names = ", ".join(failed_jobs + unknown_jobs)
    else:
        failed_names = "실패 job 이름을 확인할 수 없음"
    return 1, (
        f"[main-ci-gate] main CI 실패가 마지막 성공 이후 {hours:.1f}시간 지속 중입니다. "
        f"기능 병합을 차단합니다. 실패 job: {failed_names}. "
        "CI 복구 변경이거나 --ci-repair 사유를 지정하십시오."
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="main CI 장기 실패 병합 게이트")
    parser.add_argument("--base", default="main")
    parser.add_argument("--head", default="MERGE_HEAD")
    parser.add_argument("--ci-repair", help="CI 복구 병합 사유")
    args = parser.parse_args(argv)
    code, message = check_main_ci_status(
        base=args.base, head=args.head, ci_repair_reason=args.ci_repair
    )
    print(message, file=sys.stdout if code == 0 else sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
