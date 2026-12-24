"""공식 CI 8조각 적용 회귀 시험(2026-12-22).

새 심볼은 시험 함수 안에서 확인하고 기준 코드에서는 단언 실패로 떨어지게 합니다.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import subprocess
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
TRIAL_WORKFLOW = ROOT / ".github" / "workflows" / "full-suite-shards.yml"
WINDOWS_DAILY_WORKFLOW = ROOT / ".github" / "workflows" / "windows-daily.yml"
MACOS_DAILY_WORKFLOW = ROOT / ".github" / "workflows" / "macos-daily.yml"


def _load_shard_module():
    assert (ROOT / "scripts" / "ci_shard_tests.py").is_file()
    assert importlib.util.find_spec("scripts.ci_shard_tests") is not None
    return importlib.import_module("scripts.ci_shard_tests")


def _load_ci_workflow() -> dict:
    import yaml

    assert CI_WORKFLOW.is_file(), ".github/workflows/ci.yml 이 없습니다"
    data = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_windows_and_ubuntu_311_are_split_into_verified_shards() -> None:
    module = _load_shard_module()
    assert hasattr(module, "CROSS_PLATFORM_SHARD_IDS"), "공식 CI 조각 목록이 없습니다"
    workflow = _load_ci_workflow()
    jobs = workflow["jobs"]

    matrix = jobs["cross-platform-test"]["strategy"]["matrix"]
    combos = {
        (os_name, py) for os_name in matrix.get("os", []) for py in matrix.get("python-version", [])
    }
    combos.update((entry["os"], entry["python-version"]) for entry in matrix.get("include", []))
    assert ("windows-latest", "3.11") not in combos
    assert ("ubuntu-latest", "3.11") not in combos
    assert combos == {("ubuntu-latest", "3.12"), ("ubuntu-latest", "3.13")}
    assert ("ubuntu-latest", "3.12") in combos
    assert ("ubuntu-latest", "3.13") in combos

    shard_job = jobs["cross-platform-test-shards"]
    shard_matrix = shard_job["strategy"]["matrix"]
    assert set(shard_matrix["os"]) == {"ubuntu-latest"}
    assert shard_matrix["python-version"] == ["3.11"]
    assert list(shard_matrix["shard"]) == list(module.CROSS_PLATFORM_SHARD_IDS)
    shard_text = json.dumps(shard_job, ensure_ascii=False)
    assert "scripts/ci_shard_tests.py plan --suite cross-platform" in shard_text
    assert "-p scripts.ci_shard_tests" in shard_text
    assert "--cov=src" in shard_text

    verify_job = jobs["cross-platform-test-verify"]
    assert verify_job["needs"] == "cross-platform-test-shards"
    assert verify_job["if"] == "always()"
    assert set(verify_job["strategy"]["matrix"]["os"]) == {"ubuntu-latest"}
    verify_text = json.dumps(verify_job, ensure_ascii=False)
    assert "scripts/ci_shard_tests.py verify" in verify_text
    assert "coverage report --fail-under=80" in verify_text
    for shard_id in module.CROSS_PLATFORM_SHARD_IDS:
        assert shard_id in verify_text

    trigger = workflow.get("on") or workflow.get(True)
    push_branches = trigger["push"]["branches"]
    assert "**" in push_branches, "작업 브랜치 푸시에서도 ubuntu 조각 CI 가 돌아야 합니다"

    assert WINDOWS_DAILY_WORKFLOW.is_file(), ".github/workflows/windows-daily.yml 이 없습니다"
    import yaml

    daily = yaml.safe_load(WINDOWS_DAILY_WORKFLOW.read_text(encoding="utf-8"))
    daily_trigger = daily.get("on") or daily.get(True)
    assert set(daily_trigger) == {"schedule", "workflow_dispatch"}
    daily_jobs = daily["jobs"]
    daily_matrix = daily_jobs["windows-test-shards"]["strategy"]["matrix"]
    assert list(daily_matrix["shard"]) == list(module.CROSS_PLATFORM_SHARD_IDS)
    assert daily_jobs["windows-test-shards"]["runs-on"] == "windows-latest"
    assert daily_jobs["windows-test-verify"]["needs"] == "windows-test-shards"
    assert "windows-latest" not in json.dumps(shard_job, ensure_ascii=False)
    assert "windows-latest" not in json.dumps(verify_job, ensure_ascii=False)

    assert MACOS_DAILY_WORKFLOW.is_file(), ".github/workflows/macos-daily.yml 이 없습니다"
    macos_daily = yaml.safe_load(MACOS_DAILY_WORKFLOW.read_text(encoding="utf-8"))
    macos_trigger = macos_daily.get("on") or macos_daily.get(True)
    assert set(macos_trigger) == {"schedule", "workflow_dispatch"}
    macos_jobs = macos_daily["jobs"]
    macos_matrix = macos_jobs["cross-platform-test"]["strategy"]["matrix"]
    macos_combos = {
        (os_name, py)
        for os_name in macos_matrix.get("os", [])
        for py in macos_matrix.get("python-version", [])
    }
    macos_combos.update(
        (entry["os"], entry["python-version"]) for entry in macos_matrix.get("include", [])
    )
    assert macos_combos == {("macos-latest", "3.11")}
    assert macos_jobs["cross-platform-test"]["runs-on"] == "${{ matrix.os }}"
    macos_steps = json.dumps(macos_jobs["cross-platform-test"], ensure_ascii=False)
    assert "brew install libomp" in macos_steps


def test_shard_ci_does_not_weaken_coverage_or_file_gates() -> None:
    module = _load_shard_module()
    assert hasattr(module, "CROSS_PLATFORM_SHARD_IDS"), "공식 CI 조각 목록이 없습니다"
    workflow = _load_ci_workflow()
    jobs = workflow["jobs"]

    def steps_by_name(job: dict) -> dict[str, dict]:
        return {step["name"]: step for step in job["steps"] if "name" in step}

    cross_steps = steps_by_name(jobs["cross-platform-test"])
    verify_steps = steps_by_name(jobs["cross-platform-test-verify"])
    gate_names = [
        name
        for name in cross_steps
        if ("coverage gate" in name and "individual" in name) or "scripts coverage gate" in name
    ]
    assert gate_names
    for name in gate_names:
        assert name in verify_steps, f"조각 검증 job 에 파일별 커버리지 게이트가 없습니다: {name}"
        assert verify_steps[name]["run"] == cross_steps[name]["run"], (
            f"파일별 커버리지 게이트 기준이 달라졌습니다: {name}"
        )

    full_pytest = cross_steps["Run pytest (SQLite in-memory with coverage)"]["run"]
    assert "--cov-fail-under=80" in full_pytest
    combined = next(
        step
        for name, step in verify_steps.items()
        if "Combine shard coverage and enforce 80 percent" in name
    )
    assert "--fail-under=80" in combined["run"]
    assert "coverage combine" in combined["run"]

    combined_text = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "continue-on-error" not in combined_text
    for line in combined_text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("uses:"):
            continue
        ref = stripped.split("uses:", 1)[1].strip()
        _, _, sha = ref.partition("@")
        assert len(sha.split()[0]) == 40, f"고정되지 않은 action 입니다: {ref}"


def test_concurrency_cancels_branch_runs_but_not_main() -> None:
    workflow = _load_ci_workflow()
    concurrency = workflow.get("concurrency")
    assert isinstance(concurrency, dict), "워크플로 concurrency 설정이 없습니다"
    assert "github.ref" in concurrency["group"]
    cancel = concurrency["cancel-in-progress"]
    assert isinstance(cancel, str), "main 실행을 취소하지 않도록 조건식이어야 합니다"
    assert "refs/heads/main" in cancel
    assert "!=" in cancel
    assert "==" not in cancel
    assert TRIAL_WORKFLOW.exists() is False, "시험용 full-suite-shards.yml 은 지워야 합니다"


def test_github_full_suite_evidence_required_jobs_exclude_windows() -> None:
    import scripts.premerge_full_suite_gate as gate_module

    module = _load_shard_module()
    assert gate_module.GITHUB_REQUIRED_PLATFORMS == ("ubuntu-latest",)
    names = gate_module.expected_github_full_suite_job_names()
    assert names
    assert all("windows-latest" not in name for name in names)
    expected = {
        f"Test shard (ubuntu-latest, py3.11, {shard_id})"
        for shard_id in module.CROSS_PLATFORM_SHARD_IDS
    } | {"Test shard verify (ubuntu-latest, py3.11)"}
    assert set(names) == expected

    workflow = _load_ci_workflow()
    shards_matrix = workflow["jobs"]["cross-platform-test-shards"]["strategy"]["matrix"]
    assert set(shards_matrix["os"]) == {"ubuntu-latest"}


def test_main_status_gate_reads_only_ci_workflow_not_windows_daily() -> None:
    import datetime as dt

    import scripts.ci_main_status_gate as status_gate

    commands: list[list[str]] = []

    def runner(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        cmd_list = list(cmd)
        commands.append(cmd_list)
        if cmd_list[:3] == ["git", "diff", "--name-only"]:
            return subprocess.CompletedProcess(cmd_list, 0, "src/api.py\n", "")
        if cmd_list[:3] == ["gh", "run", "list"]:
            workflow = cmd_list[cmd_list.index("--workflow") + 1]
            if workflow == "ci.yml":
                payload = [
                    {"databaseId": 1, "conclusion": "success", "createdAt": "2026-12-22T00:00:00Z"}
                ]
                return subprocess.CompletedProcess(cmd_list, 0, json.dumps(payload), "")
            if workflow == "windows-daily.yml":
                payload = [
                    {"databaseId": 2, "conclusion": "failure", "createdAt": "2026-12-22T00:00:00Z"}
                ]
                return subprocess.CompletedProcess(cmd_list, 0, json.dumps(payload), "")
            raise AssertionError(f"예상치 않은 워크플로 조회: {workflow}")
        if cmd_list[:3] == ["gh", "run", "view"]:
            raise AssertionError("실패 실행 상세를 조회하지 않아야 합니다")
        return subprocess.CompletedProcess(cmd_list, 0, "", "")

    code, message = status_gate.check_main_ci_status(
        base="main",
        head="MERGE_HEAD",
        runner=runner,
        now=dt.datetime(2026, 12, 23, 0, 0, tzinfo=dt.UTC),
    )
    assert code == 0, message
    gh_lists = [cmd for cmd in commands if cmd[:3] == ["gh", "run", "list"]]
    assert gh_lists, "main CI 실행을 조회해야 합니다"
    for cmd in gh_lists:
        assert cmd[cmd.index("--workflow") + 1] == "ci.yml"
    assert all("windows-daily" not in " ".join(cmd) for cmd in commands)
    assert status_gate.CI_WORKFLOW_NAME == "ci.yml"
    assert "windows-daily.yml" in status_gate.NON_GATING_WORKFLOWS
    assert "macos-daily.yml" in status_gate.NON_GATING_WORKFLOWS
    assert "clock-forward-daily.yml" in status_gate.NON_GATING_WORKFLOWS


def test_shard_verification_rejects_missing_and_duplicate_results(tmp_path: Path) -> None:
    module = _load_shard_module()
    assert hasattr(module, "CROSS_PLATFORM_SHARD_IDS"), "공식 CI 조각 목록이 없습니다"
    shard_ids = module.CROSS_PLATFORM_SHARD_IDS
    collection = "tests/test_a.py::test_one\ntests/test_a.py::test_two\n"

    def write_result(shard_id: str, nodeids: list[str]) -> None:
        payload = {
            "shard": shard_id,
            "complete": True,
            "tests": [{"nodeid": nodeid, "outcome": "passed"} for nodeid in nodeids],
            "file_durations": {},
        }
        path = tmp_path / f"shard-result-{shard_id}.json"
        path.write_text(json.dumps(payload), encoding="utf-8")

    write_result(shard_ids[0], ["tests/test_a.py::test_one", "tests/test_a.py::test_two"])
    ok, errors, _summary = module.verify_results(collection, tmp_path, shard_ids=shard_ids)
    assert ok is False
    assert any("결과 파일이 없습니다" in error for error in errors)

    for shard_id in shard_ids[1:]:
        write_result(shard_id, [])
    write_result(shard_ids[1], ["tests/test_a.py::test_two"])
    ok_dup, dup_errors, _ = module.verify_results(collection, tmp_path, shard_ids=shard_ids)
    assert ok_dup is False
    assert any("중복 실행된 시험" in error for error in dup_errors)

    write_result(shard_ids[0], ["tests/test_a.py::test_one"])
    write_result(shard_ids[1], ["tests/test_a.py::test_two"])
    ok_complete, complete_errors, _ = module.verify_results(
        collection, tmp_path, shard_ids=shard_ids
    )
    assert ok_complete is True, complete_errors


def _github_mock_runner(
    *,
    branch: str = "main",
    merge_head: str = "a" * 40,
    merge_tree: str = "b" * 40,
    commit_tree: str = "b" * 40,
    runs: list[dict[str, object]] | None = None,
    run_view: dict[str, object] | None = None,
    list_rc: int = 0,
    view_rc: int = 0,
):
    commands: list[list[str]] = []

    def runner(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        cmd_list = list(cmd)
        commands.append(cmd_list)
        if cmd_list == ["git", "branch", "--show-current"]:
            return subprocess.CompletedProcess(cmd_list, 0, stdout=f"{branch}\n", stderr="")
        if cmd_list == ["git", "rev-parse", "--verify", "MERGE_HEAD"]:
            return subprocess.CompletedProcess(cmd_list, 0, stdout=f"{merge_head}\n", stderr="")
        if cmd_list == ["git", "write-tree"]:
            return subprocess.CompletedProcess(cmd_list, 0, stdout=f"{merge_tree}\n", stderr="")
        if len(cmd_list) == 3 and cmd_list[:2] == ["git", "rev-parse"]:
            ref = cmd_list[2]
            if ref.endswith("^{tree}"):
                return subprocess.CompletedProcess(
                    cmd_list, 0, stdout=f"{commit_tree}\n", stderr=""
                )
            return subprocess.CompletedProcess(
                cmd_list, 0, stdout=f"{ref.replace('^{commit}', '')}\n", stderr=""
            )
        if cmd_list[:3] == ["gh", "run", "list"]:
            payload = (
                runs
                if runs is not None
                else [
                    {
                        "databaseId": 12345,
                        "headSha": merge_head,
                        "status": "completed",
                        "conclusion": "success",
                    }
                ]
            )
            return subprocess.CompletedProcess(
                cmd_list, list_rc, stdout=json.dumps(payload), stderr="lookup failed"
            )
        if cmd_list[:3] == ["gh", "run", "view"]:
            payload = (
                run_view
                if run_view is not None
                else {
                    "headSha": merge_head,
                    "status": "completed",
                    "conclusion": "success",
                    "jobs": [],
                }
            )
            return subprocess.CompletedProcess(
                cmd_list, view_rc, stdout=json.dumps(payload), stderr="view failed"
            )
        return subprocess.CompletedProcess(cmd_list, 0, stdout="", stderr="")

    runner.commands = commands  # type: ignore[attr-defined]
    return runner


def _successful_jobs(gate_module) -> list[dict[str, str]]:
    return [
        {"name": name, "status": "completed", "conclusion": "success"}
        for name in gate_module.expected_github_full_suite_job_names()
    ]


def test_github_full_suite_evidence_default_is_off(monkeypatch, tmp_path: Path):
    import scripts.premerge_full_suite_gate as gate_module
    from scripts.premerge_full_suite_gate import verify_premerge_gate

    assert hasattr(gate_module, "GITHUB_FULL_SUITE_EVIDENCE_ENV_VAR")
    monkeypatch.delenv(gate_module.GITHUB_FULL_SUITE_EVIDENCE_ENV_VAR, raising=False)
    runner = _github_mock_runner()
    code, msg = verify_premerge_gate(evidence_path=tmp_path / "missing.json", runner=runner)
    assert code == 1
    assert "존재하지 않습니다" in msg
    assert not any(cmd and cmd[0] == "gh" for cmd in runner.commands)


def test_github_full_suite_evidence_accepts_matching_tree_and_all_jobs(monkeypatch, tmp_path: Path):
    import scripts.premerge_full_suite_gate as gate_module
    from scripts.premerge_full_suite_gate import verify_premerge_gate

    assert hasattr(gate_module, "verify_github_full_suite_evidence")
    assert hasattr(gate_module, "expected_github_full_suite_job_names")
    monkeypatch.setenv(gate_module.GITHUB_FULL_SUITE_EVIDENCE_ENV_VAR, "1")
    jobs = _successful_jobs(gate_module)
    merge_head = "a" * 40
    runner = _github_mock_runner(
        merge_head=merge_head,
        run_view={
            "headSha": merge_head,
            "status": "completed",
            "conclusion": "success",
            "jobs": jobs,
        },
    )
    code, msg = verify_premerge_gate(evidence_path=tmp_path / "missing.json", runner=runner)
    assert code == 0, msg
    assert "GitHub 전량 시험 증거 검증 통과" in msg
    assert any(cmd[:3] == ["gh", "run", "list"] for cmd in runner.commands)
    assert any(cmd[:3] == ["gh", "run", "view"] for cmd in runner.commands)


def test_github_full_suite_evidence_rejects_tree_mismatch():
    import scripts.premerge_full_suite_gate as gate_module

    assert hasattr(gate_module, "verify_github_full_suite_evidence")
    runner = _github_mock_runner(merge_tree="b" * 40, commit_tree="c" * 40)
    code, msg = gate_module.verify_github_full_suite_evidence(
        commit_sha="a" * 40, merge_tree="b" * 40, runner=runner
    )
    assert code == 1
    assert "일치하지 않습니다" in msg
    assert not any(cmd and cmd[0] == "gh" for cmd in runner.commands)


def test_github_full_suite_evidence_rejects_lookup_failure_and_pending():
    import scripts.premerge_full_suite_gate as gate_module

    assert hasattr(gate_module, "verify_github_full_suite_evidence")
    commit = "a" * 40
    tree = "b" * 40

    failure_runner = _github_mock_runner(merge_head=commit, merge_tree=tree, list_rc=1)
    code, msg = gate_module.verify_github_full_suite_evidence(
        commit_sha=commit, merge_tree=tree, runner=failure_runner
    )
    assert code == 1
    assert "조회 실패" in msg

    pending_runner = _github_mock_runner(
        merge_head=commit,
        merge_tree=tree,
        runs=[
            {
                "databaseId": 7,
                "headSha": commit,
                "status": "in_progress",
                "conclusion": None,
            }
        ],
    )
    code2, msg2 = gate_module.verify_github_full_suite_evidence(
        commit_sha=commit, merge_tree=tree, runner=pending_runner
    )
    assert code2 == 1
    assert "진행 중" in msg2


def test_github_full_suite_evidence_rejects_partial_or_failed_jobs():
    import scripts.premerge_full_suite_gate as gate_module

    assert hasattr(gate_module, "verify_github_full_suite_evidence")
    commit = "a" * 40
    tree = "b" * 40
    jobs = _successful_jobs(gate_module)
    assert jobs

    missing_runner = _github_mock_runner(
        merge_head=commit,
        merge_tree=tree,
        run_view={
            "headSha": commit,
            "status": "completed",
            "conclusion": "success",
            "jobs": jobs[1:],
        },
    )
    code, msg = gate_module.verify_github_full_suite_evidence(
        commit_sha=commit, merge_tree=tree, runner=missing_runner
    )
    assert code == 1
    assert "필수 job 이 없습니다" in msg

    failed_jobs = [dict(job) for job in jobs]
    failed_jobs[0]["conclusion"] = "failure"
    failed_runner = _github_mock_runner(
        merge_head=commit,
        merge_tree=tree,
        run_view={
            "headSha": commit,
            "status": "completed",
            "conclusion": "failure",
            "jobs": failed_jobs,
        },
    )
    code2, msg2 = gate_module.verify_github_full_suite_evidence(
        commit_sha=commit, merge_tree=tree, runner=failed_runner
    )
    assert code2 == 1
    assert "성공" in msg2
