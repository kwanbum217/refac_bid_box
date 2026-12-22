"""전량 시험 8조각 CI 시험 워크플로의 배분·대조 회귀 시험.

새 스크립트와 워크플로가 기준 코드에 없으므로 새 심볼은 모두 시험 함수 안에서
불러오고, 파일 존재를 assert 로 먼저 확인해 기준 코드에서 단언 실패로 떨어지게 합니다.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CI_WORKFLOW_PATH = ROOT / ".github" / "workflows" / "ci.yml"
TRIAL_WORKFLOW_PATH = ROOT / ".github" / "workflows" / "full-suite-shards.yml"
WINDOWS_DAILY_WORKFLOW_PATH = ROOT / ".github" / "workflows" / "windows-daily.yml"
WEIGHTS_PATH = ROOT / "scripts" / "ci_shard_weights.json"


def _load_module():
    assert (ROOT / "scripts" / "ci_shard_tests.py").is_file(), (
        "scripts/ci_shard_tests.py 가 없습니다"
    )
    assert importlib.util.find_spec("scripts.ci_shard_tests") is not None
    return importlib.import_module("scripts.ci_shard_tests")


def _write_test_file(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def test_planned_shards_assign_every_test_file_exactly_once(tmp_path: Path) -> None:
    module = _load_module()
    tests_dir = tmp_path / "tests"
    _write_test_file(tests_dir / "test_a.py", "def test_a():\n    pass\n")
    _write_test_file(tests_dir / "test_b.py", "def test_b():\n    pass\n")
    _write_test_file(tests_dir / "test_c.py", "def test_c():\n    pass\n")
    _write_test_file(
        tests_dir / "test_mysql_integration_queries.py",
        "import pytest\n\n\n@pytest.mark.mysql_integration\ndef test_db():\n    pass\n",
    )
    _write_test_file(
        tests_dir / "e2e" / "test_e2e_one.py",
        "import pytest\n\n\n@pytest.mark.e2e\ndef test_browser():\n    pass\n",
    )
    retrain_body = "".join(f"def test_part_{index}():\n    pass\n\n" for index in range(5))
    _write_test_file(tests_dir / "test_retrain_pipeline_e2e.py", retrain_body)

    weights_path = tmp_path / "scripts" / "ci_shard_weights.json"
    weights_path.parent.mkdir(parents=True, exist_ok=True)
    weights_path.write_text(
        json.dumps(
            {
                "schema": 1,
                "unit": "seconds",
                "weights": {
                    "tests/test_a.py": 10,
                    "tests/test_b.py": 1,
                    "tests/test_mysql_integration_queries.py": 2,
                    "tests/e2e/test_e2e_one.py": 3,
                    "tests/test_retrain_pipeline_e2e.py": 20,
                },
            }
        ),
        encoding="utf-8",
    )

    plan = module.build_plan(root=tmp_path, weights_path=weights_path)

    assert plan["shard_ids"] == list(module.SHARD_IDS)
    assert len(plan["shard_ids"]) == 8
    assert set(plan["shards"]) == set(module.SHARD_IDS)
    assert plan["unknown_weight_files"] == ["tests/test_c.py"]
    assert plan["median_weight"] == 3.0

    non_split_targets: list[str] = []
    retrain_targets: list[str] = []
    for shard in plan["shards"].values():
        for target in shard["targets"]:
            if target.startswith("tests/test_retrain_pipeline_e2e.py::"):
                retrain_targets.append(target)
            else:
                non_split_targets.append(target)

    assert sorted(non_split_targets) == sorted(
        [
            "tests/test_a.py",
            "tests/test_b.py",
            "tests/test_c.py",
            "tests/test_mysql_integration_queries.py",
            "tests/e2e/test_e2e_one.py",
        ]
    )
    assert sorted(retrain_targets) == sorted(
        f"tests/test_retrain_pipeline_e2e.py::test_part_{index}" for index in range(5)
    )
    assert plan["shards"]["mysql"]["targets"] == ["tests/test_mysql_integration_queries.py"]
    assert plan["shards"]["e2e"]["targets"] == ["tests/e2e/test_e2e_one.py"]

    again = module.build_plan(root=tmp_path, weights_path=weights_path)
    assert again == plan


def test_real_repository_plan_covers_all_test_files_and_is_deterministic() -> None:
    module = _load_module()
    assert WEIGHTS_PATH.is_file(), "scripts/ci_shard_weights.json 가 없습니다"
    first = module.build_plan(root=ROOT)
    second = module.build_plan(root=ROOT)

    assert first == second
    assert first["shard_ids"] == list(module.SHARD_IDS)
    assert len(first["shard_ids"]) == 8
    for shard_id in module.SHARD_IDS:
        assert first["shards"][shard_id]["targets"], f"{shard_id} 조각이 비어 있습니다"

    discovered = module.discover_test_files(ROOT)
    assert discovered, "시험 파일을 찾지 못했습니다"
    split_files = set(module.SPLIT_TEST_FILES)
    assigned_non_split: list[str] = []
    split_node_ids: list[str] = []
    for shard in first["shards"].values():
        for target in shard["targets"]:
            if "::" in target:
                file_path = target.split("::", 1)[0]
                assert file_path in split_files
                split_node_ids.append(target)
            else:
                assigned_non_split.append(target)

    assert sorted(assigned_non_split) == sorted(
        path for path in discovered if path not in split_files
    )
    for split_file in split_files:
        expected_nodes = {
            f"{split_file}::{name}" for name in module.split_test_node_names(ROOT / split_file)
        }
        actual_nodes = {target for target in split_node_ids if target.startswith(f"{split_file}::")}
        assert actual_nodes == expected_nodes

    retrain_shards = {
        shard_id
        for shard_id, shard in first["shards"].items()
        if any(
            target.startswith("tests/test_retrain_pipeline_e2e.py::") for target in shard["targets"]
        )
    }
    assert len(retrain_shards) >= 2


def test_verify_passes_complete_results_and_summarizes_skips(tmp_path: Path) -> None:
    module = _load_module()
    collection_text = "\n".join(
        [
            "tests/test_a.py::test_one",
            "tests/test_a.py::test_two",
            "tests/test_mysql.py::test_db",
            "\x1b[32m3 tests collected\x1b[0m",
        ]
    )
    results_dir = tmp_path / "results"
    results_dir.mkdir()
    records_by_shard = {
        "unit-0": [
            {"nodeid": "tests/test_a.py::test_one", "outcome": "passed", "duration": 1.5},
            {
                "nodeid": "tests/test_a.py::test_two",
                "outcome": "skipped",
                "reason": "브라우저 없음",
                "duration": 0.1,
            },
        ],
        "mysql": [{"nodeid": "tests/test_mysql.py::test_db", "outcome": "passed", "duration": 2.0}],
    }
    for shard_id in module.SHARD_IDS:
        payload = {
            "schema": 1,
            "shard": shard_id,
            "complete": True,
            "tests": records_by_shard.get(shard_id, []),
            "file_durations": {"tests/test_a.py": 1.6} if shard_id == "unit-0" else {},
        }
        (results_dir / f"shard-result-{shard_id}.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )

    ok, errors, summary = module.verify_results(
        collection_text, results_dir, shard_ids=module.SHARD_IDS
    )

    assert ok is True
    assert errors == []
    assert "tests/test_a.py::test_two" in summary
    assert "브라우저 없음" in summary
    assert "건너뛴 시험" in summary


def test_verify_fails_when_result_file_missing_or_incomplete(tmp_path: Path) -> None:
    module = _load_module()
    collection_text = "tests/test_a.py::test_one\n"
    results_dir = tmp_path / "results"
    results_dir.mkdir()
    for shard_id in module.SHARD_IDS:
        (results_dir / f"shard-result-{shard_id}.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "shard": shard_id,
                    "complete": True,
                    "tests": (
                        [{"nodeid": "tests/test_a.py::test_one", "outcome": "passed"}]
                        if shard_id == "unit-0"
                        else []
                    ),
                    "file_durations": {},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    (results_dir / "shard-result-e2e.json").unlink()
    ok, errors, _summary = module.verify_results(
        collection_text, results_dir, shard_ids=module.SHARD_IDS
    )
    assert ok is False
    assert any("e2e" in error for error in errors)

    (results_dir / "shard-result-e2e.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "shard": "e2e",
                "complete": False,
                "tests": [],
                "file_durations": {},
            }
        ),
        encoding="utf-8",
    )
    ok, errors, _summary = module.verify_results(
        collection_text, results_dir, shard_ids=module.SHARD_IDS
    )
    assert ok is False
    assert any("완료되지 않" in error or "complete" in error for error in errors)


def test_verify_fails_on_missing_duplicate_or_extra_tests(tmp_path: Path) -> None:
    module = _load_module()
    collection_text = "tests/test_a.py::test_one\ntests/test_a.py::test_two\n"
    results_dir = tmp_path / "results"
    results_dir.mkdir()

    def write_results(unit0_tests, unit1_tests=None):
        for shard_id in module.SHARD_IDS:
            tests = []
            if shard_id == "unit-0":
                tests = unit0_tests
            elif shard_id == "unit-1" and unit1_tests is not None:
                tests = unit1_tests
            (results_dir / f"shard-result-{shard_id}.json").write_text(
                json.dumps(
                    {
                        "schema": 1,
                        "shard": shard_id,
                        "complete": True,
                        "tests": tests,
                        "file_durations": {},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

    passed_one = [
        {"nodeid": "tests/test_a.py::test_one", "outcome": "passed"},
        {"nodeid": "tests/test_a.py::test_two", "outcome": "passed"},
    ]
    write_results(passed_one)
    ok, errors, _summary = module.verify_results(
        collection_text, results_dir, shard_ids=module.SHARD_IDS
    )
    assert ok is True
    assert errors == []

    write_results(passed_one[:1])
    ok, errors, _summary = module.verify_results(
        collection_text, results_dir, shard_ids=module.SHARD_IDS
    )
    assert ok is False
    assert any("빠진" in error for error in errors)

    write_results(passed_one, [{"nodeid": "tests/test_a.py::test_two", "outcome": "passed"}])
    ok, errors, _summary = module.verify_results(
        collection_text, results_dir, shard_ids=module.SHARD_IDS
    )
    assert ok is False
    assert any("중복" in error for error in errors)

    write_results([*passed_one, {"nodeid": "tests/test_a.py::test_extra", "outcome": "passed"}])
    ok, errors, _summary = module.verify_results(
        collection_text, results_dir, shard_ids=module.SHARD_IDS
    )
    assert ok is False
    assert any("예상하지" in error for error in errors)


def test_result_plugin_records_outcomes_and_file_durations(tmp_path: Path) -> None:
    module = _load_module()
    assert hasattr(module, "pytest_runtest_logreport")
    sample = tmp_path / "test_plugin_smoke.py"
    sample.write_text(
        "import pytest\n\n\n"
        "def test_passes():\n    assert True\n\n\n"
        "def test_skips():\n    pytest.skip('환경 없음')\n",
        encoding="utf-8",
    )
    result_path = tmp_path / "result.json"
    env = os.environ.copy()
    env["CI_SHARD_RESULT_PATH"] = str(result_path)
    env["CI_SHARD_ID"] = "unit-0"
    env["PYTHONPATH"] = str(ROOT)
    completed = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-m",
            "pytest",
            str(sample),
            "-q",
            "-n",
            "0",
            "-p",
            "scripts.ci_shard_tests",
            "-p",
            "no:cacheprovider",
            "--rootdir",
            str(tmp_path),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert result_path.is_file()
    payload = json.loads(result_path.read_text(encoding="utf-8"))
    assert payload["shard"] == "unit-0"
    assert payload["complete"] is True
    outcomes = {item["nodeid"].split("::")[-1]: item for item in payload["tests"]}
    assert outcomes["test_passes"]["outcome"] == "passed"
    assert outcomes["test_skips"]["outcome"] == "skipped"
    assert "환경 없음" in outcomes["test_skips"]["reason"]
    assert any("test_plugin_smoke.py" in path for path in payload["file_durations"])


def test_workflow_contract_is_branch_limited_read_only_and_pinned() -> None:
    module = _load_module()
    assert hasattr(module, "CROSS_PLATFORM_SHARD_IDS"), "공식 CI 조각 목록이 없습니다"
    assert CI_WORKFLOW_PATH.is_file(), ".github/workflows/ci.yml 이 없습니다"
    assert not TRIAL_WORKFLOW_PATH.exists(), "시험용 full-suite-shards.yml 은 지워야 합니다"
    text = CI_WORKFLOW_PATH.read_text(encoding="utf-8")

    import yaml

    workflow = yaml.safe_load(text)
    assert workflow["permissions"] == {"contents": "read"}
    assert "secrets." not in text
    assert "continue-on-error" not in text
    concurrency = workflow["concurrency"]
    assert concurrency["group"] == "ci-${{ github.workflow }}-${{ github.ref }}"
    assert concurrency["cancel-in-progress"] == "${{ github.ref != 'refs/heads/main' }}"

    jobs = workflow["jobs"]
    assert "cross-platform-test-shards" in jobs
    shards_job = jobs["cross-platform-test-shards"]
    matrix = shards_job["strategy"]["matrix"]
    assert set(matrix["os"]) == {"ubuntu-latest"}
    assert matrix["python-version"] == ["3.11"]
    assert list(matrix["shard"]) == list(module.CROSS_PLATFORM_SHARD_IDS)
    assert "cross-platform-test-verify" in jobs
    verify_job = jobs["cross-platform-test-verify"]
    assert verify_job["needs"] == "cross-platform-test-shards"
    verify_text = yaml.safe_dump(verify_job, allow_unicode=True)
    for shard_id in module.CROSS_PLATFORM_SHARD_IDS:
        assert shard_id in verify_text
    assert "scripts/ci_shard_tests.py verify" in verify_text
    assert "coverage report --fail-under=80" in verify_text
    assert "if: always()" in text
    assert "--cov-fail-under=80" in text

    allowed_actions = {
        "actions/checkout": "fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09",
        "actions/setup-python": "a26af69be951a213d495a4c3e4e4022e16d87065",
        "actions/setup-node": "49933ea5288caeca8642d1e84afbd3f7d6820020",
        "actions/cache": "0057852bfaa89a56745cba8c7296529d2fc39830",
        "astral-sh/setup-uv": "caf0cab7a618c569241d31dcd442f54681755d39",
        "aquasecurity/trivy-action": "ed142fd0673e97e23eac54620cfb913e5ce36c25",
        "actions/upload-artifact": "ea165f8d65b6e75b540449e92b4886f43607fa02",
        "actions/download-artifact": "d3f86a106a0bac45b974a628896c90dbdf5c8093",
    }
    seen: set[str] = set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line.startswith("- uses:") and not line.startswith("uses:"):
            continue
        ref = line.split("uses:", 1)[1].strip()
        action, _, sha = ref.partition("@")
        assert action in allowed_actions, f"허용되지 않은 action: {action}"
        assert sha.split()[0] == allowed_actions[action], f"고정 해시 불일치: {ref}"
        seen.add(action)
    assert "actions/download-artifact" in seen
    assert "actions/upload-artifact" in seen


def test_windows_daily_workflow_is_schedule_only_and_keeps_verification() -> None:
    module = _load_module()
    assert hasattr(module, "CROSS_PLATFORM_SHARD_IDS"), "공식 CI 조각 목록이 없습니다"
    assert WINDOWS_DAILY_WORKFLOW_PATH.is_file(), ".github/workflows/windows-daily.yml 이 없습니다"
    text = WINDOWS_DAILY_WORKFLOW_PATH.read_text(encoding="utf-8")

    import yaml

    workflow = yaml.safe_load(text)
    trigger = workflow.get("on") or workflow.get(True)
    assert set(trigger) == {"schedule", "workflow_dispatch"}, (
        "Windows 하루 1회 시험은 schedule 과 workflow_dispatch 로만 돌아야 합니다"
    )
    assert "push" not in trigger
    assert "pull_request" not in trigger
    assert trigger["schedule"], "schedule 트리거가 필요합니다"
    assert workflow["permissions"] == {"contents": "read"}
    assert "secrets." not in text
    assert "continue-on-error" not in text, "Windows 일일 시험 실패를 무시하지 않습니다"

    jobs = workflow["jobs"]
    assert "windows-test-shards" in jobs
    shards_job = jobs["windows-test-shards"]
    assert shards_job["runs-on"] == "windows-latest"
    matrix = shards_job["strategy"]["matrix"]
    assert list(matrix["shard"]) == list(module.CROSS_PLATFORM_SHARD_IDS)
    assert matrix["python-version"] == ["3.11"]
    shard_text = yaml.safe_dump(shards_job, allow_unicode=True)
    assert "scripts/ci_shard_tests.py plan --suite cross-platform" in shard_text
    assert "-p scripts.ci_shard_tests" in shard_text
    assert "--cov=src" in shard_text

    assert "windows-test-verify" in jobs
    verify_job = jobs["windows-test-verify"]
    assert verify_job["needs"] == "windows-test-shards"
    assert verify_job["if"] == "always()"
    assert verify_job["runs-on"] == "windows-latest"
    verify_text = yaml.safe_dump(verify_job, allow_unicode=True)
    assert "scripts/ci_shard_tests.py verify" in verify_text
    assert "coverage report --fail-under=80" in verify_text
    for shard_id in module.CROSS_PLATFORM_SHARD_IDS:
        assert shard_id in verify_text

    allowed_actions = {
        "actions/checkout": "fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09",
        "actions/setup-python": "a26af69be951a213d495a4c3e4e4022e16d87065",
        "astral-sh/setup-uv": "caf0cab7a618c569241d31dcd442f54681755d39",
        "actions/upload-artifact": "ea165f8d65b6e75b540449e92b4886f43607fa02",
        "actions/download-artifact": "d3f86a106a0bac45b974a628896c90dbdf5c8093",
    }
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line.startswith("- uses:") and not line.startswith("uses:"):
            continue
        ref = line.split("uses:", 1)[1].strip()
        action, _, sha = ref.partition("@")
        assert action in allowed_actions, f"허용되지 않은 action: {action}"
        assert sha.split()[0] == allowed_actions[action], f"고정 해시 불일치: {ref}"


def test_plan_output_and_summary_file_are_lf_bytes_even_with_windows_translation(
    tmp_path: Path, monkeypatch
) -> None:
    import builtins
    import io

    module = _load_module()
    shard_ids = list(module.CROSS_PLATFORM_SHARD_IDS)
    plan = module.build_plan(root=ROOT, suite="cross-platform")
    output_shard = shard_ids[0]
    output_path = tmp_path / "shard-targets.txt"
    summary_path = tmp_path / "shard-summary.md"

    collection_path = tmp_path / "collected.txt"
    collection = "tests/test_a.py::test_one\n"
    collection_path.write_text(collection, encoding="utf-8")
    results_dir = tmp_path / "results"
    results_dir.mkdir()
    for index, shard_id in enumerate(shard_ids):
        tests = [{"nodeid": "tests/test_a.py::test_one", "outcome": "passed"}] if index == 0 else []
        payload = {
            "shard": shard_id,
            "complete": True,
            "tests": tests,
            "file_durations": {},
        }
        (results_dir / f"shard-result-{shard_id}.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )

    real_open = io.open

    def windows_like_open(path, mode="r", buffering=-1, encoding=None, errors=None, newline=None):
        if "w" in mode and newline is None and Path(path) in {output_path, summary_path}:
            newline = "\r\n"
        return real_open(path, mode, buffering, encoding, errors, newline)

    monkeypatch.setattr(io, "open", windows_like_open)
    monkeypatch.setattr(builtins, "open", windows_like_open)

    plan_code = module.main(
        [
            "plan",
            "--suite",
            "cross-platform",
            "--shard",
            output_shard,
            "--output",
            str(output_path),
        ]
    )
    verify_code = module.main(
        [
            "verify",
            "--collection-file",
            str(collection_path),
            "--results-dir",
            str(results_dir),
            "--shard-ids",
            *shard_ids,
            "--summary-file",
            str(summary_path),
        ]
    )
    monkeypatch.undo()

    assert plan_code == 0
    assert verify_code == 0
    targets = plan["shards"][output_shard]["targets"]
    assert targets
    expected = ("\n".join(targets) + "\n").encode("utf-8")
    assert output_path.read_bytes() == expected
    assert b"\r" not in output_path.read_bytes()
    summary_bytes = summary_path.read_bytes()
    assert summary_bytes
    assert b"\r" not in summary_bytes


def test_split_node_weights_file_is_dict_and_consumed_by_plan() -> None:
    module = _load_module()
    assert WEIGHTS_PATH.is_file(), "scripts/ci_shard_weights.json 가 없습니다"
    data = json.loads(WEIGHTS_PATH.read_text(encoding="utf-8"))
    split_nodes = data.get("split_nodes")
    assert isinstance(split_nodes, dict), (
        "split_nodes 는 시험 노드 ID 를 키로 하는 딕셔너리여야 합니다"
    )
    assert split_nodes
    loaded = module.load_split_node_weights(WEIGHTS_PATH)
    assert loaded == {key.replace("\\", "/"): float(value) for key, value in split_nodes.items()}
    expected_nodes = {
        f"{split_file}::{name}"
        for split_file in module.SPLIT_TEST_FILES
        for name in module.split_test_node_names(ROOT / split_file)
    }
    assert expected_nodes
    missing = expected_nodes - set(loaded)
    assert not missing, f"split_nodes 에 없어 균등 분할로 대체되는 시험 노드: {sorted(missing)}"


def test_cross_platform_suite_plan_excludes_e2e_and_covers_every_other_file() -> None:
    module = _load_module()
    assert hasattr(module, "CROSS_PLATFORM_SHARD_IDS"), "공식 CI 조각 목록이 없습니다"
    plan = module.build_plan(root=ROOT, suite="cross-platform")
    assert plan["shard_ids"] == list(module.CROSS_PLATFORM_SHARD_IDS)
    assert plan["excluded_categories"] == ["e2e"]
    assert "e2e" not in plan["shards"]

    assigned: dict[str, set[str]] = {}
    node_targets: list[str] = []
    for shard_id, shard in plan["shards"].items():
        for target in shard["targets"]:
            node_targets.append(target)
            rel = target.split("::", 1)[0]
            assigned.setdefault(rel, set()).add(shard_id)
    all_files = module.discover_test_files(ROOT)
    expected = [rel for rel in all_files if not rel.startswith("tests/e2e/")]
    excluded = [rel for rel in all_files if rel.startswith("tests/e2e/")]
    split_files = {"tests/test_retrain_pipeline_e2e.py"}
    assert expected
    assert len(node_targets) == len(set(node_targets))
    for rel in expected:
        shards = assigned.get(rel, set())
        if rel in split_files:
            assert len(shards) >= 1
        else:
            assert len(shards) == 1, f"{rel} 이 한 조각에만 배정되지 않았습니다: {shards}"
    assert all(rel not in assigned for rel in excluded)
    for orca_windows_file in (
        "tests/test_orca_merge_chain.py",
        "tests/test_merge_chain_merge_tree_suite_20261221.py",
        "tests/test_orca_auto_merge_20261221.py",
        "tests/test_orca_process_tree_20261222.py",
        "tests/test_full_suite_parallel_20261221.py",
    ):
        assert orca_windows_file in assigned, f"{orca_windows_file} 이 조각 계획에 없습니다"


def test_verify_matches_korean_parametrized_ids_with_backslashes(tmp_path: Path) -> None:
    module = _load_module()
    assert hasattr(module, "normalize_node_id")
    collection_text = "\n".join(
        [
            r"tests/test_korean_params.py::test_case[매개변수\ucda9]",
            r"tests/test_korean_params.py::test_case[충전\ud6c4]",
            "tests\\test_korean_params.py::test_plain[가나다]",
            "3 tests collected",
        ]
    )
    results_dir = tmp_path / "results"
    results_dir.mkdir()
    for shard_id in module.SHARD_IDS:
        tests = []
        if shard_id == "unit-0":
            tests = [
                {
                    "nodeid": r"tests/test_korean_params.py::test_case[매개변수\ucda9]",
                    "outcome": "passed",
                },
                {
                    "nodeid": r"tests/test_korean_params.py::test_case[충전\ud6c4]",
                    "outcome": "passed",
                },
                {
                    "nodeid": r"tests/test_korean_params.py::test_plain[가나다]",
                    "outcome": "passed",
                },
            ]
        (results_dir / f"shard-result-{shard_id}.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "shard": shard_id,
                    "complete": True,
                    "tests": tests,
                    "file_durations": {},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    ok, errors, _summary = module.verify_results(
        collection_text, results_dir, shard_ids=module.SHARD_IDS
    )
    assert ok is True
    assert errors == []
    assert (
        module.normalize_node_id(r"tests\test_korean_params.py::test_case[매개변수\ucda9]")
        == r"tests/test_korean_params.py::test_case[매개변수\ucda9]"
    )


def test_verify_treats_param_backslash_and_slash_as_different(tmp_path: Path) -> None:
    module = _load_module()
    collection_text = r"tests/test_korean_params.py::test_case[매개변수\ucda9]" + "\n"
    results_dir = tmp_path / "results"
    results_dir.mkdir()
    for shard_id in module.SHARD_IDS:
        tests = []
        if shard_id == "unit-0":
            tests = [
                {
                    "nodeid": r"tests/test_korean_params.py::test_case[매개변수/ucda9]",
                    "outcome": "passed",
                }
            ]
        (results_dir / f"shard-result-{shard_id}.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "shard": shard_id,
                    "complete": True,
                    "tests": tests,
                    "file_durations": {},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    ok, errors, _summary = module.verify_results(
        collection_text, results_dir, shard_ids=module.SHARD_IDS
    )
    assert ok is False
    assert any("빠진" in error for error in errors)
    assert any("예상하지" in error for error in errors)


def test_mysql_shard_only_contains_files_verified_with_mysql_test_url() -> None:
    module = _load_module()
    assert hasattr(module, "MYSQL_SHARD_FILES")
    plan = module.build_plan(root=ROOT)
    mysql_targets = plan["shards"]["mysql"]["targets"]
    assert mysql_targets == sorted(module.MYSQL_SHARD_FILES)
    assert "tests/test_rag_parallel_aggregates.py" not in module.MYSQL_SHARD_FILES
    assert "tests/test_rag_parallel_aggregates.py" not in mysql_targets
    unit_targets = [
        target
        for shard_id in module.SHARD_IDS
        if shard_id not in {module.MYSQL_SHARD_ID, module.E2E_SHARD_ID}
        for target in plan["shards"][shard_id]["targets"]
    ]
    assert "tests/test_rag_parallel_aggregates.py" in unit_targets
    for rel_path in module.MYSQL_SHARD_FILES:
        assert (ROOT / rel_path).is_file()
        assert module.classify_test_file(ROOT, rel_path) == "mysql"


def test_unlisted_mysql_marked_file_is_assigned_to_unit_shard(tmp_path: Path) -> None:
    module = _load_module()
    _write_test_file(
        tmp_path / "tests" / "test_new_mysql_marker.py",
        "import pytest\n\n\n@pytest.mark.mysql_integration\ndef test_db():\n    pass\n",
    )
    _write_test_file(
        tmp_path / "tests" / "test_mysql_integration_queries.py",
        "import pytest\n\n\n@pytest.mark.mysql_integration\ndef test_db():\n    pass\n",
    )
    weights_path = tmp_path / "weights.json"
    weights_path.write_text(
        json.dumps(
            {
                "weights": {
                    "tests/test_new_mysql_marker.py": 1,
                    "tests/test_mysql_integration_queries.py": 1,
                }
            }
        ),
        encoding="utf-8",
    )
    plan = module.build_plan(root=tmp_path, weights_path=weights_path)
    assert plan["shards"]["mysql"]["targets"] == ["tests/test_mysql_integration_queries.py"]
    unit_targets = [
        target
        for shard_id in module.SHARD_IDS
        if shard_id not in {module.MYSQL_SHARD_ID, module.E2E_SHARD_ID}
        for target in plan["shards"][shard_id]["targets"]
    ]
    assert "tests/test_new_mysql_marker.py" in unit_targets


def test_verify_summary_lists_skipped_rag_mysql_test_with_reason(tmp_path: Path) -> None:
    module = _load_module()
    node_id = (
        "tests/test_rag_parallel_aggregates.py::test_mysql_parallel_equals_sequential[filters0]"
    )
    collection_text = node_id + "\n"
    results_dir = tmp_path / "results"
    results_dir.mkdir()
    for shard_id in module.SHARD_IDS:
        tests = []
        if shard_id == "unit-0":
            tests = [
                {
                    "nodeid": node_id,
                    "outcome": "skipped",
                    "reason": "MYSQL_TEST_URL 이 없거나 MySQL 에 연결할 수 없습니다",
                }
            ]
        (results_dir / f"shard-result-{shard_id}.json").write_text(
            json.dumps(
                {
                    "schema": 1,
                    "shard": shard_id,
                    "complete": True,
                    "tests": tests,
                    "file_durations": {},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    ok, errors, summary = module.verify_results(
        collection_text, results_dir, shard_ids=module.SHARD_IDS
    )
    assert ok is True
    assert errors == []
    assert node_id in summary
    assert "MYSQL_TEST_URL" in summary
