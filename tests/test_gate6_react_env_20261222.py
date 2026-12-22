"""게이트 6 React E2E skip/pass 전환 허용 회귀 시험(2026-12-22).

새 심볼은 시험 함수 안에서 import 해 기준 코드에서 수집 오류가 아니라
단언 실패로 떨어지게 합니다.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

FULL_CMD = "uv run pytest tests/ -q -m 'not data_assets'"


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    git_bin = shutil.which("git") or "git"
    return subprocess.run(  # noqa: S603 - 고정 git 인자 목록입니다
        [git_bin, *args],
        cwd=str(repo),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )


REACT_CONFTEST = """import pytest


@pytest.fixture
def react_spa_url():
    return "/spa"
"""

REACT_TESTS = """def test_initial_dashboard(react_spa_url):
    assert react_spa_url == "/spa"


def test_category_filter(react_spa_url):
    assert react_spa_url == "/spa"
"""


def _make_repo(
    tmp_path: Path, *, with_react_tests: bool = True
) -> tuple[Path, str, str, list[str]]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / ".gitignore").write_text(".cache/\n.env\ntasks/\n", encoding="utf-8")
    (repo / "app.txt").write_text("v1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: 초기 커밋")

    _git(repo, "checkout", "-b", "feature/react-env")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("def run():\n    return True\n", encoding="utf-8")
    changed = ["src/app.py"]
    if with_react_tests:
        (repo / "tests" / "e2e").mkdir(parents=True)
        (repo / "tests" / "e2e" / "conftest.py").write_text(REACT_CONFTEST, encoding="utf-8")
        (repo / "tests" / "e2e" / "test_react_spa.py").write_text(REACT_TESTS, encoding="utf-8")
        changed.extend(["tests/e2e/conftest.py", "tests/e2e/test_react_spa.py"])
    else:
        (repo / "tests").mkdir()
        (repo / "tests" / "test_app.py").write_text(
            "def test_run():\n    assert True\n", encoding="utf-8"
        )
        changed.append("tests/test_app.py")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feat: 기능 추가")
    commit = _git(repo, "rev-parse", "HEAD").stdout.strip()
    return repo, "feature/react-env", commit, changed


def _write_capsule_and_report(
    base_dir: Path,
    repo: Path,
    branch: str,
    commit: str,
    changed_files: list[str],
    *,
    passed: int = 8,
    failed: int = 0,
    skipped: int = 2,
) -> tuple[Path, Path]:
    del repo
    capsule_path = base_dir / "capsule.yaml"
    capsule_path.write_text(
        "\n".join(
            [
                "schema: ORCA_TASK_CAPSULE_V2",
                "version: '2.1.0'",
                "task_id: task_react_env",
                "report_path: report.json",
                "allowed_read_files:",
                "  - 'app.txt'",
                "allowed_write_files:",
                *[f"  - '{path}'" for path in changed_files],
                "verification_commands:",
                f"  - '{FULL_CMD}'",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    report_path = base_dir / "report.json"
    result_text = f"{passed} passed, {skipped} skipped in 0.10s"
    if failed:
        result_text = f"{passed} passed, {failed} failed, {skipped} skipped in 0.10s"
    report_path.write_text(
        json.dumps(
            {
                "schema": "ORCA_WORKER_DONE_V2",
                "version": "2.1.0",
                "task_id": "task_react_env",
                "status": "succeeded",
                "branch": branch,
                "commit": commit,
                "commit_count": 1,
                "changed_files": changed_files,
                "read_files": ["app.txt"],
                "verification": [
                    {
                        "command": FULL_CMD,
                        "result": result_text,
                        "exit_code": 0,
                        "passed": passed,
                        "failed": failed,
                        "skipped": skipped,
                    }
                ],
                "verdict": "candidate",
                "blocking_issues": [],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return capsule_path, report_path


def _patch_contract_pytest_output(monkeypatch: pytest.MonkeyPatch, pytest_stdout: str) -> None:
    from scripts import orca_contract
    from scripts.orca_process_tree import ProcessTreeResult

    def fake_run_tree(argv, cwd=None, timeout=None, env=None, grace_seconds=0.0):
        cmd_list = [str(part) for part in argv]
        assert any("pytest" in part for part in cmd_list)
        return ProcessTreeResult(returncode=0, stdout=pytest_stdout, stderr="", timed_out=False)

    monkeypatch.setattr(orca_contract, "run_process_tree", fake_run_tree)


def test_gate6_allows_react_spa_skip_pass_transition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from scripts import orca_level1_gate as gate

    repo, branch, commit, changed = _make_repo(tmp_path, with_react_tests=True)
    capsule, report = _write_capsule_and_report(tmp_path, repo, branch, commit, changed)
    _patch_contract_pytest_output(monkeypatch, "10 passed in 0.10s\n")

    result = gate.run_gate6_worker_done(
        report_path=report,
        capsule_path=capsule,
        repo_path=repo,
        base="main",
        branch=branch,
    )
    assert result.status == "pass", result.details
    assert any("react_spa_url" in line for line in result.details), result.details
    detail = result.raw_data["verification_details"][0]
    assert detail["status"] == "pass"
    transition = detail["react_spa_transition"]
    assert transition["allowed"] is True
    assert transition["direction"] == "skip->pass"
    assert transition["nodes"] == [
        "tests/e2e/test_react_spa.py::test_initial_dashboard",
        "tests/e2e/test_react_spa.py::test_category_filter",
    ]


def test_gate6_rejects_count_mismatch_exceeding_react_nodes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from scripts import orca_level1_gate as gate

    repo, branch, commit, changed = _make_repo(tmp_path, with_react_tests=True)
    capsule, report = _write_capsule_and_report(tmp_path, repo, branch, commit, changed)
    _patch_contract_pytest_output(monkeypatch, "11 passed in 0.10s\n")

    result = gate.run_gate6_worker_done(
        report_path=report,
        capsule_path=capsule,
        repo_path=repo,
        base="main",
        branch=branch,
    )
    assert result.status == "fail"
    assert any("건수 불일치" in line for line in result.details), result.details
    assert not any("react_spa_url" in line for line in result.details), result.details


def test_gate6_rejects_total_sum_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from scripts import orca_level1_gate as gate

    repo, branch, commit, changed = _make_repo(tmp_path, with_react_tests=True)
    capsule, report = _write_capsule_and_report(tmp_path, repo, branch, commit, changed)
    _patch_contract_pytest_output(monkeypatch, "9 passed in 0.10s\n")

    result = gate.run_gate6_worker_done(
        report_path=report,
        capsule_path=capsule,
        repo_path=repo,
        base="main",
        branch=branch,
    )
    assert result.status == "fail"
    assert any("건수 불일치" in line for line in result.details), result.details


def test_gate6_rejects_when_react_nodes_cannot_be_identified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from scripts import orca_level1_gate as gate

    repo, branch, commit, changed = _make_repo(tmp_path, with_react_tests=False)
    capsule, report = _write_capsule_and_report(tmp_path, repo, branch, commit, changed)
    _patch_contract_pytest_output(monkeypatch, "10 passed in 0.10s\n")

    result = gate.run_gate6_worker_done(
        report_path=report,
        capsule_path=capsule,
        repo_path=repo,
        base="main",
        branch=branch,
    )
    assert result.status == "fail"
    assert any("건수 불일치" in line for line in result.details), result.details


def test_gate6_rejects_when_react_nodes_do_not_pass_now(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from scripts import orca_level1_gate as gate

    repo, branch, commit, changed = _make_repo(tmp_path, with_react_tests=True)
    capsule, report = _write_capsule_and_report(tmp_path, repo, branch, commit, changed)
    _patch_contract_pytest_output(monkeypatch, "10 passed in 0.10s\n")

    def fake_nodes(repo_path: Path, nodes: list[str]) -> dict[str, str]:
        return dict.fromkeys(nodes, "FAILED")

    monkeypatch.setattr(gate, "_run_react_spa_nodes", fake_nodes)
    result = gate.run_gate6_worker_done(
        report_path=report,
        capsule_path=capsule,
        repo_path=repo,
        base="main",
        branch=branch,
    )
    assert result.status == "fail"
    assert any("건수 불일치" in line for line in result.details), result.details


def test_run_react_spa_nodes_reports_every_real_repo_node():
    from scripts import orca_level1_gate as gate

    repo = Path(__file__).resolve().parent.parent
    nodes = gate._react_spa_test_node_ids(repo)
    assert nodes is not None
    assert len(nodes) == 5
    outcomes = gate._run_react_spa_nodes(repo, nodes)
    assert outcomes is not None
    assert set(outcomes) == set(nodes)
    assert all(status in {"PASSED", "SKIPPED"} for status in outcomes.values())
