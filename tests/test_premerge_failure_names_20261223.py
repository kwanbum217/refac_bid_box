"""병합 전 전량 시험 실패 기록 보존 회귀 시험(2026-12-23).

전량 시험이 실패하면 실패한 시험 이름과 첫 오류 메시지를 주 저장소의
.cache/premerge_failures/ 에 조사용으로 남깁니다. 단일 병합과 묶음 병합 두 경로를
확인하며, 비밀값 가림과 최근 50개 유지, 저장 실패 시에도 판정 불변을 검증합니다.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

RECORD_NAME_RE = re.compile(r"\d{8}T\d{12}Z_[0-9a-f]{8}\.json")


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(  # noqa: S603 - 시험용 고정 인자 목록으로 git 만 실행합니다
        ["git", *args],  # noqa: S607 - 시스템 git 을 찾아 실행합니다
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return proc


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    (repo / "docs").mkdir()
    (repo / "docs" / "note.md").write_text("note\n", encoding="utf-8")
    _git(repo, "add", "docs/note.md")
    _git(repo, "commit", "-m", "docs: 초기 문서")
    return repo


def _runner_with_pytest(stdout: str, exit_code: int):
    from scripts import premerge_full_suite_gate as gate

    def run(cmd):
        argv = list(cmd)
        if argv[:3] == ["uv", "run", "pytest"]:
            return subprocess.CompletedProcess(argv, exit_code, stdout=stdout, stderr="")
        return gate.run_process(argv)

    return run


def _failure_records(repo: Path) -> list[Path]:
    records_dir = repo / ".cache" / "premerge_failures"
    if not records_dir.is_dir():
        return []
    return sorted(records_dir.glob("*.json"))


def test_single_merge_failure_keeps_names_and_masks_secrets(tmp_path: Path, monkeypatch) -> None:
    from scripts.premerge_full_suite_gate import record_evidence

    repo = _init_repo(tmp_path)
    monkeypatch.chdir(repo)
    head_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    tree_sha = _git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()

    lines = [f"log line {index}" for index in range(250)]
    lines.extend(
        [
            "FAILED tests/test_x.py::test_alpha - AssertionError: boom API_TOKEN=supersecret123",
            "ERROR tests/test_z.py::test_beta - RuntimeError: postgres://dbuser:dbpass@db.example/app",
            "https://ghp_user:ghp_secret@example.com/repo",
            "GITHUB_WEBHOOK=https://hooks.example/abc",
            "PASSWORD=hunter2",
            "1 failed, 1 error, 5 passed in 2.00s",
        ]
    )
    stdout = "\n".join(lines)

    code, message = record_evidence(
        evidence_path=tmp_path / "evidence.json",
        runner=_runner_with_pytest(stdout, 1),
        no_reuse=True,
    )
    assert code == 1
    assert "tests/test_x.py::test_alpha" in message

    records = _failure_records(repo)
    assert len(records) == 1, records
    record_path = records[0]
    assert RECORD_NAME_RE.fullmatch(record_path.name), record_path.name
    assert record_path.name.split("_", 1)[1].startswith(tree_sha[:8])

    data = json.loads(record_path.read_text(encoding="utf-8"))
    assert data["command"] == "uv run pytest tests/ -q -m not data_assets"
    assert data["branches"] == ["main"]
    assert data["merge_heads"] == [head_sha]
    assert data["final_tree"] == tree_sha
    assert data["failed"] == 2
    assert data["passed"] == 5
    assert "tests/test_x.py::test_alpha" in data["failed_tests"]
    assert "tests/test_z.py::test_beta" in data["failed_tests"]
    assert "AssertionError: boom" in data["failed_test_messages"]["tests/test_x.py::test_alpha"]
    assert len(data["output_tail"]) == 200
    assert data["output_tail"][0] == "log line 56"
    assert data["output_tail"][-1] == "1 failed, 1 error, 5 passed in 2.00s"

    raw = record_path.read_text(encoding="utf-8")
    for secret in [
        "supersecret123",
        "dbuser",
        "dbpass",
        "ghp_secret",
        "hooks.example/abc",
        "hunter2",
    ]:
        assert secret not in raw
    assert "***" in raw


def test_single_merge_pass_creates_no_failure_record(tmp_path: Path, monkeypatch) -> None:
    from scripts.premerge_full_suite_gate import record_evidence

    repo = _init_repo(tmp_path)
    monkeypatch.chdir(repo)

    code, _ = record_evidence(
        evidence_path=tmp_path / "evidence.json",
        runner=_runner_with_pytest("5 passed in 0.10s", 0),
        no_reuse=True,
    )
    assert code == 0
    assert not (repo / ".cache" / "premerge_failures").exists()


def test_failure_record_save_error_keeps_verdict_and_reports_once(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from scripts.premerge_full_suite_gate import record_evidence

    repo = _init_repo(tmp_path)
    monkeypatch.chdir(repo)
    cache = repo / ".cache"
    cache.mkdir()
    (cache / "premerge_failures").write_text("blocker\n", encoding="utf-8")

    stdout = (
        "FAILED tests/test_x.py::test_alpha - AssertionError: boom\n1 failed, 1 passed in 1.00s\n"
    )
    code, message = record_evidence(
        evidence_path=tmp_path / "evidence.json",
        runner=_runner_with_pytest(stdout, 1),
        no_reuse=True,
    )
    assert code == 1
    assert "실패 상태입니다" in message
    assert "tests/test_x.py::test_alpha" in message
    stderr_lines = [
        line for line in capsys.readouterr().err.splitlines() if "실패 기록 저장 실패" in line
    ]
    assert len(stderr_lines) == 1


def test_failure_records_keep_recent_50_and_preserve_other_files(
    tmp_path: Path, monkeypatch
) -> None:
    from scripts.premerge_full_suite_gate import record_evidence

    repo = _init_repo(tmp_path)
    monkeypatch.chdir(repo)
    records_dir = repo / ".cache" / "premerge_failures"
    records_dir.mkdir(parents=True)
    for index in range(60):
        old_name = f"20000101T000000{index:06d}Z_{index:08x}.json"
        (records_dir / old_name).write_text("{}", encoding="utf-8")
    unrelated = records_dir / "notes.txt"
    unrelated.write_text("keep\n", encoding="utf-8")
    odd_name = records_dir / "20000101T000000000000Z_deadbee.json"
    odd_name.write_text("keep\n", encoding="utf-8")

    stdout = "FAILED tests/test_x.py::test_alpha - AssertionError: boom\n1 failed in 1.00s"
    code, _ = record_evidence(
        evidence_path=tmp_path / "evidence.json",
        runner=_runner_with_pytest(stdout, 1),
        no_reuse=True,
    )
    assert code == 1

    names = sorted(item.name for item in records_dir.iterdir())
    matching = [name for name in names if RECORD_NAME_RE.fullmatch(name)]
    assert len(matching) == 50
    assert odd_name.exists()
    assert unrelated.exists()
    assert (records_dir / "20000101T000000000059Z_0000003b.json").exists()
    assert not (records_dir / "20000101T000000000010Z_0000000a.json").exists()


def test_failure_record_in_linked_worktree_stays_in_main_repo(tmp_path: Path, monkeypatch) -> None:
    from scripts.premerge_full_suite_gate import record_evidence

    repo = _init_repo(tmp_path)
    worktree = tmp_path / "wt"
    _git(repo, "worktree", "add", "-b", "feature/wt", str(worktree))
    monkeypatch.chdir(worktree)

    stdout = "FAILED tests/test_wt.py::test_wt - AssertionError: wt boom\n1 failed in 1.00s"
    code, _ = record_evidence(
        evidence_path=tmp_path / "wt_evidence.json",
        runner=_runner_with_pytest(stdout, 1),
        no_reuse=True,
    )
    assert code == 1
    records = _failure_records(repo)
    assert len(records) == 1, records
    assert not (worktree / ".cache" / "premerge_failures").exists()


def test_batch_merge_failure_record_keeps_steps_and_names(tmp_path: Path, monkeypatch) -> None:
    from scripts.premerge_full_suite_gate import record_batch_evidence

    repo = _init_repo(tmp_path)
    monkeypatch.chdir(repo)
    tree_sha = _git(repo, "rev-parse", "HEAD^{tree}").stdout.strip()
    branch_a = "a" * 40
    branch_b = "b" * 40
    plan = {
        "base": "main",
        "base_tree": tree_sha,
        "final_tree": tree_sha,
        "steps": [
            {"branch": "feat/a", "merge_head": branch_a, "tree": tree_sha},
            {"branch": "fix/b", "merge_head": branch_b, "tree": tree_sha},
        ],
    }
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")

    stdout = (
        "FAILED tests/test_batch.py::test_one - AssertionError: batch boom API_KEY=zzz999\n"
        "1 failed, 2 passed in 0.20s\n"
    )
    code, message = record_batch_evidence(
        plan_path=plan_path,
        evidence_path=tmp_path / "batch_evidence.json",
        runner=_runner_with_pytest(stdout, 1),
        no_reuse=True,
    )
    assert code == 1
    assert "tests/test_batch.py::test_one" in message

    records = _failure_records(repo)
    assert len(records) == 1, records
    assert RECORD_NAME_RE.fullmatch(records[0].name)
    raw = records[0].read_text(encoding="utf-8")
    data = json.loads(raw)
    assert data["branches"] == ["feat/a", "fix/b"]
    assert data["merge_heads"] == [branch_a, branch_b]
    assert data["final_tree"] == tree_sha
    assert data["failed"] == 1
    assert "tests/test_batch.py::test_one" in data["failed_tests"]
    assert (
        "AssertionError: batch boom"
        in data["failed_test_messages"]["tests/test_batch.py::test_one"]
    )
    assert "zzz999" not in raw
    assert "***" in raw
