"""CI 시험 작업(Test 매트릭스)의 uv run 재동기화 차단을 정적으로 검증합니다.

시험 작업은 actionlint-py 소스 빌드와 GitHub 릴리스 자산 다운로드(HTTP 618)를
피하려고 ``uv sync --no-group lint`` 로 lint 그룹을 뺍니다. 그런데 ``uv run`` 은
기본 그룹(dev, lint) 기준으로 환경을 재동기화하므로, 재동기화를 끄지 않으면
lint 그룹이 되살아납니다. 이 시험은 시험 작업 안의 모든 ``uv run`` 이 작업/단계
``UV_NO_SYNC`` 또는 ``--no-sync`` 로 덮여 있는지 확인합니다.

워크플로를 실행하지 않고 파일 내용만 대조합니다.
"""


def _test_job() -> dict:
    from pathlib import Path

    import yaml

    workflow = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"
    data = yaml.safe_load(workflow.read_text(encoding="utf-8"))
    jobs = data["jobs"]
    job_id = "cross-platform-test"
    assert job_id in jobs, f"ci.yml 에 {job_id} 작업이 있어야 합니다."
    return jobs[job_id]


def _enabled(value: object) -> bool:
    if value is None:
        return False
    return str(value).strip().lower() not in ("", "0", "false", "no")


def test_test_job_uv_run_does_not_resync_default_groups() -> None:
    job = _test_job()
    steps = job["steps"]

    sync_runs = [
        str(step.get("run", ""))
        for step in steps
        if "uv sync" in str(step.get("run", "")) and "--no-group lint" in str(step.get("run", ""))
    ]
    assert sync_runs, "시험 작업은 uv sync --no-group lint 로 lint 그룹을 빼야 합니다."

    job_no_sync = _enabled((job.get("env") or {}).get("UV_NO_SYNC"))

    checked = 0
    uncovered = []
    for step in steps:
        run_text = str(step.get("run", ""))
        if "uv run" not in run_text:
            continue
        step_no_sync = _enabled((step.get("env") or {}).get("UV_NO_SYNC"))
        for command in run_text.splitlines():
            if "uv run" not in command:
                continue
            checked += 1
            if job_no_sync or step_no_sync or "--no-sync" in command:
                continue
            uncovered.append(f"{step.get('name', '<이름 없음>')}: {command.strip()}")

    assert checked > 0, "시험 작업에 uv run 단계가 있어야 합니다."
    assert not uncovered, (
        "시험 작업의 uv run 이 기본 그룹으로 재동기화해 lint 그룹(actionlint-py)을 "
        "다시 설치합니다. 작업/단계 UV_NO_SYNC 또는 uv run --no-sync 로 막아야 합니다:\n"
        + "\n".join(uncovered)
    )
