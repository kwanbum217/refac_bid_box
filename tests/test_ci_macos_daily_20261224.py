"""macOS 일일 시험 분리와 시계 전진 감시 회귀 시험(2026-12-24).

macOS 조합은 병합 조건이 아닌 날짜 의존 시험·누락 감시 워크플로 사양을 고정합니다.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
CI_WORKFLOW = WORKFLOWS / "ci.yml"
WINDOWS_DAILY_WORKFLOW = WORKFLOWS / "windows-daily.yml"
MACOS_DAILY_WORKFLOW = WORKFLOWS / "macos-daily.yml"
CLOCK_FORWARD_WORKFLOW = WORKFLOWS / "clock-forward-daily.yml"


def _load_yaml(path: Path) -> dict:
    import yaml

    assert path.is_file(), f"{path} 이 없습니다"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{path} YAML 객체가 아닙니다"
    return data


def _trigger(workflow: dict) -> dict:
    return workflow.get("on") or workflow.get(True)


def _orca_gate_test_lists(workflow: dict) -> list[list[str]]:
    found: list[list[str]] = []
    for job in workflow["jobs"].values():
        for step in job.get("steps", []):
            if step.get("name") == "Run orca scripts individual coverage gate":
                found.append(re.findall(r"tests/[\w./-]+\.py", step["run"]))
    return found


def test_ci_matrix_drops_macos_but_keeps_merge_required_jobs() -> None:
    text = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "macos-latest" not in text
    assert "brew install libomp" not in text
    workflow = _load_yaml(CI_WORKFLOW)
    jobs = workflow["jobs"]
    for name in (
        "lint-and-validate",
        "supply-chain",
        "cross-platform-test",
        "cross-platform-test-shards",
        "cross-platform-test-verify",
        "pytest-warning-budget",
        "e2e-browser-test",
        "docker-build",
        "mysql-ngram-integration",
        "g1-schema-signature",
    ):
        assert name in jobs, f"병합 조건 작업이 빠졌습니다: {name}"

    jobs = workflow["jobs"]
    matrix = jobs["cross-platform-test"]["strategy"]["matrix"]
    combos = {
        (os_name, py) for os_name in matrix.get("os", []) for py in matrix.get("python-version", [])
    }
    combos.update((entry["os"], entry["python-version"]) for entry in matrix.get("include", []))
    assert combos == {("ubuntu-latest", "3.12"), ("ubuntu-latest", "3.13")}
    assert set(jobs["cross-platform-test-shards"]["strategy"]["matrix"]["os"]) == {"ubuntu-latest"}
    trigger = _trigger(workflow)
    assert set(trigger) == {"push", "pull_request"}


def test_macos_daily_workflow_keeps_all_cross_platform_steps() -> None:
    ci = _load_yaml(CI_WORKFLOW)
    macos = _load_yaml(MACOS_DAILY_WORKFLOW)
    assert set(_trigger(macos)) == {"schedule", "workflow_dispatch"}
    schedule = _trigger(macos)["schedule"]
    assert len(schedule) == 1
    windows = _load_yaml(WINDOWS_DAILY_WORKFLOW)
    assert schedule[0]["cron"] != _trigger(windows)["schedule"][0]["cron"]

    macos_job = macos["jobs"]["cross-platform-test"]
    assert macos_job["runs-on"] == "${{ matrix.os }}"
    matrix = macos_job["strategy"]["matrix"]
    assert matrix.get("os") == ["macos-latest"]
    assert matrix.get("python-version") == ["3.11"]
    assert not matrix.get("include")

    ci_steps = ci["jobs"]["cross-platform-test"]["steps"]
    macos_steps = macos_job["steps"]
    omp = [step for step in macos_steps if "brew install libomp" in (step.get("run") or "")]
    assert len(omp) == 1, "macOS OpenMP 런타임 설치 단계가 없습니다"
    remaining = [step for step in macos_steps if step not in omp]
    assert remaining == ci_steps, "ci.yml 시험 단계와 macOS 일일 시험 단계가 다릅니다"
    assert "continue-on-error" not in MACOS_DAILY_WORKFLOW.read_text(encoding="utf-8")


def test_workflows_share_orca_gate_list_and_include_all_gate13_tests() -> None:
    ci_lists = _orca_gate_test_lists(_load_yaml(CI_WORKFLOW))
    windows_lists = _orca_gate_test_lists(_load_yaml(WINDOWS_DAILY_WORKFLOW))
    macos_lists = _orca_gate_test_lists(_load_yaml(MACOS_DAILY_WORKFLOW))
    assert len(ci_lists) >= 1
    assert len(windows_lists) == 1
    assert len(macos_lists) == 1
    expected = sorted(windows_lists[0])
    assert expected
    for paths in ci_lists:
        assert sorted(paths) == expected, "ci.yml orca 커버리지 목록이 다릅니다"
    assert sorted(macos_lists[0]) == expected, "macos-daily.yml orca 커버리지 목록이 다릅니다"
    assert len(expected) == len(set(expected)), "orca 커버리지 목록에 중복 시험이 있습니다"
    for path in expected:
        assert (ROOT / path).is_file(), f"orca 커버리지 목록의 시험 파일이 없습니다: {path}"
    gate13_tests = {
        p.relative_to(ROOT).as_posix() for p in (ROOT / "tests").glob("test_gate13_*.py")
    }
    assert gate13_tests, "게이트 13 시험 파일이 없습니다"
    missing = sorted(gate13_tests - set(expected))
    assert not missing, f"게이트 13 시험이 orca 커버리지 목록에 빠졌습니다: {missing}"


def test_clock_forward_daily_installs_faketime_and_runs_full_suite() -> None:
    workflow = _load_yaml(CLOCK_FORWARD_WORKFLOW)
    trigger = _trigger(workflow)
    assert set(trigger) == {"schedule", "workflow_dispatch"}
    assert len(trigger["schedule"]) == 1
    assert len(workflow["jobs"]) == 1
    job = next(iter(workflow["jobs"].values()))
    assert job["runs-on"] == "ubuntu-latest"
    env = job.get("env", {})
    assert str(env.get("FAKETIME_DONT_FAKE_MONOTONIC")) == "1"

    steps = job["steps"]
    names = [step.get("name", "") for step in steps]
    deps_index = names.index("Install dependencies")
    faketime_index = names.index("Install faketime")
    run_index = names.index("Run full pytest 30 days ahead")
    assert deps_index < faketime_index < run_index
    text = json.dumps(job, ensure_ascii=False)
    assert "apt-get install" in text
    assert "faketime" in text
    assert "--exclude-monotonic" in text
    run = steps[run_index]["run"]
    assert "faketime" in run
    assert "+30d" in run
    assert "pytest tests/" in run
    assert "-m 'not data_assets'" in run
    assert "--ignore=tests/e2e" in run
    assert "continue-on-error" not in CLOCK_FORWARD_WORKFLOW.read_text(encoding="utf-8")
    assert "uv add" not in text
    assert "pip install" not in text

    import scripts.ci_main_status_gate as gate

    assert "clock-forward-daily.yml" in gate.NON_GATING_WORKFLOWS
    assert "macos-daily.yml" in gate.NON_GATING_WORKFLOWS
    assert set(gate.NON_GATING_WORKFLOWS) == {
        "windows-daily.yml",
        "macos-daily.yml",
        "clock-forward-daily.yml",
    }


def _status_runner(
    *,
    jobs: list[dict] | None = None,
    view_rc: int = 0,
    view_raw: str | None = None,
    view_exc: OSError | None = None,
) -> object:
    def runner(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        cmd_list = list(cmd)
        if cmd_list[:3] == ["git", "diff", "--name-only"]:
            return subprocess.CompletedProcess(cmd_list, 0, "src/api.py\n", "")
        if cmd_list[:3] == ["gh", "run", "list"]:
            runs = [
                {
                    "databaseId": 9001,
                    "conclusion": "failure",
                    "createdAt": "2026-12-22T00:00:00Z",
                }
            ]
            return subprocess.CompletedProcess(cmd_list, 0, json.dumps(runs), "")
        if cmd_list[:3] == ["gh", "run", "view"]:
            if view_exc is not None:
                raise view_exc
            stdout = view_raw if view_raw is not None else json.dumps({"jobs": jobs or []})
            return subprocess.CompletedProcess(cmd_list, view_rc, stdout, "view failed")
        return subprocess.CompletedProcess(cmd_list, 0, "", "")

    return runner


def _check_status(runner: object) -> tuple[int, str]:
    import scripts.ci_main_status_gate as gate

    return gate.check_main_ci_status(
        base="main",
        head="MERGE_HEAD",
        runner=runner,
        now=dt.datetime(2026, 12, 24, 12, 0, tzinfo=dt.UTC),
    )


def test_clock_forward_full_suite_uses_multithreaded_libfaketime() -> None:
    workflow = _load_yaml(CLOCK_FORWARD_WORKFLOW)
    job = next(iter(workflow["jobs"].values()))
    run_step = next(
        step for step in job["steps"] if step.get("name") == "Run full pytest 30 days ahead"
    )
    run = run_step["run"]
    assert "faketime -m --exclude-monotonic -f '+30d' uv run pytest tests/ -q" in run
    assert "faketime --exclude-monotonic" not in run


def test_clock_forward_sleep_shim_is_not_shadowed_by_test_sitecustomize() -> None:
    workflow = _load_yaml(CLOCK_FORWARD_WORKFLOW)
    job = next(iter(workflow["jobs"].values()))
    shim_step = next(
        step
        for step in job["steps"]
        if step.get("name") == "Install real-relative sleep shim for faketime"
    )
    shim_run = shim_step["run"]
    assert ".pth" in shim_run
    assert "site.getsitepackages()" in shim_run
    assert "faketime_sleep_shim" in shim_run
    assert "sitecustomize" not in shim_run
    assert "GITHUB_ENV" not in shim_run


def test_clock_forward_disables_file_stat_faking_and_keeps_clock_shift() -> None:
    workflow = _load_yaml(CLOCK_FORWARD_WORKFLOW)
    job = next(iter(workflow["jobs"].values()))
    env = job.get("env", {})
    assert str(env.get("NO_FAKE_STAT")) == "1"

    steps = job["steps"]
    verify_step = next(
        step for step in steps if step.get("name") == "Verify clock shift and monotonic clock"
    )
    verify_run = verify_step["run"]
    assert "faketime -m --exclude-monotonic -f '+30d'" in verify_run
    assert "faketime --exclude-monotonic" not in verify_run
    assert "os.utime" in verify_run
    assert "shutil.copy2" in verify_run
    assert "1_000_000_000" in verify_run
    assert "os.stat" in verify_run
    assert "REAL_EPOCH" in verify_run
    assert "29 * 86400" in verify_run
    assert "31 * 86400" in verify_run
    assert "time.time()" in verify_run


def test_main_status_gate_ignores_cancelled_only_jobs_with_output() -> None:
    runner = _status_runner(
        jobs=[
            {"name": "Test (ubuntu-latest, py3.12)", "conclusion": "success"},
            {"name": "Test (macos-latest, py3.11)", "conclusion": "cancelled"},
        ]
    )
    code, message = _check_status(runner)
    assert code == 0, message
    assert "취소된 작업만" in message
    assert "Test (macos-latest, py3.11)" in message
    assert "시험 실패로 세지 않아" in message


def test_main_status_gate_blocks_real_failures_and_view_errors() -> None:
    failed = _status_runner(
        jobs=[
            {"name": "Test (ubuntu-latest, py3.12)", "conclusion": "failure"},
            {"name": "Test (macos-latest, py3.11)", "conclusion": "cancelled"},
        ]
    )
    code, message = _check_status(failed)
    assert code == 1, message
    assert "Test (ubuntu-latest, py3.12)" in message
    assert "기능 병합을 차단" in message

    for runner in (
        _status_runner(view_rc=1),
        _status_runner(view_exc=OSError("gh unavailable")),
        _status_runner(view_raw="{not-json"),
        _status_runner(jobs=[]),
        _status_runner(jobs=[{"name": "only success", "conclusion": "success"}]),
    ):
        code, message = _check_status(runner)
        assert code == 1, f"조회 실패/판정 불가는 막아야 합니다: {message}"
