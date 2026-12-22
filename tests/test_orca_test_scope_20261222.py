"""AI 워커 조율 도구 시험을 병합 전 전량 시험에서 분리하는 범위 판정 시험."""

from __future__ import annotations

import ast
import datetime
import json
import os
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

GIT_BIN = shutil.which("git") or "git"

BASE_SHA = "b" * 40
BRANCH_SHA = "f" * 40
BASE_TREE = "1" * 40
MERGE_TREE = "2" * 40
STEP1_SHA = "c" * 40
STEP2_SHA = "d" * 40
STEP1_TREE = "3" * 40
STEP2_TREE = "4" * 40
STEP3_TREE = "5" * 40


def _scope():
    try:
        from scripts import orca_test_scope as module
    except ImportError:
        module = None
    assert module is not None, "scripts.orca_test_scope 모듈이 없습니다."
    return module


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _config_text() -> str:
    path = _repo_root() / "config" / "orca_test_scope.json"
    assert path.is_file(), "config/orca_test_scope.json 분류 목록이 없습니다."
    return path.read_text(encoding="utf-8")


def _git(repo: Path, *args: str) -> str:
    env = os.environ.copy()
    env.update(
        {
            "GIT_AUTHOR_NAME": "Test Worker",
            "GIT_AUTHOR_EMAIL": "worker@example.com",
            "GIT_COMMITTER_NAME": "Test Worker",
            "GIT_COMMITTER_EMAIL": "worker@example.com",
        }
    )
    proc = subprocess.run(  # noqa: S603 - 고정 git 인자 목록입니다
        [GIT_BIN, "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    config_dir = repo / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "orca_test_scope.json").write_text(_config_text(), encoding="utf-8")
    (repo / "README.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "config/orca_test_scope.json", "README.txt")
    _git(repo, "commit", "-m", "chore: 기준 커밋")


def _commit_file(repo: Path, relative_path: str, content: str, message: str) -> None:
    path = repo / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    _git(repo, "add", relative_path)
    _git(repo, "commit", "-m", message)


def _real_runner(repo: Path):
    def run(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        argv = list(cmd)
        if argv[:3] == ["uv", "run", "pytest"]:
            return subprocess.CompletedProcess(argv, 0, stdout="10 passed in 1.0s\n", stderr="")
        return subprocess.run(  # noqa: S603 - 고정 인자 목록입니다
            argv, cwd=repo, capture_output=True, text=True, check=False
        )

    return run


def _records_dir(repo: Path) -> Path:
    return repo / ".cache" / "verification_records"


def _append_record(
    repo: Path,
    tree: str,
    command: str,
    *,
    exit_code: int = 0,
    executed_at: str | None = None,
) -> None:
    from scripts import orca_run_verification as verification

    path = verification.record_command_result(
        repo,
        tree=tree,
        command=command,
        exit_code=exit_code,
        worktree_clean=True,
        executed_at=executed_at or datetime.datetime.now(datetime.UTC).isoformat(),
        summary="10 passed in 1.0s",
        passed=10,
        failed=0,
        skipped=0,
        records_dir=_records_dir(repo),
    )
    assert path is not None, "검증 기록을 만들지 못했습니다."


def test_config_lists_only_orchestration_tool_tests() -> None:
    scope = _scope()
    excluded = scope.load_excluded_tests(_repo_root())
    assert len(excluded) >= 30
    assert "tests/test_premerge_full_suite_gate.py" in excluded
    assert "tests/test_orca_merge_chain.py" in excluded
    assert "tests/test_orca_test_scope_20261222.py" in excluded
    for relative in excluded:
        path = _repo_root() / relative
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        modules: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module)
        assert not any(m == "src" or m.startswith("src.") for m in modules), relative
        script_modules = {
            m.split(".")[1] for m in modules if m.startswith("scripts.") and len(m.split(".")) > 1
        }
        assert all(name.startswith(("orca_", "premerge_")) for name in script_modules), (
            relative,
            script_modules,
        )


def test_new_test_file_defaults_to_full_suite() -> None:
    scope = _scope()
    excluded = scope.load_excluded_tests(_repo_root())
    assert "tests/test_new_orchestration_helper_20261222.py" not in excluded
    decision = scope.decide_scope(
        changed_files=["tests/test_new_orchestration_helper_20261222.py", "docs/note.md"],
        daily_full_pass=True,
        excluded_tests=excluded,
    )
    assert decision.reduced is True
    command = scope.build_reduced_command(
        ["uv", "run", "pytest", "tests/", "-q", "-m", "not data_assets"],
        decision.excluded_tests,
    )
    assert "--ignore=tests/test_new_orchestration_helper_20261222.py" not in command


def test_sensitive_changes_force_full_suite() -> None:
    scope = _scope()
    excluded = scope.load_excluded_tests(_repo_root())
    sensitive_paths = [
        "scripts/orca_merge_chain.py",
        "scripts/premerge_full_suite_gate.py",
        "config/orca_test_scope.json",
        "pyproject.toml",
        "tests/conftest.py",
        "tests/test_premerge_full_suite_gate.py",
        ".agents/skills/orca-section-coordination/SKILL.md",
        ".orca/config.json",
    ]
    for path in sensitive_paths:
        decision = scope.decide_scope(
            changed_files=[path, "docs/note.md"],
            daily_full_pass=True,
            excluded_tests=excluded,
        )
        assert decision.reduced is False, path
        assert decision.sensitive_changes == (path,)


def test_unknown_changes_and_missing_daily_record_force_full_suite(
    monkeypatch, tmp_path: Path
) -> None:
    scope = _scope()
    excluded = scope.load_excluded_tests(_repo_root())
    unknown = scope.decide_scope(changed_files=None, daily_full_pass=True, excluded_tests=excluded)
    assert unknown.reduced is False
    assert "확인할 수 없어" in unknown.reason

    no_daily = scope.decide_scope(
        changed_files=["docs/note.md"], daily_full_pass=False, excluded_tests=excluded
    )
    assert no_daily.reduced is False
    assert "24시간" in no_daily.reason

    monkeypatch.chdir(tmp_path)
    missing = scope.load_excluded_tests(tmp_path)
    assert missing == ()
    broken = tmp_path / "config"
    broken.mkdir()
    (broken / "orca_test_scope.json").write_text("{broken", encoding="utf-8")
    assert scope.load_excluded_tests(tmp_path) == ()
    decision = scope.decide_scope(
        changed_files=["docs/note.md"], daily_full_pass=True, excluded_tests=()
    )
    assert decision.reduced is False


def test_reduced_command_is_distinct_from_full_pass_command() -> None:
    scope = _scope()
    from scripts.premerge_full_suite_gate import (
        CANONICAL_FULL_SUITE_CMD,
        is_full_suite_command,
    )

    excluded = scope.load_excluded_tests(_repo_root())
    reduced = scope.build_reduced_command(CANONICAL_FULL_SUITE_CMD, excluded)
    command = " ".join(reduced)
    assert "--ignore=tests/test_premerge_full_suite_gate.py" in command
    assert is_full_suite_command(command)[0] is False
    ok, reason = scope.reduced_command_matches(command, CANONICAL_FULL_SUITE_CMD, excluded)
    assert ok, reason
    assert (
        scope.reduced_command_matches(
            command.replace("--ignore=tests/test_premerge_full_suite_gate.py ", ""),
            CANONICAL_FULL_SUITE_CMD,
            excluded,
        )[0]
        is False
    )
    extra = command + " --ignore=tests/test_unlisted.py"
    assert scope.reduced_command_matches(extra, CANONICAL_FULL_SUITE_CMD, excluded)[0] is False


def test_scope_message_reports_excluded_count_and_reason() -> None:
    scope = _scope()
    excluded = scope.load_excluded_tests(_repo_root())
    decision = scope.decide_scope(
        changed_files=["docs/note.md"], daily_full_pass=True, excluded_tests=excluded
    )
    message = scope.format_scope_message(decision)
    assert str(len(excluded)) in message
    assert "제외" in message
    assert decision.reason in message


def test_daily_full_pass_record_requires_recent_passing_canonical_record(
    tmp_path: Path,
) -> None:
    scope = _scope()
    from scripts.premerge_full_suite_gate import CANONICAL_FULL_SUITE_CMD

    repo = tmp_path / "repo"
    _init_repo(repo)
    canonical = " ".join(CANONICAL_FULL_SUITE_CMD)
    main_tree = _git(repo, "rev-parse", "HEAD^{tree}")
    runner = _real_runner(repo)
    records_dir = _records_dir(repo)

    assert (
        scope.find_main_full_suite_pass(
            repo,
            runner=runner,
            records_dir=records_dir,
            base_ref="main",
            canonical_command=canonical,
        )
        is None
    )

    now = datetime.datetime.now(datetime.UTC)
    _append_record(repo, main_tree, canonical, executed_at=now.isoformat())
    found = scope.find_main_full_suite_pass(
        repo,
        runner=runner,
        records_dir=records_dir,
        base_ref="main",
        canonical_command=canonical,
        now=now,
    )
    assert found is not None
    expired = scope.find_main_full_suite_pass(
        repo,
        runner=runner,
        records_dir=records_dir,
        base_ref="main",
        canonical_command=canonical,
        now=now + datetime.timedelta(hours=25),
    )
    assert expired is None


def test_daily_full_pass_record_ignores_failed_and_reduced_records(tmp_path: Path) -> None:
    scope = _scope()
    from scripts.premerge_full_suite_gate import CANONICAL_FULL_SUITE_CMD

    canonical = " ".join(CANONICAL_FULL_SUITE_CMD)
    excluded = scope.load_excluded_tests(_repo_root())
    reduced = " ".join(scope.build_reduced_command(CANONICAL_FULL_SUITE_CMD, excluded))
    now = datetime.datetime.now(datetime.UTC)

    for command, exit_code in ((canonical, 1), (reduced, 0)):
        repo = tmp_path / f"repo_{exit_code}_{len(command)}"
        _init_repo(repo)
        main_tree = _git(repo, "rev-parse", "HEAD^{tree}")
        _append_record(
            repo,
            main_tree,
            command,
            exit_code=exit_code,
            executed_at=now.isoformat(),
        )
        assert (
            scope.find_main_full_suite_pass(
                repo,
                runner=_real_runner(repo),
                records_dir=_records_dir(repo),
                base_ref="main",
                canonical_command=canonical,
                now=now,
            )
            is None
        )


def test_record_evidence_reduces_benign_merge_and_runs_full_for_tool_change(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    scope = _scope()
    from scripts import orca_run_verification as verification
    from scripts.premerge_full_suite_gate import CANONICAL_FULL_SUITE_CMD, record_evidence

    repo = tmp_path / "repo"
    _init_repo(repo)
    canonical = " ".join(CANONICAL_FULL_SUITE_CMD)
    main_tree = _git(repo, "rev-parse", "HEAD^{tree}")
    _append_record(repo, main_tree, canonical)
    monkeypatch.chdir(repo)

    _git(repo, "checkout", "-b", "feature/benign")
    _commit_file(repo, "docs/note.md", "benign\n", "docs: 문서 추가")
    evidence_path = tmp_path / "benign_evidence.json"
    code, message = record_evidence(
        evidence_path=evidence_path,
        runner=_real_runner(repo),
        no_reuse=True,
    )
    assert code == 0, message
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    assert evidence["scope"] == "reduced"
    assert "--ignore=tests/test_premerge_full_suite_gate.py" in evidence["command"]
    assert evidence["excluded_test_count"] == len(scope.load_excluded_tests(_repo_root()))
    captured = capsys.readouterr()
    assert "제외" in captured.out
    branch_tree = _git(repo, "rev-parse", "HEAD^{tree}")
    assert (
        verification.find_reusable_record(
            repo,
            tree=branch_tree,
            command=canonical,
            records_dir=_records_dir(repo),
        )
        is None
    )

    _git(repo, "checkout", "main")
    _git(repo, "checkout", "-b", "feature/sensitive")
    _commit_file(repo, "scripts/orca_merge_chain.py", "# tool change\n", "refactor: 조율 도구 변경")
    full_evidence_path = tmp_path / "sensitive_evidence.json"
    full_code, full_message = record_evidence(
        evidence_path=full_evidence_path,
        runner=_real_runner(repo),
        no_reuse=True,
    )
    assert full_code == 0, full_message
    full_evidence = json.loads(full_evidence_path.read_text(encoding="utf-8"))
    assert full_evidence["scope"] == "full"
    assert full_evidence["command"] == canonical
    assert "--ignore=" not in full_evidence["command"]


def _verify_runner(diff_paths: Sequence[str]):
    from tests.test_premerge_full_suite_gate import make_mock_runner

    inner = make_mock_runner(branch="main", merge_head=BRANCH_SHA, head_sha=BASE_SHA)

    def run(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        argv = list(cmd)
        if argv == ["git", "write-tree"]:
            return subprocess.CompletedProcess(argv, 0, stdout=f"{MERGE_TREE}\n", stderr="")
        if argv == ["git", "rev-parse", "HEAD^{tree}"]:
            return subprocess.CompletedProcess(argv, 0, stdout=f"{BASE_TREE}\n", stderr="")
        if argv[:3] == ["git", "diff", "--name-only"]:
            stdout = "".join(f"{path}\n" for path in diff_paths)
            return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr="")
        return inner(argv)

    return run


def test_verify_reduced_evidence_only_when_safe_and_daily(monkeypatch, tmp_path: Path) -> None:
    scope = _scope()
    from scripts.premerge_full_suite_gate import (
        CANONICAL_FULL_SUITE_CMD,
        verify_premerge_gate,
    )

    excluded = scope.load_excluded_tests(_repo_root())
    command = " ".join(scope.build_reduced_command(CANONICAL_FULL_SUITE_CMD, excluded))
    monkeypatch.setattr(scope, "find_main_full_suite_pass", lambda *a, **k: {"executed_at": "now"})
    evidence_path = tmp_path / "reduced.json"
    evidence_path.write_text(
        json.dumps(
            {
                "suite": "full",
                "target": "tests/",
                "scope": "reduced",
                "command": command,
                "commit": BRANCH_SHA,
                "tree": MERGE_TREE,
                "exit_code": 0,
                "summary": "10 passed in 1.0s",
            }
        ),
        encoding="utf-8",
    )
    ok_code, ok_message = verify_premerge_gate(
        evidence_path=evidence_path,
        runner=_verify_runner(["docs/note.md"]),
        no_reuse=True,
    )
    assert ok_code == 0, ok_message

    sensitive_code, sensitive_message = verify_premerge_gate(
        evidence_path=evidence_path,
        runner=_verify_runner(["scripts/orca_merge_chain.py"]),
        no_reuse=True,
    )
    assert sensitive_code == 1
    assert "조율 도구" in sensitive_message

    monkeypatch.setattr(scope, "find_main_full_suite_pass", lambda *a, **k: None)
    daily_code, daily_message = verify_premerge_gate(
        evidence_path=evidence_path,
        runner=_verify_runner(["docs/note.md"]),
        no_reuse=True,
    )
    assert daily_code == 1
    assert "24시간" in daily_message

    full_label_path = tmp_path / "mislabeled.json"
    payload = json.loads(evidence_path.read_text(encoding="utf-8"))
    payload["scope"] = "full"
    full_label_path.write_text(json.dumps(payload), encoding="utf-8")
    wrong_code, wrong_message = verify_premerge_gate(
        evidence_path=full_label_path,
        runner=_verify_runner(["docs/note.md"]),
        no_reuse=True,
    )
    assert wrong_code == 1
    assert "전량 테스트 증거가 아닙니다" in wrong_message


def test_batch_reduced_evidence_rejects_any_step_touching_orchestration_tool(
    monkeypatch, tmp_path: Path
) -> None:
    scope = _scope()
    from scripts.premerge_full_suite_gate import (
        CANONICAL_FULL_SUITE_CMD,
        _verify_batch_evidence,
    )

    excluded = scope.load_excluded_tests(_repo_root())
    command = " ".join(scope.build_reduced_command(CANONICAL_FULL_SUITE_CMD, excluded))
    monkeypatch.setattr(scope, "find_main_full_suite_pass", lambda *a, **k: {"executed_at": "now"})

    diffs = {
        (BASE_TREE, STEP1_TREE): ["scripts/orca_merge_chain.py"],
        (STEP1_TREE, STEP2_TREE): ["scripts/orca_merge_chain.py"],
        (STEP2_TREE, STEP3_TREE): ["docs/note.md"],
    }
    from tests.test_premerge_full_suite_gate import make_mock_runner

    inner = make_mock_runner(branch="main", merge_head=STEP2_SHA, head_sha=BASE_SHA)
    evidence = {
        "kind": "batch",
        "suite": "full",
        "target": "tests/",
        "scope": "reduced",
        "command": command,
        "exit_code": 0,
        "worktree_clean": True,
        "base_tree": BASE_TREE,
        "final_tree": STEP2_TREE,
        "branches": ["feature/a", "feature/b"],
        "steps": [
            {"branch": "feature/a", "merge_head": STEP1_SHA, "tree": STEP1_TREE},
            {"branch": "feature/b", "merge_head": STEP2_SHA, "tree": STEP2_TREE},
        ],
        "commit": STEP2_SHA,
    }

    def run(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        argv = list(cmd)
        if argv == ["git", "rev-parse", "HEAD^{tree}"]:
            return subprocess.CompletedProcess(argv, 0, stdout=f"{STEP1_TREE}\n", stderr="")
        if argv[:3] == ["git", "diff", "--name-only"]:
            key = (argv[3], argv[4])
            stdout = "".join(f"{path}\n" for path in diffs.get(key, []))
            return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr="")
        return inner(argv)

    code, message = _verify_batch_evidence(
        evidence, STEP2_SHA, STEP2_TREE, run, target_branch="main"
    )
    assert code == 1
    assert "조율 도구" in message


def test_batch_publish_preserves_reduced_scope_and_rejects_missing_ignore(
    monkeypatch, tmp_path: Path
) -> None:
    from scripts import orca_merge_chain as chain

    evidence_dir = tmp_path / "state"
    evidence_dir.mkdir()
    evidence_file = evidence_dir / "batch.json"
    base_plan = {
        "steps": [{"commit": "e" * 40}],
        "evidence_plan": {
            "base": "main",
            "base_tree": BASE_TREE,
            "branches": ["feature/a"],
            "steps": [{"branch": "feature/a", "merge_head": BRANCH_SHA, "tree": MERGE_TREE}],
            "final_tree": MERGE_TREE,
        },
        "evidence": {
            "suite": "full",
            "target": "tests/",
            "scope": "reduced",
            "command": "uv run pytest tests/ -q -m not data_assets --ignore=tests/x.py",
            "base": "main",
            "base_tree": BASE_TREE,
            "branches": ["feature/a"],
            "steps": [{"branch": "feature/a", "merge_head": BRANCH_SHA, "tree": MERGE_TREE}],
            "final_tree": MERGE_TREE,
            "tree": MERGE_TREE,
            "exit_code": 0,
            "worktree_clean": True,
        },
    }
    monkeypatch.setattr(chain, "_batch_evidence_path", lambda repo: evidence_file)
    result = chain._publish_batch_evidence(tmp_path, base_plan)
    assert result == str(evidence_file)
    published = json.loads(evidence_file.read_text(encoding="utf-8"))
    assert published["scope"] == "reduced"
    assert "--ignore=tests/x.py" in published["command"]

    broken_plan = dict(base_plan)
    broken_plan["evidence"] = dict(base_plan["evidence"])
    broken_plan["evidence"]["command"] = "uv run pytest tests/ -q -m not data_assets"
    with pytest.raises(chain.ChainError) as exc_info:
        chain._publish_batch_evidence(tmp_path, broken_plan)
    assert "ignore" in exc_info.value.detail.lower()
