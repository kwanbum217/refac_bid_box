"""게이트 6 전량 시험 재사용 회귀 시험(2026-12-21).

새 심볼은 시험 함수 안에서 import 해 기준 코드에서 수집 오류가 아니라
단언 실패로 떨어지게 합니다.
"""

from __future__ import annotations

import datetime
import inspect
import json
import os
import subprocess
import types
from pathlib import Path

import pytest

FULL_CMD = "uv run pytest tests/ -q -m 'not data_assets'"
UTC = datetime.UTC


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    return subprocess.run(  # noqa: S603 - 고정 git 인자 목록입니다
        ["git", *args],  # noqa: S607
        cwd=str(repo),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )


def _make_repo(tmp_path: Path, files: dict[str, str] | None = None) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    payload = {".gitignore": ".cache/\n.env\ntasks/\n", "app.txt": "v1\n"}
    if files:
        payload.update(files)
    for rel, content in payload.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: 초기 커밋")
    return repo


def _tree(repo: Path) -> str:
    return _git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()


def _write_record(
    repo: Path,
    *,
    tree: str,
    command: str = FULL_CMD,
    summary: str = "10 passed in 0.10s",
    passed: int = 10,
) -> Path:
    from scripts import orca_run_verification as vr

    vr.record_command_result(
        repo,
        tree=tree,
        command=command,
        exit_code=0,
        worktree_clean=True,
        executed_at=datetime.datetime.now(UTC).isoformat(),
        summary=summary,
        passed=passed,
        failed=0,
        skipped=0,
    )
    return repo / ".cache" / "verification_records" / f"{tree}.json"


def _patch_subprocess_for_contract(
    monkeypatch: pytest.MonkeyPatch,
    *,
    pytest_stdout: str = "10 passed in 0.10s",
    fail_on_pytest: bool = False,
) -> list[list[str]]:
    """orca_contract 의 subprocess.run 을 가로채 pytest 호출을 기록합니다."""
    from scripts import orca_contract

    real_run = subprocess.run
    pytest_calls: list[list[str]] = []

    def fake_run(argv, *args, **kwargs):
        cmd_list = [str(part) for part in argv] if isinstance(argv, (list, tuple)) else [str(argv)]
        if any("pytest" in part for part in cmd_list):
            pytest_calls.append(cmd_list)
            if fail_on_pytest:
                raise AssertionError("재사용 가능한 기록이 있는데 전량 시험을 다시 실행했습니다")
            return types.SimpleNamespace(returncode=0, stdout=pytest_stdout, stderr="")
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(orca_contract.subprocess, "run", fake_run)
    return pytest_calls


def _write_capsule_and_report(
    base_dir: Path,
    repo: Path,
    branch: str,
    commit: str,
    changed_files: list[str],
) -> tuple[Path, Path]:
    capsule_path = base_dir / "capsule.yaml"
    capsule_path.write_text(
        "\n".join(
            [
                "schema: ORCA_TASK_CAPSULE_V2",
                "version: '2.1.0'",
                "task_id: task_reuse6",
                "report_path: report.json",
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
    report_path.write_text(
        json.dumps(
            {
                "schema": "ORCA_WORKER_DONE_V2",
                "version": "2.1.0",
                "task_id": "task_reuse6",
                "status": "succeeded",
                "branch": branch,
                "commit": commit,
                "commit_count": 1,
                "changed_files": changed_files,
                "read_files": ["app.txt"],
                "verification": [{"command": FULL_CMD, "result": "10 passed in 0.10s"}],
                "verdict": "candidate",
                "blocking_issues": [],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return capsule_path, report_path


def _make_feature_repo(tmp_path: Path) -> tuple[Path, str, str, list[str]]:
    repo = _make_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature/reuse6")
    changed = ["src/app.py", "tests/test_app.py"]
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("def run():\n    return True\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_app.py").write_text(
        "def test_run():\n    assert True\n", encoding="utf-8"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feat: 기능 추가")
    commit = _git(repo, "rev-parse", "HEAD").stdout.strip()
    return repo, "feature/reuse6", commit, changed


def test_gate6_reuses_full_suite_record_without_executing_pytest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from scripts.orca_contract import verify_verification_truth

    repo = _make_repo(tmp_path)
    tree = _tree(repo)
    _write_record(repo, tree=tree)
    pytest_calls = _patch_subprocess_for_contract(monkeypatch, fail_on_pytest=True)

    ok, violations, details = verify_verification_truth(
        repo=repo,
        verification=[{"command": FULL_CMD, "result": "10 passed in 0.10s"}],
    )
    assert ok is True, violations
    assert pytest_calls == []
    detail = details[0]
    assert detail["status"] == "pass"
    assert detail.get("reused") is True
    assert detail.get("reused_at")
    assert detail.get("reused_tree") == tree


def test_gate6_worker_done_passes_with_reused_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from scripts import orca_level1_gate as gate

    repo, branch, commit, changed = _make_feature_repo(tmp_path)
    capsule, report = _write_capsule_and_report(tmp_path, repo, branch, commit, changed)
    _write_record(repo, tree=_tree(repo))
    pytest_calls = _patch_subprocess_for_contract(monkeypatch, fail_on_pytest=True)

    assert "no_reuse" in inspect.signature(gate.run_gate6_worker_done).parameters
    result = gate.run_gate6_worker_done(
        report_path=report,
        capsule_path=capsule,
        repo_path=repo,
        base="main",
        branch=branch,
    )
    assert result.status == "pass", result.details
    assert pytest_calls == []


def test_gate6_no_reuse_forces_real_execution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from scripts import orca_level1_gate as gate

    repo, branch, commit, changed = _make_feature_repo(tmp_path)
    capsule, report = _write_capsule_and_report(tmp_path, repo, branch, commit, changed)
    _write_record(repo, tree=_tree(repo))
    pytest_calls = _patch_subprocess_for_contract(monkeypatch, pytest_stdout="10 passed in 0.10s")

    result = gate.run_gate6_worker_done(
        report_path=report,
        capsule_path=capsule,
        repo_path=repo,
        base="main",
        branch=branch,
        no_reuse=True,
    )
    assert result.status == "pass", result.details
    assert len(pytest_calls) == 1


def test_gate6_reuse_rejected_after_ignored_input_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from scripts import orca_contract as contract

    repo = _make_repo(tmp_path)
    (repo / "tasks").mkdir()
    (repo / "tasks" / "notes.md").write_text("v1\n", encoding="utf-8")
    tree = _tree(repo)
    _write_record(repo, tree=tree)
    (repo / "tasks" / "notes.md").write_text("v2\n", encoding="utf-8")
    pytest_calls = _patch_subprocess_for_contract(monkeypatch, pytest_stdout="10 passed in 0.10s")

    ok, violations, details = contract.verify_verification_truth(
        repo=repo,
        verification=[{"command": FULL_CMD, "result": "10 passed in 0.10s"}],
    )
    assert ok is True, violations
    assert len(pytest_calls) == 1
    assert details[0].get("reused") is not True


def test_gate6_ignores_worktree_local_record_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from scripts import orca_contract as contract
    from scripts import orca_run_verification as vr

    main = _make_repo(tmp_path)
    tree = _tree(main)
    record_path = _write_record(main, tree=tree)
    linked = tmp_path / "linked"
    _git(main, "worktree", "add", "--detach", str(linked), "HEAD")
    local_records = linked / ".cache" / "verification_records"
    local_records.mkdir(parents=True)
    (local_records / f"{tree}.json").write_text(
        record_path.read_text(encoding="utf-8"), encoding="utf-8"
    )
    record_path.unlink()
    assert vr.find_reusable_record(linked, tree=tree, command=FULL_CMD) is None
    pytest_calls = _patch_subprocess_for_contract(monkeypatch, pytest_stdout="10 passed in 0.10s")

    ok, violations, details = contract.verify_verification_truth(
        repo=linked,
        verification=[{"command": FULL_CMD, "result": "10 passed in 0.10s"}],
    )
    assert ok is True, violations
    assert len(pytest_calls) == 1
    assert details[0].get("reused") is not True


def test_merge_chain_records_step_timings_and_reuse_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from scripts import orca_merge_chain as chain

    repo = _make_repo(tmp_path)
    wt = tmp_path / "wt"
    _git(repo, "worktree", "add", "-b", "feat/timed", str(wt), "main")
    (wt / "feature.txt").write_text("change\n", encoding="utf-8")
    _git(wt, "add", ".")
    _git(wt, "commit", "-m", "feat: 시간 측정 대상")

    def fake_level1(*args, reuse_info=None, **kwargs):
        if reuse_info is not None:
            reuse_info["reused"] = True
        return "verdict=pass tests=1"

    def fake_full_suite(*args, reuse_info=None, **kwargs):
        if reuse_info is not None:
            reuse_info["reused"] = True
        return "full_suite_recorded"

    ticks = iter([0.0, 1.5, 10.0, 12.5, 20.0, 20.25, 30.0, 30.75, 40.0, 41.0])
    fake_time = types.SimpleNamespace(monotonic=lambda: next(ticks))

    monkeypatch.setattr(chain, "run_level1_gate", fake_level1)
    monkeypatch.setattr(chain, "run_full_suite_gate", fake_full_suite)
    monkeypatch.setattr(chain, "merge_branch", lambda *a, **k: "abc12345")
    monkeypatch.setattr(chain, "validate_rules", lambda *a, **k: "ok")
    monkeypatch.setattr(chain, "push_base", lambda *a, **k: None)
    monkeypatch.setattr(chain, "cleanup_worktree", lambda *a, **k: "evidence")
    monkeypatch.setattr(chain, "time", fake_time)

    args = types.SimpleNamespace(
        repo=str(repo),
        base="main",
        remote="origin",
        branches=["feat/timed"],
        capsule="capsule.yaml",
        tests=[],
        verify=[],
        message=None,
        archive_cache=False,
        allow_rework_round_exceed=False,
    )
    state = chain.run_chain(args)
    assert state["ok"] is True, state
    assert set(state["timings"]) >= {"level1_gate", "premerge", "merge", "push", "cleanup"}
    assert state["timings"]["level1_gate"] == 1.5
    assert state["timings"]["premerge"] == 2.5
    assert state["timings"]["merge"] == 0.25
    assert state["timings"]["push"] == 0.75
    assert state["timings"]["cleanup"] == 1.0
    assert state["reused"] == {"level1_gate": True, "premerge": True}
    by_step = {step["step"]: step for step in state["steps"]}
    assert by_step["level1_gate"]["reused"] is True
    assert by_step["level1_gate"]["elapsed_seconds"] == 1.5
    assert by_step["full_suite"]["reused"] is True
    assert by_step["full_suite"]["elapsed_seconds"] == 2.5
    assert by_step["merge"]["elapsed_seconds"] == 0.25
    assert by_step["push"]["elapsed_seconds"] == 0.75
    assert by_step["cleanup"]["elapsed_seconds"] == 1.0


def test_builder_notice_guides_merging_main_before_final_verification(tmp_path: Path, monkeypatch):
    from scripts import orca_taskctl as taskctl

    repo = _make_repo(tmp_path)
    monkeypatch.chdir(repo)
    capsule_text = "\n".join(
        [
            "schema: ORCA_TASK_CAPSULE_V2",
            "role: builder",
            "return_contract: ORCA_WORKER_DONE_V2",
            "task_id: task_notice",
            "report_path: .orca/reports/notice.json",
            "allowed_write_files:",
            "  - 'src/app.py'",
        ]
    )
    notice = taskctl.build_capsule_notice(
        Path(".orca/capsules/task_notice/capsule.yaml"),
        report_path=".orca/reports/notice.json",
        capsule_text=capsule_text,
    )
    assert "git merge --no-edit main" in notice
    assert "orca_run_verification.py" in notice
