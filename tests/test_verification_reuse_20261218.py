"""검증 실행 기록 재사용(2026-12-18) 시험.

새 심볼은 시험 함수 안에서 import 해 기준 코드에서 수집 오류가 아니라
단언 실패로 떨어지게 합니다.
"""

from __future__ import annotations

import datetime
import hashlib
import importlib.util
import inspect
import json
import os
import subprocess
import sys
import tomllib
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
    payload = {".gitignore": ".cache/\n.env\n", "app.txt": "v1\n"}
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
    from scripts import orca_run_verification as vr

    timestamp = executed_at or datetime.datetime.now(UTC).isoformat()
    vr.record_command_result(
        repo,
        tree=tree,
        command=command,
        exit_code=exit_code,
        worktree_clean=worktree_clean,
        executed_at=timestamp,
        summary=summary,
        passed=10,
        failed=0,
        skipped=0,
    )
    return repo / ".cache" / "verification_records" / f"{tree}.json"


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
    assert hasattr(vr, "verification_inputs_fingerprint")
    assert payload["schema"] == vr.VERIFICATION_RECORDS_SCHEMA
    record = payload["records"][-1]
    assert record["tree"] == tree
    assert record["command"] == FULL_CMD
    assert record["worktree_clean"] is True
    assert record["executed_at"] == entry["executed_at"]
    assert record["exit_code"] == 0
    assert record["inputs_fingerprint"] == vr.verification_inputs_fingerprint(repo)
    assert record["summary_hash"] == hashlib.sha256(b"3 passed in 0.01s").hexdigest()


@pytest.mark.parametrize("mutation", ["tree", "command", "dirty", "old", "failed"])
def test_reuse_rejects_stale_or_mismatched_records(tmp_path: Path, mutation: str):
    from scripts import orca_run_verification as vr

    assert hasattr(vr, "verification_inputs_fingerprint")
    assert "inputs_fingerprint" in inspect.signature(vr.record_reuse_verdict).parameters
    repo = _make_repo(tmp_path)
    tree = _tree(repo)
    fingerprint = vr.verification_inputs_fingerprint(repo)
    old_time = (datetime.datetime.now(UTC) - datetime.timedelta(hours=25)).isoformat()
    record = {
        "tree": tree,
        "command": FULL_CMD,
        "exit_code": 0,
        "worktree_clean": True,
        "executed_at": datetime.datetime.now(UTC).isoformat(),
        "summary": "10 passed in 0.10s",
        "summary_hash": hashlib.sha256(b"10 passed in 0.10s").hexdigest(),
        "inputs_fingerprint": fingerprint,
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
    reusable, _reason = vr.record_reuse_verdict(
        record,
        tree=tree,
        command=FULL_CMD,
        inputs_fingerprint=fingerprint,
    )
    assert reusable is False


def test_reuse_rejects_inconsistent_and_unsupported_schema_records(tmp_path: Path):
    from scripts import orca_run_verification as vr

    assert hasattr(vr, "record_integrity_valid")
    assert hasattr(vr, "record_summary_hash")
    assert hasattr(vr, "record_signature_valid")
    repo = _make_repo(tmp_path)
    tree = _tree(repo)
    fingerprint = vr.verification_inputs_fingerprint(repo)
    record = {
        "tree": tree,
        "command": FULL_CMD,
        "exit_code": 0,
        "worktree_clean": True,
        "executed_at": datetime.datetime.now(UTC).isoformat(),
        "summary": "10 passed in 0.10s",
        "summary_hash": vr.record_summary_hash("10 passed in 0.10s"),
        "passed": 10,
        "failed": 0,
        "skipped": 0,
        "inputs_fingerprint": fingerprint,
    }
    path = repo / ".cache" / "verification_records" / f"{tree}.json"
    path.parent.mkdir(parents=True, exist_ok=True)

    def _write(records: list[dict[str, object]]) -> None:
        path.write_text(
            json.dumps(
                {
                    "schema": vr.VERIFICATION_RECORDS_SCHEMA,
                    "tree": tree,
                    "records": records,
                }
            ),
            encoding="utf-8",
        )

    missing_hash = {key: value for key, value in record.items() if key != "summary_hash"}
    _write([missing_hash])
    assert vr.find_reusable_record(repo, tree=tree, command=FULL_CMD) is None

    _write([{**record, "summary_hash": "0" * 64}])
    assert vr.find_reusable_record(repo, tree=tree, command=FULL_CMD) is None

    _write([{**record, "summary": "10 failed in 0.10s"}])
    assert vr.find_reusable_record(repo, tree=tree, command=FULL_CMD) is None

    vr.record_command_result(
        repo,
        tree=tree,
        command=FULL_CMD,
        exit_code=0,
        worktree_clean=True,
        executed_at=datetime.datetime.now(UTC).isoformat(),
        summary="10 passed in 0.10s",
        passed=10,
    )
    assert vr.find_reusable_record(repo, tree=tree, command=FULL_CMD) is not None
    payload_text = path.read_text(encoding="utf-8")
    payload = json.loads(payload_text)
    assert payload["records"][-1]["signature"]
    forged = json.loads(payload_text)
    forged["records"][-1]["signature"] = "0" * 64
    path.write_text(json.dumps(forged), encoding="utf-8")
    assert vr.find_reusable_record(repo, tree=tree, command=FULL_CMD) is None
    path.write_text(payload_text, encoding="utf-8")
    payload["schema"] = "VERIFICATION_RECORDS_V0"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert vr.find_reusable_record(repo, tree=tree, command=FULL_CMD) is None


def test_record_integrity_check_is_not_a_same_account_security_boundary(tmp_path: Path):
    from scripts import orca_run_verification as vr

    assert hasattr(vr, "record_integrity_valid")
    assert hasattr(vr, "record_signature_valid")
    repo = _make_repo(tmp_path)
    tree = _tree(repo)
    _write_record(repo, tree=tree)
    common_dir = _git(repo, "rev-parse", "--git-common-dir").stdout.strip()
    common = Path(common_dir)
    if not common.is_absolute():
        common = (repo / common).resolve()
    assert (common / "orca_verification_records.key").is_file()

    repo_root = Path(__file__).resolve().parent.parent
    docs = (repo_root / "docs" / "ops" / "orca_control_plane_tools.md").read_text(encoding="utf-8")
    assert "위협 모델" in docs
    assert "목적" in docs
    assert "비목표" in docs
    assert "동일 계정 워커 위조" in docs
    assert "손상·우발적 수정 탐지" in docs


def test_large_ignored_input_refuses_reuse_with_reason(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    from scripts import orca_run_verification as vr

    assert hasattr(vr, "verification_inputs_fingerprint_with_reason")
    repo = _make_repo(tmp_path, {".gitignore": ".cache/\n.env\nlarge.bin\n"})
    tree = _tree(repo)
    payload = b"A" * (2 * 1024 * 1024 + 1024)
    large_input = repo / "large.bin"
    large_input.write_bytes(payload)
    stat_before = large_input.stat()
    vr.record_command_result(
        repo,
        tree=tree,
        command=FULL_CMD,
        exit_code=0,
        worktree_clean=True,
        executed_at=datetime.datetime.now(UTC).isoformat(),
        summary="10 passed in 0.10s",
        passed=10,
    )
    assert vr.verification_inputs_fingerprint(repo) == ""
    assert vr.find_reusable_record(repo, tree=tree, command=FULL_CMD) is None
    captured = capsys.readouterr()
    assert "2MiB" in captured.err
    assert "재사용 거부" in captured.err
    large_input.write_bytes(b"B" * len(payload))
    os.utime(large_input, ns=(stat_before.st_atime_ns, stat_before.st_mtime_ns))
    assert large_input.stat().st_size == stat_before.st_size
    assert large_input.stat().st_mtime_ns == stat_before.st_mtime_ns
    assert vr.find_reusable_record(repo, tree=tree, command=FULL_CMD) is None


def test_reuse_ignores_records_inside_worktree_cache(tmp_path: Path):
    from scripts import orca_run_verification as vr

    assert hasattr(vr, "verification_inputs_fingerprint_with_reason")
    (tmp_path / "main").mkdir()
    main = _make_repo(tmp_path / "main")
    tree = _tree(main)
    vr.record_command_result(
        main,
        tree=tree,
        command=FULL_CMD,
        exit_code=0,
        worktree_clean=True,
        executed_at=datetime.datetime.now(UTC).isoformat(),
        summary="10 passed in 0.10s",
        passed=10,
    )
    common_record = main / ".cache" / "verification_records" / f"{tree}.json"
    assert common_record.is_file()
    linked = tmp_path / "linked"
    _git(main, "worktree", "add", "--detach", str(linked), "HEAD")
    assert _tree(linked) == tree
    assert vr.find_reusable_record(linked, tree=tree, command=FULL_CMD) is not None

    worktree_records = linked / ".cache" / "verification_records"
    worktree_records.mkdir(parents=True, exist_ok=True)
    local_record = worktree_records / f"{tree}.json"
    local_record.write_text(common_record.read_text(encoding="utf-8"), encoding="utf-8")
    common_record.unlink()
    assert vr.find_reusable_record(linked, tree=tree, command=FULL_CMD) is None


def test_reuse_rejects_changed_ignored_input(tmp_path: Path):
    from scripts import orca_run_verification as vr

    assert hasattr(vr, "verification_inputs_fingerprint")
    repo = _make_repo(tmp_path)
    tree = _tree(repo)
    (repo / ".env").write_text("SECRET=one\n", encoding="utf-8")
    vr.record_command_result(
        repo,
        tree=tree,
        command=FULL_CMD,
        exit_code=0,
        worktree_clean=True,
        executed_at=datetime.datetime.now(UTC).isoformat(),
        summary="10 passed in 0.10s",
        passed=10,
    )
    assert vr.find_reusable_record(repo, tree=tree, command=FULL_CMD) is not None
    (repo / ".env").write_text("SECRET=two\n", encoding="utf-8")
    assert vr.worktree_is_clean(repo) is True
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


def test_level1_gate_rejects_reuse_after_ignored_input_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo = _make_repo(tmp_path)
    from scripts import orca_level1_gate as gate

    (repo / ".env").write_text("SECRET=one\n", encoding="utf-8")
    tree = _tree(repo)
    _write_record(repo, tree=tree)
    (repo / ".env").write_text("SECRET=two\n", encoding="utf-8")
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
    assert len(calls) == 1
    assert result.raw_data["results"][0].get("reused") is not True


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


def _write_full_suite_evidence(path: Path, *, commit: str) -> Path:
    path.write_text(
        json.dumps(
            {
                "suite": "full",
                "target": "tests/",
                "command": " ".join(CANONICAL_CMD.split()),
                "commit": commit,
                "exit_code": 0,
                "summary": "12 passed in 0.20s",
            }
        ),
        encoding="utf-8",
    )
    return path


def test_premerge_accepts_merge_head_evidence_when_main_advanced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """main 이 브랜치 분기 뒤 앞서 나가 병합 결과 트리가 달라도 브랜치 HEAD(=MERGE_HEAD)
    커밋 증거는 통과하고, 엉뚱한 커밋 증거는 계속 거부해야 합니다."""
    from scripts import premerge_full_suite_gate as premerge

    repo = _make_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature")
    (repo / "feature.txt").write_text("feature\n", encoding="utf-8")
    _git(repo, "add", "feature.txt")
    _git(repo, "commit", "-m", "feature")
    feature_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()

    _git(repo, "checkout", "main")
    (repo / "main_only.txt").write_text("main\n", encoding="utf-8")
    _git(repo, "add", "main_only.txt")
    _git(repo, "commit", "-m", "main advance")
    unrelated_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()

    _git(repo, "merge", "--no-commit", "--no-ff", "feature")
    merge_head = _git(repo, "rev-parse", "MERGE_HEAD").stdout.strip()
    merge_tree = _git(repo, "write-tree").stdout.strip()
    assert merge_head == feature_sha
    assert merge_tree != _git(repo, "rev-parse", f"{feature_sha}^{{tree}}").stdout.strip()
    assert merge_tree != _git(repo, "rev-parse", f"{unrelated_sha}^{{tree}}").stdout.strip()
    monkeypatch.chdir(repo)

    def runner(cmd):
        return premerge.run_process(cmd)

    code, message = premerge.verify_premerge_gate(
        target_branch="main",
        evidence_path=_write_full_suite_evidence(
            tmp_path / "branch_evidence.json", commit=feature_sha
        ),
        commit_source="merge",
        runner=runner,
    )
    assert code == 0, message
    assert "검증 통과" in message

    code2, message2 = premerge.verify_premerge_gate(
        target_branch="main",
        evidence_path=_write_full_suite_evidence(
            tmp_path / "other_evidence.json", commit=unrelated_sha
        ),
        commit_source="merge",
        runner=runner,
    )
    assert code2 == 1
    assert "일치하지 않습니다" in message2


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


def test_premerge_rejects_reuse_after_ignored_input_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from scripts import premerge_full_suite_gate as premerge

    repo = _make_repo(tmp_path)
    monkeypatch.chdir(repo)
    (repo / ".env").write_text("SECRET=one\n", encoding="utf-8")
    head_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _write_record(repo, tree=_tree(repo), command=CANONICAL_CMD)
    (repo / ".env").write_text("SECRET=two\n", encoding="utf-8")

    code, message = premerge.verify_premerge_gate(
        target_branch="main",
        evidence_path=repo / "missing_evidence.json",
        source_commit=head_sha,
        commit_source="merge",
        runner=premerge.run_process,
    )
    assert code == 1
    assert "reused " not in message

    pytest_calls: list[list[str]] = []

    def fake_runner(cmd):
        cmd_list = list(cmd)
        if cmd_list[:3] == ["uv", "run", "pytest"]:
            pytest_calls.append(cmd_list)
            return subprocess.CompletedProcess(
                cmd_list, 0, stdout="12 passed in 0.20s\n", stderr=""
            )
        return premerge.run_process(cmd)

    code2, message2 = premerge.record_evidence(
        evidence_path=repo / "evidence.json", runner=fake_runner
    )
    assert code2 == 0, message2
    assert pytest_calls
    assert "reused " not in message2


@pytest.mark.parametrize("configured_dist", ["load", "loadgroup", "loadscope"])
def test_conftest_forces_file_level_distribution(
    monkeypatch: pytest.MonkeyPatch, configured_dist: str
):
    repo_root = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location(
        "repo_conftest", repo_root / "tests" / "conftest.py"
    )
    assert spec is not None
    assert spec.loader is not None
    conftest_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(conftest_module)
    assert hasattr(conftest_module, "pytest_configure")

    class _Option:
        numprocesses = "auto"
        dist = configured_dist

    class _Config:
        option = _Option()

    monkeypatch.setenv("MYSQL_TEST_URL", "mysql+pymysql://user:pass@127.0.0.1:3306/probe")
    fake_config = _Config()
    conftest_module.pytest_configure(fake_config)
    assert fake_config.option.dist == "loadfile"


def test_xdist_keeps_fixed_schema_module_on_one_worker(tmp_path: Path):
    repo_root = Path(__file__).resolve().parent.parent
    config = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    addopts = config["tool"]["pytest"]["ini_options"]["addopts"]
    addopts_parts = addopts.split()
    assert "--dist" in addopts_parts
    assert addopts_parts[addopts_parts.index("--dist") + 1] in {"loadfile", "loadgroup"}

    probe_dir = tmp_path / "probe"
    probe_dir.mkdir()
    probe = probe_dir / "test_worker_affinity.py"
    probe.write_text(
        "import os\n"
        "from pathlib import Path\n\n"
        "def _log(name):\n"
        "    with Path(os.environ['XDIST_WORKER_LOG']).open('a', encoding='utf-8') as handle:\n"
        "        handle.write(f\"{name}:{os.environ.get('PYTEST_XDIST_WORKER', 'main')}\\n\")\n\n"
        "def test_first():\n"
        "    _log('first')\n\n"
        "def test_second():\n"
        "    _log('second')\n",
        encoding="utf-8",
    )
    worker_log = tmp_path / "workers.log"
    pythonpath_entries = [str(repo_root / "tests"), str(repo_root)]
    existing_pythonpath = os.environ.get("PYTHONPATH")
    if existing_pythonpath:
        pythonpath_entries.append(existing_pythonpath)
    env = {
        **os.environ,
        "XDIST_WORKER_LOG": str(worker_log),
        "MYSQL_TEST_URL": "mysql+pymysql://user:pass@127.0.0.1:3306/probe",
        "PYTHONPATH": os.pathsep.join(pythonpath_entries),
    }
    proc = subprocess.run(  # noqa: S603 - 고정 pytest 인자 목록입니다
        [
            sys.executable,
            "-m",
            "pytest",
            str(probe),
            "-q",
            "-n",
            "2",
            "--dist",
            "loadgroup",
            "-c",
            str(repo_root / "pyproject.toml"),
            "-p",
            "conftest",
            "-p",
            "no:cacheprovider",
        ],
        cwd=str(probe_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = [line for line in worker_log.read_text(encoding="utf-8").splitlines() if line]
    assert len(lines) == 2
    workers = {line.split(":", 1)[1] for line in lines}
    assert len(workers) == 1, f"같은 파일이 여러 xdist worker 로 나뉘었습니다: {sorted(workers)}"
