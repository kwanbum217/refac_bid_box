"""게이트 14 Astra 승인 판정과 병합 차단 시험."""

from __future__ import annotations

import hashlib
import hmac
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent

ROLES_TEMPLATE = """astra:
  review:
    enabled: true
    path_patterns:
      db_schema_data:
        - "migrations/**"
      ml_feature_model:
        - "src/ml/features.py"
      auth_security:
        - "src/app/core/security.py"
"""

ROLES_DISABLED_TEMPLATE = """astra:
  review:
    enabled: false
    path_patterns:
      db_schema_data:
        - "migrations/**"
"""

VECTOR_PAYLOAD = {
    "schema": "ASTRA_GATE_VERDICT_V1",
    "reviewed_commit": "a" * 40,
    "base_commit": "b" * 40,
    "task_id": "task_vector",
    "model": "gpt-6.3-astra",
    "effort": "high",
    "verdict": "approved",
    "blocking": [],
    "advisory": [{"file": "src/a.py", "line": 1, "claim": "확인", "evidence": "근거"}],
    "unverified": [],
    "wrong_if": [],
    "attempt": 1,
    "decided_at": "2026-12-28T00:00:00Z",
}
VECTOR_KEY = b"0" * 64
VECTOR_SIGNATURE = "8eaac1eec0a88bf586694336d78ca0076fde93202e42cd1a41c6b252d820df9f"


def _run(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - 고정 인자 목록으로 시험용 명령만 실행합니다
        argv,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )


def _git(cwd: Path, *args: str) -> str:
    proc = _run(["git", *args], cwd)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return proc.stdout.strip()


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", ".")
    _git(repo, "commit", "--no-verify", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _init_repo(tmp_path: Path, roles_text: str = ROLES_TEMPLATE) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    roles_path = repo / "docs" / "orchestration" / "roles.yaml"
    roles_path.parent.mkdir(parents=True, exist_ok=True)
    roles_path.write_text(roles_text, encoding="utf-8")
    (repo / ".gitignore").write_text("data/\n.cache/\n", encoding="utf-8")
    (repo / "README.md").write_text("# 기준\n", encoding="utf-8")
    _commit(repo, "chore: 기준 커밋")
    _git(repo, "checkout", "-b", "feature")
    return repo


def _write_change(repo: Path, relative_path: str, content: str = "changed\n") -> str:
    target = repo / relative_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return _commit(repo, f"test: {relative_path} 변경")


def _branch_and_base_commit(repo: Path) -> tuple[str, str]:
    branch_commit = _git(repo, "rev-parse", "feature")
    base_commit = _git(repo, "merge-base", "main", "feature")
    return branch_commit, base_commit


def _sign(verdict: dict[str, Any], key: bytes) -> str:
    body = {name: value for name, value in verdict.items() if name != "signature"}
    payload = json.dumps(
        body,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def _verdict_payload(branch_commit: str, base_commit: str, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema": "ASTRA_GATE_VERDICT_V1",
        "reviewed_commit": branch_commit,
        "base_commit": base_commit,
        "task_id": "task_astra",
        "model": "gpt-6.3-astra",
        "effort": "high",
        "verdict": "approved",
        "blocking": [],
        "advisory": [],
        "unverified": [],
        "wrong_if": [],
        "attempt": 1,
        "decided_at": "2026-12-28T00:00:00Z",
    }
    payload.update(overrides)
    return payload


def _write_verdict(repo: Path, branch_commit: str, verdict: dict[str, Any]) -> Path:
    verdict_dir = repo / "data" / "orchestration" / "verdicts"
    verdict_dir.mkdir(parents=True, exist_ok=True)
    path = verdict_dir / f"{branch_commit}.json"
    path.write_text(json.dumps(verdict, ensure_ascii=False), encoding="utf-8")
    return path


def _sign_and_write(
    repo: Path,
    branch_commit: str,
    base_commit: str,
    **overrides: Any,
) -> tuple[Path, dict[str, Any]]:
    from scripts.orca_run_verification import _signing_key

    key = _signing_key(repo, create=True)
    assert key is not None
    verdict = _verdict_payload(branch_commit, base_commit, **overrides)
    verdict["signature"] = _sign(verdict, key)
    path = _write_verdict(repo, branch_commit, verdict)
    return path, verdict


def _evaluate(
    repo: Path,
    changed_files: list[str],
    rename_sources: list[str] | None = None,
    waiver: str | None = None,
) -> dict[str, Any]:
    from scripts.orchestration.astra_gate_check import evaluate_astra_merge_gate

    return evaluate_astra_merge_gate(
        repo=repo,
        base="main",
        branch="feature",
        changed_files=changed_files,
        rename_sources=rename_sources,
        waiver=waiver,
    )


def _write_capsule(tmp_path: Path, changed: list[str]) -> Path:
    capsule = tmp_path / "capsules" / "task_astra_gate" / "capsule.yaml"
    capsule.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "schema: ORCA_TASK_CAPSULE_V2",
        "tdd: exempt(Astra 게이트 통합 시험)",
        "allowed_write_files:",
        *[f'  - "{path}"' for path in changed],
        "verification_commands:",
        "  - uv run pytest tests/test_astra_merge_gate_20261228.py -q",
    ]
    capsule.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return capsule


def _stub_other_gates(monkeypatch: Any) -> None:
    import scripts.orca_level1_gate as gate

    def passing(name: str):
        def _stub(*_args: Any, **_kwargs: Any) -> Any:
            return gate.GateResult(
                name=name,
                status="pass",
                summary="시험 스텁",
                raw_data={},
                required=True,
            )

        return _stub

    monkeypatch.setattr(gate, "run_gate3_tests", passing("게이트 3 테스트"))
    monkeypatch.setattr(gate, "run_gate4_rules", passing("게이트 4 규칙 검증"))
    monkeypatch.setattr(gate, "run_gate4b_lint", passing("게이트 4b 린터"))
    monkeypatch.setattr(gate, "run_gate5_review_report", passing("게이트 5 리뷰 보고"))
    monkeypatch.setattr(gate, "run_gate6_worker_done", passing("게이트 6 worker_done 보고"))
    monkeypatch.setattr(gate, "run_gate7_gitignored", passing("게이트 7 gitignore 검증"))
    monkeypatch.setattr(gate, "run_gate8_commit_message", passing("게이트 8 커밋 메시지"))
    monkeypatch.setattr(
        gate, "run_gate9_forbidden_lockfiles", passing("게이트 9 금지 lockfile 검증")
    )
    monkeypatch.setattr(gate, "run_gate10_command_reality", passing("게이트 10 명령 실재성"))
    monkeypatch.setattr(gate, "run_gate11_fail_pass", passing(gate.GATE11_GATE_NAME))
    monkeypatch.setattr(gate, "run_gate12_rework_round_cap", passing(gate.GATE12_GATE_NAME))
    monkeypatch.setattr(gate, "run_gate13_precommit_recheck", passing(gate.GATE13_GATE_NAME))


def test_signature_vector_matches_shared_contract():
    from scripts.orchestration.astra_gate_check import compute_verdict_signature

    payload = {**VECTOR_PAYLOAD, "signature": "ignored"}
    assert compute_verdict_signature(payload, VECTOR_KEY) == VECTOR_SIGNATURE


def test_roles_yaml_patterns_match_tracked_files_and_three_domains():
    from scripts.orchestration.astra_gate_check import path_matches_pattern

    roles = yaml.safe_load(
        (PROJECT_ROOT / "docs" / "orchestration" / "roles.yaml").read_text(encoding="utf-8")
    )
    review = roles["astra"]["review"]
    assert review["enabled"] is True
    patterns_by_domain = review["path_patterns"]
    assert isinstance(patterns_by_domain, dict)
    assert set(patterns_by_domain) == {
        "db_schema_data",
        "ml_feature_model",
        "auth_security",
    }
    patterns = [pattern for entries in patterns_by_domain.values() for pattern in entries]
    assert patterns
    git_dir = PROJECT_ROOT / ".git"
    if git_dir.exists():
        proc = _run(["git", "ls-files", "-z"], PROJECT_ROOT)
        assert proc.returncode == 0
        tracked_files = [item for item in proc.stdout.split("\0") if item]
        for pattern in patterns:
            assert any(path_matches_pattern(tracked, pattern) for tracked in tracked_files), (
                f"패턴이 추적 파일과 맞지 않음: {pattern}"
            )
    else:
        for pattern in patterns:
            if pattern.endswith("/**"):
                prefix = PROJECT_ROOT / pattern[:-3]
                candidates = (
                    [p for p in prefix.rglob("*") if p.is_file()] if prefix.is_dir() else []
                )
            else:
                candidates = [p for p in PROJECT_ROOT.glob(pattern) if p.is_file()]
            relative = [
                str(path.relative_to(PROJECT_ROOT)).replace("\\", "/") for path in candidates
            ]
            assert any(path_matches_pattern(rel, pattern) for rel in relative), (
                f"패턴이 파일과 맞지 않음: {pattern}"
            )
    assert not any(path_matches_pattern("src/ml/monitoring.py", pattern) for pattern in patterns)


def test_gate14_missing_verdict_fails_and_names_file_and_command(tmp_path: Path):
    repo = _init_repo(tmp_path)
    _write_change(repo, "migrations/0002_change.py")

    result = _evaluate(repo, ["migrations/0002_change.py"])

    assert result["status"] == "fail"
    assert result["required"] is True
    assert "migrations/0002_change.py" in "\n".join(result["details"])
    assert "uv run python scripts/orchestration/astra_run.py gate" in "\n".join(result["details"])
    assert "migrations/0002_change.py" in result["raw_data"]["matched_files"]


def test_gate14_passes_with_approved_signed_verdict(tmp_path: Path):
    repo = _init_repo(tmp_path)
    branch_commit = _write_change(repo, "src/app/core/security.py")
    _, base_commit = _branch_and_base_commit(repo)
    _sign_and_write(repo, branch_commit, base_commit)

    result = _evaluate(repo, ["src/app/core/security.py"])

    assert result["status"] == "pass"
    assert result["required"] is True
    assert result["raw_data"]["reviewed_commit"] == branch_commit
    assert result["raw_data"]["base_commit"] == base_commit


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("verdict", "blocked"),
        ("blocking", [{"file": "src/a.py", "line": 1, "claim": "x", "evidence": "y"}]),
        ("advisory", [{"file": "src/a.py", "line": 2, "claim": "x", "evidence": "y"}]),
        ("reviewed_commit", "c" * 40),
        ("base_commit", "d" * 40),
        ("decided_at", "2026-12-29T00:00:00Z"),
    ],
)
def test_gate14_rejects_tampered_verdict_fields(tmp_path: Path, field: str, value: Any):
    repo = _init_repo(tmp_path)
    branch_commit = _write_change(repo, "migrations/0002_change.py")
    _, base_commit = _branch_and_base_commit(repo)
    _, verdict = _sign_and_write(repo, branch_commit, base_commit)
    original_signature = verdict["signature"]
    tampered = {**verdict, field: value, "signature": original_signature}
    _write_verdict(repo, branch_commit, tampered)

    result = _evaluate(repo, ["migrations/0002_change.py"])

    assert result["status"] == "fail"
    assert result["required"] is True


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("advisory", [{"file": "src/a.py", "line": 9, "claim": "변조", "evidence": "변조"}]),
        ("decided_at", "2027-01-01T00:00:00Z"),
    ],
)
def test_gate14_tamper_fails_signature_verification(tmp_path: Path, field: str, value: Any):
    repo = _init_repo(tmp_path)
    branch_commit = _write_change(repo, "migrations/0002_change.py")
    _, base_commit = _branch_and_base_commit(repo)
    _, verdict = _sign_and_write(repo, branch_commit, base_commit)
    tampered = {**verdict, field: value}
    _write_verdict(repo, branch_commit, tampered)

    result = _evaluate(repo, ["migrations/0002_change.py"])

    assert result["status"] == "fail"
    assert "서명" in result["raw_data"]["reason"]


def test_gate14_rejects_unknown_field_and_missing_key(tmp_path: Path):
    from scripts.orca_run_verification import _signing_key

    repo = _init_repo(tmp_path)
    branch_commit = _write_change(repo, "migrations/0002_change.py")
    _, base_commit = _branch_and_base_commit(repo)
    path, verdict = _sign_and_write(repo, branch_commit, base_commit)
    extra = {**verdict, "severe": "extra"}
    key = _signing_key(repo, create=False)
    assert key is not None
    extra["signature"] = _sign(extra, key)
    path.write_text(json.dumps(extra), encoding="utf-8")

    result = _evaluate(repo, ["migrations/0002_change.py"])
    assert result["status"] == "fail"
    assert "계약에 없는 필드" in result["raw_data"]["reason"]

    _write_verdict(repo, branch_commit, verdict)
    key_path = repo / ".git" / "orca_verification_records.key"
    assert key_path.is_file()
    key_path.unlink()
    result = _evaluate(repo, ["migrations/0002_change.py"])
    assert result["status"] == "fail"
    assert "서명 키" in result["raw_data"]["reason"]


def test_gate14_disabled_in_base_is_skipped(tmp_path: Path):
    repo = _init_repo(tmp_path, ROLES_DISABLED_TEMPLATE)
    branch_commit = _write_change(repo, "migrations/0002_change.py")
    roles_path = repo / "docs" / "orchestration" / "roles.yaml"
    roles_path.write_text(ROLES_TEMPLATE, encoding="utf-8")
    _commit(repo, "test: 역할 설정 변경")
    assert branch_commit

    result = _evaluate(repo, ["migrations/0002_change.py"])

    assert result["status"] == "skipped"
    assert result["required"] is False
    assert "꺼짐" in result["summary"]


def test_gate14_branch_cannot_disable_or_remove_base_patterns(tmp_path: Path):
    repo = _init_repo(tmp_path)
    _write_change(repo, "migrations/0002_change.py")
    roles_path = repo / "docs" / "orchestration" / "roles.yaml"
    roles_path.write_text(
        "astra:\n  review:\n    enabled: false\n    path_patterns: {}\n",
        encoding="utf-8",
    )
    _commit(repo, "test: 역할 설정 우회 시도")

    result = _evaluate(repo, ["migrations/0002_change.py", "docs/orchestration/roles.yaml"])

    assert result["status"] == "fail"
    assert result["required"] is True
    assert "migrations/0002_change.py" in result["raw_data"]["matched_files"]


def test_gate14_uses_branch_patterns_when_base_has_none(tmp_path: Path):
    repo = _init_repo(
        tmp_path,
        "astra:\n  review:\n    enabled: true\n",
    )
    roles_path = repo / "docs" / "orchestration" / "roles.yaml"
    roles_path.write_text(ROLES_TEMPLATE, encoding="utf-8")
    _commit(repo, "test: 패턴 추가")
    _write_change(repo, "src/ml/features.py")

    result = _evaluate(repo, ["src/ml/features.py", "docs/orchestration/roles.yaml"])

    assert result["status"] == "fail"
    assert result["required"] is True
    assert "src/ml/features.py" in result["raw_data"]["matched_files"]


def test_gate14_docs_only_branch_is_skipped(tmp_path: Path):
    repo = _init_repo(tmp_path)
    _write_change(repo, "docs/guide.md", "# 안내\n")

    result = _evaluate(repo, ["docs/guide.md"])

    assert result["status"] == "skipped"
    assert result["required"] is False
    assert result["raw_data"]["matched_files"] == []


def test_gate14_targets_deleted_and_renamed_paths(tmp_path: Path):
    repo = _init_repo(tmp_path)
    migrations = repo / "migrations" / "0001_initial.py"
    migrations.parent.mkdir(parents=True, exist_ok=True)
    migrations.write_text("# 초기\n", encoding="utf-8")
    _commit(repo, "chore: 기준 마이그레이션")
    _git(repo, "rm", "migrations/0001_initial.py")
    _git(repo, "commit", "--no-verify", "-m", "test: 삭제")

    deleted = _evaluate(repo, ["migrations/0001_initial.py"])
    assert deleted["status"] == "fail"
    assert "migrations/0001_initial.py" in deleted["raw_data"]["matched_files"]

    _git(repo, "checkout", "main")
    _git(repo, "checkout", "-B", "feature")
    migrations.parent.mkdir(parents=True, exist_ok=True)
    migrations.write_text("# 초기\n", encoding="utf-8")
    _commit(repo, "chore: 마이그레이션 복원")
    _git(repo, "mv", "migrations/0001_initial.py", "docs/moved.txt")
    _git(repo, "commit", "--no-verify", "-m", "test: 이름 변경")

    renamed = _evaluate(
        repo,
        ["docs/moved.txt"],
        rename_sources=["migrations/0001_initial.py"],
    )
    assert renamed["status"] == "fail"
    assert "migrations/0001_initial.py" in renamed["raw_data"]["matched_files"]


def test_gate14_verdict_stays_valid_when_main_advances_without_merge_base_change(
    tmp_path: Path,
):
    repo = _init_repo(tmp_path)
    branch_commit = _write_change(repo, "migrations/0002_change.py")
    _, base_commit = _branch_and_base_commit(repo)
    _sign_and_write(repo, branch_commit, base_commit)

    _git(repo, "checkout", "main")
    (repo / "docs").mkdir(exist_ok=True)
    (repo / "docs" / "main_only.md").write_text("# main\n", encoding="utf-8")
    _commit(repo, "docs: 기준 브랜치 문서 추가")
    _git(repo, "checkout", "feature")

    valid = _evaluate(repo, ["migrations/0002_change.py"])
    assert valid["status"] == "pass"

    _write_change(repo, "migrations/0003_later.py")
    stale = _evaluate(repo, ["migrations/0002_change.py", "migrations/0003_later.py"])
    assert stale["status"] == "fail"
    assert "migrations/0003_later.py" in "\n".join(stale["details"])


def test_gate14_old_base_commit_mismatch_fails(tmp_path: Path):
    repo = _init_repo(tmp_path)
    branch_commit = _write_change(repo, "migrations/0002_change.py")
    _, base_commit = _branch_and_base_commit(repo)
    _sign_and_write(repo, branch_commit, base_commit)

    result = _evaluate(repo, ["migrations/0002_change.py"])
    assert result["status"] == "pass"

    _git(repo, "checkout", "main")
    (repo / "README.md").write_text("# 기준 변경\n", encoding="utf-8")
    new_base = _commit(repo, "chore: main 변경")
    _git(repo, "checkout", "feature")
    _git(repo, "rebase", "main")
    new_branch = _git(repo, "rev-parse", "feature")
    assert new_base
    from scripts.orca_run_verification import _signing_key

    key = _signing_key(repo, create=True)
    assert key is not None
    # merge-base 는 new_base 이므로 다른 40자리 해시를 넣어 불일치를 만든다.
    verdict = _verdict_payload(new_branch, "e" * 40)
    verdict["signature"] = _sign(verdict, key)
    _write_verdict(repo, new_branch, verdict)

    mismatch = _evaluate(repo, ["migrations/0002_change.py"])
    assert mismatch["status"] == "fail"
    assert "base_commit" in mismatch["raw_data"]["reason"]


def test_gate14_reads_verdicts_from_main_repo_in_linked_worktree(tmp_path: Path):
    repo = _init_repo(tmp_path)
    branch_commit = _write_change(repo, "migrations/0002_change.py")
    _, base_commit = _branch_and_base_commit(repo)
    _git(repo, "checkout", "main")
    worktree = tmp_path / "wt"
    _git(repo, "worktree", "add", str(worktree), "feature")
    _sign_and_write(repo, branch_commit, base_commit)

    from scripts.orchestration.astra_gate_check import evaluate_astra_merge_gate

    result = evaluate_astra_merge_gate(
        repo=worktree,
        base="main",
        branch="feature",
        changed_files=["migrations/0002_change.py"],
    )

    assert result["status"] == "pass"
    assert str(repo) in result["raw_data"]["verdict_path"]


def test_gate14_broken_config_or_unreadable_git_fails_closed(tmp_path: Path):
    repo = _init_repo(tmp_path, "astra:\n  review:\n    path_patterns: [broken\n")
    _write_change(repo, "migrations/0002_change.py")

    broken = _evaluate(repo, ["migrations/0002_change.py"])
    assert broken["status"] == "fail"
    assert broken["required"] is True

    not_git = tmp_path / "plain"
    not_git.mkdir()
    unreadable = _evaluate(not_git, ["migrations/0002_change.py"])
    assert unreadable["status"] == "fail"
    assert unreadable["required"] is True


def test_gate14_waiver_passes_and_records_reason_in_evidence(tmp_path: Path, monkeypatch: Any):
    import scripts.orca_level1_gate as gate

    repo = _init_repo(tmp_path)
    branch_commit = _write_change(repo, "migrations/0002_change.py")
    _, base_commit = _branch_and_base_commit(repo)
    assert branch_commit
    assert base_commit

    direct = _evaluate(repo, ["migrations/0002_change.py"], waiver="사용자 승인 긴급 수정")
    assert direct["status"] == "pass"
    assert direct["raw_data"]["waiver"] == "사용자 승인 긴급 수정"

    _stub_other_gates(monkeypatch)
    capsule = _write_capsule(tmp_path, ["migrations/0002_change.py"])
    code, output = gate.run_level1_gate(
        base="main",
        branch="feature",
        repo=repo,
        capsule=capsule,
        strict=True,
        record_evidence=True,
        astra_waiver="사용자 승인 긴급 수정",
        as_json=True,
    )
    data = json.loads(output)
    assert code == 0, output
    gate14 = data["gates"]["gate14_astra_review"]
    assert gate14["status"] == "pass"
    assert gate14["waiver"] == "사용자 승인 긴급 수정"
    evidence = json.loads(
        (repo / ".cache" / "level1_strict_evidence.json").read_text(encoding="utf-8")
    )
    assert evidence["astra_waiver"] == "사용자 승인 긴급 수정"
    assert evidence["astra_review"]["raw_data"]["waiver"] == "사용자 승인 긴급 수정"


def test_gate14_runs_inside_level1_gate_and_blocks_missing_verdict(
    tmp_path: Path, monkeypatch: Any
):
    import scripts.orca_level1_gate as gate

    repo = _init_repo(tmp_path)
    _write_change(repo, "migrations/0002_change.py")
    _stub_other_gates(monkeypatch)
    capsule = _write_capsule(tmp_path, ["migrations/0002_change.py"])

    code, output = gate.run_level1_gate(
        base="main",
        branch="feature",
        repo=repo,
        capsule=capsule,
        strict=True,
        as_json=True,
    )
    data = json.loads(output)
    assert code == 1
    assert data["verdict"] == "fail"
    gate14 = data["gates"]["gate14_astra_review"]
    assert gate14["status"] == "fail"
    assert gate14["required"] is True
    assert "migrations/0002_change.py" in "\n".join(gate14["details"])
    assert "uv run python scripts/orchestration/astra_run.py gate" in "\n".join(gate14["details"])


def test_gate14_cli_waiver_option_and_help_mentions_user_approval(capsys: Any):
    import scripts.orca_level1_gate as gate

    args = gate.parse_arguments(["--astra-waiver", "사용자 승인 사유"])
    assert args.astra_waiver == "사용자 승인 사유"
    with pytest.raises(SystemExit):
        gate.parse_arguments(["--help"])
    help_text = capsys.readouterr().out
    assert "--astra-waiver" in help_text
    assert "사용자 승인" in help_text


def test_gate14_roles_show_failure_fails_closed(tmp_path: Path, monkeypatch: Any):
    from scripts.orchestration import astra_gate_check

    repo = _init_repo(tmp_path)
    _write_change(repo, "migrations/0002_change.py")
    original = astra_gate_check._run_git

    def failing_show(repo_arg: Path, args: list[str]) -> tuple[int, str, str, bool]:
        if args and args[0] == "show" and "roles.yaml" in args[-1]:
            return 128, "", "fatal: unable to read roles.yaml", False
        return original(repo_arg, args)

    monkeypatch.setattr(astra_gate_check, "_run_git", failing_show)

    result = _evaluate(repo, ["migrations/0002_change.py"])

    assert result["status"] == "fail"
    assert result["required"] is True
    assert "roles.yaml" in result["raw_data"]["reason"]


def test_gate14_roles_presence_check_failure_fails_closed(tmp_path: Path, monkeypatch: Any):
    from scripts.orchestration import astra_gate_check

    repo = _init_repo(tmp_path)
    _write_change(repo, "migrations/0002_change.py")
    original = astra_gate_check._run_git

    def failing_ls_tree(repo_arg: Path, args: list[str]) -> tuple[int, str, str, bool]:
        if args and args[0] == "ls-tree":
            return 128, "", "fatal: bad commit", False
        return original(repo_arg, args)

    monkeypatch.setattr(astra_gate_check, "_run_git", failing_ls_tree)

    result = _evaluate(repo, ["migrations/0002_change.py"])

    assert result["status"] == "fail"
    assert result["required"] is True
    assert "roles.yaml" in result["raw_data"]["reason"]


def test_gate14_self_exempt_when_roles_present_without_any_patterns(tmp_path: Path):
    repo = _init_repo(tmp_path, "astra:\n  review:\n    enabled: true\n")
    _write_change(repo, "migrations/0002_change.py")

    result = _evaluate(repo, ["migrations/0002_change.py"])

    assert result["status"] == "fail"
    assert result["required"] is True
    assert result["raw_data"].get("self_exempt") is True


def test_gate14_self_exempt_when_branch_deletes_roles_without_base_patterns(tmp_path: Path):
    repo = _init_repo(tmp_path, "astra:\n  review:\n    enabled: true\n")
    (repo / "docs" / "orchestration" / "roles.yaml").unlink()
    _commit(repo, "test: 역할 설정 삭제")
    _write_change(repo, "migrations/0002_change.py")

    result = _evaluate(repo, ["migrations/0002_change.py"])

    assert result["status"] == "fail"
    assert result["required"] is True
    assert result["raw_data"].get("self_exempt") is True


def test_gate14_branch_new_disabled_roles_without_base_roles_is_skipped(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    (repo / "README.md").write_text("# 기준\n", encoding="utf-8")
    _commit(repo, "chore: 기준 커밋")
    _git(repo, "checkout", "-b", "feature")
    roles_path = repo / "docs" / "orchestration" / "roles.yaml"
    roles_path.parent.mkdir(parents=True, exist_ok=True)
    roles_path.write_text(
        "astra:\n  review:\n    enabled: false\n    path_patterns:\n"
        '      db_schema_data:\n        - "migrations/**"\n',
        encoding="utf-8",
    )
    _commit(repo, "test: 비활성 역할 설정 추가")
    _write_change(repo, "migrations/0002_change.py")

    result = _evaluate(
        repo,
        ["migrations/0002_change.py", "docs/orchestration/roles.yaml"],
    )

    assert result["status"] == "fail"
    assert result["required"] is True
    assert "migrations/0002_change.py" in result["raw_data"]["matched_files"]


def test_gate14_branch_new_disabled_roles_without_patterns_is_self_exempt_fail(
    tmp_path: Path,
):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    (repo / "README.md").write_text("# 기준\n", encoding="utf-8")
    _commit(repo, "chore: 기준 커밋")
    _git(repo, "checkout", "-b", "feature")
    roles_path = repo / "docs" / "orchestration" / "roles.yaml"
    roles_path.parent.mkdir(parents=True, exist_ok=True)
    roles_path.write_text(
        "astra:\n  review:\n    enabled: false\n",
        encoding="utf-8",
    )
    _commit(repo, "test: 비활성 역할 설정 추가")
    _write_change(repo, "migrations/0002_change.py")

    result = _evaluate(
        repo,
        ["migrations/0002_change.py", "docs/orchestration/roles.yaml"],
    )

    assert result["status"] == "fail"
    assert result["required"] is True
    assert result["raw_data"].get("self_exempt") is True


def test_gate14_no_roles_in_either_commit_is_skipped(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    (repo / "README.md").write_text("# 기준\n", encoding="utf-8")
    _commit(repo, "chore: 기준 커밋")
    _git(repo, "checkout", "-b", "feature")
    _write_change(repo, "migrations/0002_change.py")

    result = _evaluate(repo, ["migrations/0002_change.py"])

    assert result["status"] == "skipped"
    assert result["required"] is False


def test_gate14_strict_without_capsule_fails_without_recording_evidence(
    tmp_path: Path, monkeypatch: Any
):
    import scripts.orca_level1_gate as gate

    repo = _init_repo(tmp_path)
    _write_change(repo, "migrations/0002_change.py")
    _stub_other_gates(monkeypatch)

    code, output = gate.run_level1_gate(
        base="main",
        branch="feature",
        repo=repo,
        capsule=None,
        strict=True,
        record_evidence=True,
        as_json=True,
    )

    data = json.loads(output)
    assert code == 1
    assert data["verdict"] == "fail"
    assert data["evidence"]["recorded"] is False
    assert not (repo / ".cache" / "level1_strict_evidence.json").exists()
