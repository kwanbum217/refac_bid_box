"""CI 에서 lint 그룹을 빼는 모든 작업의 uv run 재동기화 차단을 정적으로 검증합니다.

작업은 actionlint-py 소스 빌드와 GitHub 릴리스 자산 다운로드(HTTP 618)를 피하려고
``uv sync --no-group lint`` 로 lint 그룹을 뺍니다. 그런데 ``uv run`` 은 기본
그룹(dev, lint) 기준으로 환경을 재동기화하므로, 재동기화를 끄지 않으면 lint 그룹이
되살아납니다. 이 시험은 ``uv sync --no-group lint`` 를 쓰는 모든 작업에서 그 작업의
모든 ``uv run`` 이 작업/단계 ``UV_NO_SYNC`` 또는 ``--no-sync`` 로 덮여 있는지
확인합니다.

워크플로를 실행하지 않고 파일 내용만 대조합니다.
"""

LINT_GROUP_SYNC = "uv sync"
LINT_GROUP_FLAGS = ("--no-group lint", "--no-group=lint")


def _ci_jobs() -> dict:
    from pathlib import Path

    import yaml

    workflow = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"
    data = yaml.safe_load(workflow.read_text(encoding="utf-8"))
    jobs = data.get("jobs")
    assert isinstance(jobs, dict), "ci.yml 에 jobs 테이블이 있어야 합니다."
    return jobs


def _enabled(value: object) -> bool:
    if value is None:
        return False
    return str(value).strip().lower() not in ("", "0", "false", "no")


def _steps(job: dict) -> list[dict]:
    steps = job.get("steps", [])
    assert isinstance(steps, list), "job steps 는 배열이어야 합니다."
    return [step for step in steps if isinstance(step, dict)]


def _removes_lint_group(job: dict) -> bool:
    for step in _steps(job):
        run = str(step.get("run", ""))
        if LINT_GROUP_SYNC in run and any(flag in run for flag in LINT_GROUP_FLAGS):
            return True
    return False


def _prepares_actionlint_directly(job: dict) -> bool:
    """워크플로 정적 검사 작업은 actionlint 바이너리를 직접 준비해 uv 재동기화와 무관합니다.

    이 작업은 actionlint 를 ``uv run`` 이 아니라 체크섬으로 검증한 고정 버전
    바이너리로 실행하므로, lint 그룹 재동기화 가드의 대상이 아닙니다.
    """
    return any("actionlint" in str(step.get("run", "")) for step in _steps(job))


def _lint_group_excluding_jobs() -> dict[str, dict]:
    return {
        name: job
        for name, job in _ci_jobs().items()
        if isinstance(job, dict) and _removes_lint_group(job)
    }


def test_multiple_jobs_exclude_lint_group() -> None:
    targets = _lint_group_excluding_jobs()
    assert len(targets) >= 2, (
        "ci.yml 에서 uv sync --no-group lint 로 lint 그룹을 빼는 작업이 2개 이상이어야 합니다. "
        f"발견: {sorted(targets)}"
    )


def test_lint_group_excluding_jobs_do_not_resync_on_uv_run() -> None:
    uncovered = []
    checked_jobs = 0
    for name, job in sorted(_lint_group_excluding_jobs().items()):
        if _prepares_actionlint_directly(job):
            continue
        checked_jobs += 1
        job_no_sync = _enabled((job.get("env") or {}).get("UV_NO_SYNC"))
        for step in _steps(job):
            step_no_sync = _enabled((step.get("env") or {}).get("UV_NO_SYNC"))
            for command in str(step.get("run", "")).splitlines():
                if "uv run" not in command:
                    continue
                if job_no_sync or step_no_sync or "--no-sync" in command:
                    continue
                uncovered.append(f"{name} / {step.get('name', '<이름 없음>')}: {command.strip()}")

    assert checked_jobs >= 2, (
        "lint 그룹을 빼는 작업 중 재동기화 가드 검사 대상이 2개 이상이어야 합니다. "
        f"검사: {checked_jobs}"
    )
    assert not uncovered, (
        "uv sync --no-group lint 로 lint 그룹을 뺀 작업의 uv run 이 기본 그룹으로 "
        "재동기화해 actionlint-py 를 다시 설치합니다. 작업/단계 UV_NO_SYNC 또는 "
        "uv run --no-sync 로 막아야 합니다:\n" + "\n".join(uncovered)
    )
