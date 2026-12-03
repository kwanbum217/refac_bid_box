"""CI 에서 lint 그룹을 빼는 모든 작업의 uv run 재동기화 차단을 정적으로 검증합니다.

작업은 actionlint-py 소스 빌드와 GitHub 릴리스 자산 다운로드(HTTP 618)를 피하려고
``uv sync --no-group lint`` 로 lint 그룹을 뺍니다. 그런데 ``uv run`` 은 기본
그룹(dev, lint) 기준으로 환경을 재동기화하므로, 재동기화를 끄지 않으면 lint 그룹이
되살아납니다. 이 시험은 lint 그룹을 빼고 동기화하는 모든 작업이 **작업 수준**
``UV_NO_SYNC: 1`` 을 두는지, 그리고 그 작업의 ``uv run`` 이 단계 ``UV_NO_SYNC``
또는 ``--no-sync`` 로 덮여 있는지 확인합니다.

표기 변형(``--no-group lint``, ``--no-group=lint``, 여러 ``--no-group`` 중 하나,
줄바꿈 연속)을 모두 인식하고, 그 인식 자체도 단위 시험으로 고정합니다.

워크플로를 실행하지 않고 파일 내용만 대조합니다.
"""

import re
import shlex

LINT_GROUP = "lint"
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


def _logical_commands(run: object) -> list[str]:
    """run 블록을 줄바꿈 연속과 셸 연산자 기준으로 개별 명령으로 나눕니다."""
    text = str(run or "").replace("\\\r\n", " ").replace("\\\n", " ")
    return [part for part in re.split(r"\r?\n|&&|\|\||;|\|", text) if part.strip()]


def _uv_sync_without_lint(command: str) -> bool:
    """한 셸 명령이 lint 그룹을 빼고 uv sync 를 실행하는지 판별합니다."""
    try:
        tokens = shlex.split(command, comments=True)
    except ValueError:
        tokens = command.split()
    for index in range(len(tokens) - 1):
        if tokens[index].rsplit("/", 1)[-1] != "uv" or tokens[index + 1] != "sync":
            continue
        excluded = []
        for position in range(index + 2, len(tokens)):
            argument = tokens[position]
            if argument == "--no-group" and position + 1 < len(tokens):
                excluded.append(tokens[position + 1])
            elif argument.startswith("--no-group="):
                excluded.append(argument.split("=", 1)[1])
        if LINT_GROUP in excluded:
            return True
    return False


def _removes_lint_group(job: dict) -> bool:
    return any(
        _uv_sync_without_lint(command)
        for step in _steps(job)
        for command in _logical_commands(step.get("run", ""))
    )


def _job_no_sync(job: dict) -> bool:
    """작업 수준 UV_NO_SYNC 만 인정합니다. 단계 env 만으로는 다른 단계가 열립니다."""
    env = job.get("env") or {}
    assert isinstance(env, dict), "job env 는 매핑이어야 합니다."
    return _enabled(env.get("UV_NO_SYNC"))


def _lint_group_excluding_jobs() -> dict[str, dict]:
    return {
        name: job
        for name, job in _ci_jobs().items()
        if isinstance(job, dict) and _removes_lint_group(job)
    }


def _job_with_runs(*runs: str) -> dict:
    return {"steps": [{"name": f"step-{index}", "run": run} for index, run in enumerate(runs)]}


def test_multiple_jobs_exclude_lint_group() -> None:
    targets = _lint_group_excluding_jobs()
    assert len(targets) >= 2, (
        "ci.yml 에서 uv sync 로 lint 그룹을 빼는 작업이 2개 이상이어야 합니다. "
        f"발견: {sorted(targets)}"
    )


def test_lint_group_excluding_jobs_set_job_level_uv_no_sync() -> None:
    targets = _lint_group_excluding_jobs()
    assert len(targets) >= 2, (
        "lint 그룹을 빼는 작업 중 작업 수준 UV_NO_SYNC 검사 대상이 2개 이상이어야 합니다. "
        f"발견: {sorted(targets)}"
    )
    missing = [name for name, job in sorted(targets.items()) if not _job_no_sync(job)]
    assert not missing, (
        "uv sync 로 lint 그룹을 뺀 작업이 작업 수준 UV_NO_SYNC 를 두지 않았습니다. "
        "이 작업의 uv run 이 기본 그룹으로 재동기화해 lint 그룹(actionlint-py)을 다시 "
        "설치합니다. 작업 env 에 UV_NO_SYNC: 1 을 두어야 합니다:\n" + "\n".join(missing)
    )


def test_lint_group_excluding_jobs_do_not_resync_on_uv_run() -> None:
    uncovered = []
    checked_jobs = 0
    for name, job in sorted(_lint_group_excluding_jobs().items()):
        checked_jobs += 1
        job_no_sync = _job_no_sync(job)
        for step in _steps(job):
            step_no_sync = _enabled((step.get("env") or {}).get("UV_NO_SYNC"))
            for command in _logical_commands(step.get("run", "")):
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
        "uv sync 로 lint 그룹을 뺀 작업의 uv run 이 기본 그룹으로 재동기화해 "
        "actionlint-py 를 다시 설치합니다. 작업/단계 UV_NO_SYNC 또는 "
        "uv run --no-sync 로 막아야 합니다:\n" + "\n".join(uncovered)
    )


def test_detector_recognizes_lint_group_flag_variants() -> None:
    variants = (
        "uv sync --no-group lint",
        "uv sync --no-group=lint",
        "uv sync --frozen --no-group dev --no-group lint",
        "uv sync --no-group lint --group dev",
        'cd backend && uv run python -c "print(1)"\nuv sync \\\n  --no-group lint',
        "uv sync --no-group 'lint'",
    )
    for run in variants:
        assert _removes_lint_group(_job_with_runs(run)), f"표기를 인식하지 못했습니다: {run!r}"

    non_variants = (
        "uv sync",
        "uv sync --group lint",
        "uv sync --no-group dev",
        "uv run pytest -q",
        "# uv sync --no-group lint 는 주석입니다",
    )
    for run in non_variants:
        assert not _removes_lint_group(_job_with_runs(run)), f"잘못 인식했습니다: {run!r}"


def test_job_level_no_sync_is_required_even_when_one_step_sets_it() -> None:
    step_only = {
        "env": {},
        "steps": [
            {"name": "sync", "run": "uv sync --no-group lint"},
            {"name": "check", "run": "uv run ruff check .", "env": {"UV_NO_SYNC": "1"}},
        ],
    }
    assert _removes_lint_group(step_only), "단계 env 예시에서 lint 그룹 제외를 인식해야 합니다."
    assert not _job_no_sync(step_only), "단계 env 만 있는 경우 작업 수준 가드로 보면 안 됩니다."
