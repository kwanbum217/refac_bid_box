"""검증 실행 기록 재사용(2026-12-18) 시험.

새 심볼은 시험 함수 안에서 import 해 기준 코드에서 수집 오류가 아니라
단언 실패로 떨어지게 합니다.
"""

from __future__ import annotations

import datetime
import inspect
import json
import os
import subprocess
from pathlib import Path

import pytest

FULL_CMD = "uv run pytest tests/ -q -m 'not data_assets'"
CANONICAL_CMD = "uv run pytest tests/ -q -m not data_assets"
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
    payload = {".gitignore": ".cache/\n", "app.txt": "v1\n"}
    if files:
        payload.update(files)
    for rel, content in payload.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    return repo


def _tree(repo: Path) -> str:
    return _git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()


def _write_record(
    repo: Path,
    *,
    tree: str,
    command: str = FULL_CMD,
    exit_code: int = 0,
    worktree_clean: bool = True,
    executed_at: str | None = None,
    summary: str = "10 passed in 0.10s",
) -> Path:
    timestamp = executed_at or datetime.datetime.now(UTC).isoformat()
    record = {
        "tree": tree,
        "command": command,
        "exit_code": exit_code,
        "worktree_clean": worktree_clean,
        "executed_at": timestamp,
        "summary": summary,
        "passed": 10,
        "failed": 0,
        "skipped": 0,
    }
    path = repo / ".cache" / "verification_records" / f"{tree}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema": "VERIFICATION_RECORDS_V1",
                "tree": tree,
                "records": [record],
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def test_verification_records_dir_uses_git_common_dir(tmp_path: Path):
    from scripts import orca_run_verification as vr

    assert hasattr(vr, "verification_records_dir")
    main_repo = tmp_path / "main"
    (main_repo / ".git").mkdir(parents=True)
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    got = vr.verification_records_dir(worktree, git_common_dir=str(main_repo / ".git"))
    assert got == main_repo / ".cache" / "verification_records"


def test_runner_records_tree_clean_time_and_shared_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _make_repo(tmp_path, {"tests/test_ok.py": "def test_ok():\n    assert True\n"})
    from scripts import orca_run_verification as vr

    real_run = vr._run

    def fake_run(argv: list[str], cwd: Path, timeout: int) -> tuple[int, str, str]:
        if argv and argv[0] == "uv":
            return 0, "3 passed in 0.01s", ""
        return real_run(argv, cwd, timeout)

    monkeypatch.setattr(vr, "_run", fake_run)
    entries = vr.run_verification_commands([FULL_CMD], repo)
    tree = _tree(repo)
    entry = entries[0]
    assert entry["command"] == FULL_CMD
    assert entry["tree"] == tree
    assert entry["worktree_clean"] is True
    assert entry["executed_at"]

    record_path = repo / ".cache" / "verification_records" / f"{tree}.json"
    assert record_path.is_file()
    payload = json.loads(record_path.read_text(encoding="utf-8"))
    record = payload["records"][-1]
    assert record["tree"] == tree
    assert record["command"] == FULL_CMD
    assert record["worktree_clean"] is True
    assert record["executed_at"] == entry["executed_at"]
    assert record["exit_code"] == 0


@pytest.mark.parametrize("mutation", ["tree", "command", "dirty", "old", "failed"])
def test_reuse_rejects_stale_or_mismatched_records(tmp_path: Path, mutation: str):
    from scripts import orca_run_verification as vr

    assert hasattr(vr, "find_reusable_record")
    repo = _make_repo(tmp_path)
    tree = _tree(repo)
    old_time = (datetime.datetime.now(UTC) - datetime.timedelta(hours=25)).isoformat()
    record = {
        "tree": tree,
        "command": FULL_CMD,
        "exit_code": 0,
        "worktree_clean": True,
        "executed_at": datetime.datetime.now(UTC).isoformat(),
        "summary": "10 passed in 0.10s",
    }
    if mutation == "tree":
        record["tree"] = "0" * 40
    elif mutation == "command":
        record["command"] = "uv run pytest tests/test_ok.py -q"
    elif mutation == "dirty":
        record["worktree_clean"] = False
    elif mutation == "old":
        record["executed_at"] = old_time
    elif mutation == "failed":
        record["exit_code"] = 1
    path = repo / ".cache" / "verification_records" / f"{tree}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"schema": "VERIFICATION_RECORDS_V1", "tree": tree, "records": [record]}),
        encoding="utf-8",
    )
    assert vr.find_reusable_record(repo, tree=tree, command=FULL_CMD) is None


def test_level1_gate_reuses_record_for_same_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    repo = _make_repo(tmp_path)
    from scripts import orca_level1_gate as gate

    tree = _tree(repo)
    _write_record(repo, tree=tree)
    calls: list[list[str]] = []

    def fake_run_command_safe(argv: list[str], cwd: Path, timeout: int):
        calls.append(list(argv))
        return 0, "10 passed in 0.10s", "", False

    monkeypatch.setattr(gate, "run_command_safe", fake_run_command_safe)
    result = gate.run_gate3_tests(
        [],
        repo,
        commands=[FULL_CMD],
        capabilities={gate.CAP_BACKEND_PYTEST},
    )
    assert result.status == "pass"
    assert calls == []
    assert result.raw_data["results"][0].get("reused") is True
    assert "reused " in result.details[0]


def test_gate3_fresh_execution_records_result_for_next_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _make_repo(tmp_path)
    from scripts import orca_level1_gate as gate
    from scripts import orca_run_verification as vr

    def fake_run_command_safe(argv: list[str], cwd: Path, timeout: int):
        return 0, "4 passed in 0.02s", "", False

    monkeypatch.setattr(gate, "run_command_safe", fake_run_command_safe)
    result = gate.run_gate3_tests(
        [],
        repo,
        commands=[FULL_CMD],
        capabilities={gate.CAP_BACKEND_PYTEST},
    )
    assert result.status == "pass"
    assert hasattr(vr, "find_reusable_record")
    tree = _tree(repo)
    assert vr.find_reusable_record(repo, tree=tree, command=FULL_CMD) is not None


def test_gate3_no_reuse_forces_execution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    repo = _make_repo(tmp_path)
    from scripts import orca_level1_gate as gate

    assert "no_reuse" in inspect.signature(gate.run_gate3_tests).parameters
    tree = _tree(repo)
    _write_record(repo, tree=tree)
    calls: list[list[str]] = []

    def fake_run_command_safe(argv: list[str], cwd: Path, timeout: int):
        calls.append(list(argv))
        return 0, "10 passed in 0.10s", "", False

    monkeypatch.setattr(gate, "run_command_safe", fake_run_command_safe)
    result = gate.run_gate3_tests(
        [],
        repo,
        commands=[FULL_CMD],
        capabilities={gate.CAP_BACKEND_PYTEST},
        no_reuse=True,
    )
    assert result.status == "pass"
    assert len(calls) == 1
    assert result.raw_data["results"][0].get("reused") is not True


def test_cli_parsers_accept_no_reuse():
    from scripts import orca_level1_gate as gate
    from scripts import premerge_full_suite_gate as premerge

    assert getattr(gate.parse_arguments(["--no-reuse"]), "no_reuse", None) is True
    assert getattr(premerge.parse_arguments(["--no-reuse"]), "no_reuse", None) is True


def test_premerge_verify_reuses_record_for_merge_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from scripts import premerge_full_suite_gate as premerge

    repo = _make_repo(tmp_path)
    monkeypatch.chdir(repo)
    head_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _write_record(repo, tree=_tree(repo), command=CANONICAL_CMD)
    code, message = premerge.verify_premerge_gate(
        target_branch="main",
        evidence_path=repo / "missing_evidence.json",
        source_commit=head_sha,
        commit_source="merge",
        runner=premerge.run_process,
    )
    assert code == 0, message
    assert "reused " in message

    # 다른 트리 기록은 병합 결과 트리와 달라 재사용되지 않아야 합니다.
    (repo / "app.txt").write_text("v2\n", encoding="utf-8")
    _git(repo, "add", "app.txt")
    _git(repo, "commit", "-m", "second")
    code2, message2 = premerge.verify_premerge_gate(
        target_branch="main",
        evidence_path=repo / "missing_evidence.json",
        source_commit=_git(repo, "rev-parse", "HEAD").stdout.strip(),
        commit_source="merge",
        runner=premerge.run_process,
    )
    assert code2 == 1
    assert "reused " not in message2


def test_premerge_record_reuses_existing_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from scripts import premerge_full_suite_gate as premerge

    repo = _make_repo(tmp_path)
    monkeypatch.chdir(repo)
    _write_record(repo, tree=_tree(repo), command=CANONICAL_CMD)
    pytest_calls: list[list[str]] = []

    def fake_runner(cmd):
        cmd_list = list(cmd)
        if cmd_list[:3] == ["uv", "run", "pytest"]:
            pytest_calls.append(cmd_list)
            raise AssertionError("재사용 가능한 기록이 있는데 전량 시험을 다시 실행했습니다")
        return premerge.run_process(cmd)

    evidence_path = repo / "evidence.json"
    code, message = premerge.record_evidence(evidence_path=evidence_path, runner=fake_runner)
    assert code == 0, message
    assert "reused " in message
    assert pytest_calls == []
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert evidence["reused"] is True
    assert evidence["tree"] == _tree(repo)
