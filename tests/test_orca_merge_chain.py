"""Level 1 게이트 실패 JSON 보관과 Capsule·환경 정규화 회귀 시험(2026-12-21).

launchd 자동 병합이 게이트 실패 시 남기던 detail 한 줄 대신 게이트 JSON 전문을
주 저장소 .cache/merge_chain 에 보관하는지, 그리고 워크트리 orca.capsule 이
리뷰 Capsule 로 덮여 있어도 명시한 원 빌더 Capsule 을 사용하는지 확인합니다.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
MERGE_CHAIN = REPO_ROOT / "scripts" / "orca_merge_chain.py"

FAIL_GATE = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

log = Path(os.environ["FAKE_GATE_LOG"])
log.write_text(
    json.dumps({"argv": sys.argv[1:], "env": dict(os.environ)}, ensure_ascii=False),
    encoding="utf-8",
)
print(
    json.dumps(
        {
            "verdict": "fail",
            "exit_code": 1,
            "summary": "게이트 실패",
            "gates": {
                "gate2_scope": {
                    "status": "fail",
                    "summary": "허용 범위 초과 파일 5건 감지",
                    "details": ["초과 목록: a, b, c, d, e"],
                }
            },
        },
        ensure_ascii=False,
    )
)
"""

LEVEL1_OK_SCRIPT = """\
#!/usr/bin/env python3
import json

print(json.dumps({"verdict": "pass", "gates": {}}))
"""

FAIL_FULL_SUITE = """\
#!/usr/bin/env python3
import sys

print("1 failed in 0.10s")
sys.exit(1)
"""

FAKE_VALIDATE = """\
#!/usr/bin/env python3
print("통과")
"""


def _run(
    argv: list[str], cwd: Path, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - 고정 인자 목록으로 시험용 명령만 실행합니다
        argv,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
        env=env,
    )


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    proc = _run(["git", *args], cwd)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return proc


def _executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _fixture(tmp_path: Path, gate_body: str) -> dict[str, Any]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    _executable(repo / "scripts" / "orca_level1_gate.py", gate_body)
    _executable(repo / "scripts" / "premerge_full_suite_gate.py", FAIL_FULL_SUITE)
    _executable(repo / "scripts" / "validate_agent_rules.py", FAKE_VALIDATE)
    (repo / ".gitignore").write_text(".cache/\n.orca/\n__pycache__/\n.venv/\n", encoding="utf-8")
    (repo / "shared.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: 기준 커밋")

    worktree = tmp_path / "wt_fail"
    _git(repo, "worktree", "add", "-b", "feat/fail", str(worktree), "main")
    (worktree / "tests").mkdir()
    (worktree / "tests" / "test_fail.py").write_text(
        "def test_fail():\n    assert True\n", encoding="utf-8"
    )
    _git(worktree, "add", ".")
    _git(worktree, "commit", "-m", "test: 실패 경로 시험")

    wrong_capsule = worktree / ".orca" / "capsules" / "task_review" / "capsule.yaml"
    _executable(wrong_capsule, "schema: ORCA_TASK_CAPSULE_V2\nallowed_write_files:\n")
    _git(worktree, "config", "extensions.worktreeConfig", "true")
    _git(worktree, "config", "--worktree", "orca.capsule", str(wrong_capsule))

    correct_capsule = tmp_path / "capsules" / "task_builder" / "capsule.yaml"
    _executable(
        correct_capsule,
        'schema: ORCA_TASK_CAPSULE_V2\nallowed_write_files:\n  - "tests/test_fail.py"\n',
    )

    log = tmp_path / "gate_env.json"
    env = dict(os.environ)
    env.update(
        {
            "FAKE_GATE_LOG": str(log),
            "VIRTUAL_ENV": "/tmp/main-repo/.venv",
            "UV_RUN_RECURSION_DEPTH": "1",
            "GIT_DIR": "/tmp/other/.git",
            "PYTHONPATH": "/tmp/polluted",
            "LANG": "ko_KR.UTF-8",
        }
    )
    return {
        "repo": repo,
        "worktree": worktree,
        "correct_capsule": correct_capsule,
        "wrong_capsule": wrong_capsule,
        "log": log,
        "env": env,
    }


def _run_chain(fixture: dict[str, Any]) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    proc = _run(
        [
            sys.executable,
            str(MERGE_CHAIN),
            "--repo",
            str(fixture["repo"]),
            "--base",
            "main",
            "--capsule",
            str(fixture["correct_capsule"]),
            "feat/fail",
            "--json",
        ],
        fixture["repo"],
        env=fixture["env"],
    )
    return proc, json.loads(proc.stdout) if proc.stdout.strip() else {}


def test_level1_failure_saves_gate_json_and_records_path(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, FAIL_GATE)
    proc, payload = _run_chain(fixture)
    assert proc.returncode == 1, proc.stderr
    assert payload["ok"] is False
    stopped = payload["stopped"]
    assert stopped["step"] == "level1_gate"
    saved_path = Path(stopped["level1_gate_json"])
    assert saved_path.parent == fixture["repo"] / ".cache" / "merge_chain"
    stem = saved_path.name
    assert stem.endswith("_feat-fail_level1.json")
    assert len(stem.removesuffix("_feat-fail_level1.json")) == 16
    assert saved_path.is_file()
    saved = json.loads(saved_path.read_text(encoding="utf-8"))
    assert saved["verdict"] == "fail"
    assert saved["gates"]["gate2_scope"]["details"] == ["초과 목록: a, b, c, d, e"]
    assert "gate_json=" in stopped["detail"]


def test_level1_gate_uses_explicit_capsule_and_clean_env(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, FAIL_GATE)
    proc, _payload = _run_chain(fixture)
    assert proc.returncode == 1
    recorded = json.loads(fixture["log"].read_text(encoding="utf-8"))
    argv = recorded["argv"]
    assert "--capsule" in argv
    capsule_arg = argv[argv.index("--capsule") + 1]
    assert capsule_arg == str(fixture["correct_capsule"])
    assert capsule_arg != str(fixture["wrong_capsule"])
    env = recorded["env"]
    assert env["FAKE_GATE_LOG"] == str(fixture["log"])
    assert "VIRTUAL_ENV" not in env
    assert "UV_RUN_RECURSION_DEPTH" not in env
    assert "GIT_DIR" not in env
    assert "PYTHONPATH" not in env
    assert env["LC_ALL"] == "en_US.UTF-8"
    assert env["LANG"] == "en_US.UTF-8"
    assert env["PYTHONUTF8"] == "1"
    assert env["PYTHONIOENCODING"] == "utf-8"


def test_level1_success_does_not_save_failure_json(tmp_path: Path) -> None:
    fixture = _fixture(tmp_path, LEVEL1_OK_SCRIPT)
    proc, payload = _run_chain(fixture)
    assert proc.returncode == 1
    assert payload["stopped"]["step"] == "full_suite"
    cache_dir = fixture["repo"] / ".cache" / "merge_chain"
    assert list(cache_dir.glob("*_level1.json")) == []


FULL_SUITE_OK = """\
#!/usr/bin/env python3
print("1 passed in 0.10s")
"""

ORCA_RM_SCRIPT = """\
#!/usr/bin/env python3
import subprocess
import sys

args = sys.argv[1:]
target = ""
for index, value in enumerate(args):
    if value == "--worktree" and index + 1 < len(args):
        target = args[index + 1]
if target.startswith("path:"):
    target = target[len("path:") :]
proc = subprocess.run(
    ["git", "-C", "REPO_PLACEHOLDER", "worktree", "remove", "--force", target],
    capture_output=True,
    text=True,
)
if proc.returncode != 0:
    sys.stderr.write(proc.stderr or proc.stdout)
    sys.exit(proc.returncode)
print('{"removed": true}')
"""


def _remote_fixture(tmp_path: Path, branch: str = "feat/done") -> dict[str, Any]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    _executable(repo / "scripts" / "orca_level1_gate.py", LEVEL1_OK_SCRIPT)
    _executable(repo / "scripts" / "premerge_full_suite_gate.py", FULL_SUITE_OK)
    _executable(repo / "scripts" / "validate_agent_rules.py", FAKE_VALIDATE)
    (repo / ".gitignore").write_text(".cache/\n.orca/\n__pycache__/\n.venv/\n", encoding="utf-8")
    (repo / "shared.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: 기준 커밋")

    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "--bare", str(remote))
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "-u", "origin", "main")

    worktree = tmp_path / "wt_done"
    _git(repo, "worktree", "add", "-b", branch, str(worktree), "main")
    (worktree / "feature.txt").write_text("done\n", encoding="utf-8")
    _git(worktree, "add", ".")
    _git(worktree, "commit", "-m", "feat: 원격 정리 대상")
    _git(repo, "push", "origin", branch)

    capsule = tmp_path / "capsules" / "task_x" / "capsule.yaml"
    _executable(capsule, 'schema: ORCA_TASK_CAPSULE_V2\nallowed_write_files:\n  - "feature.txt"\n')

    orca_body = ORCA_RM_SCRIPT.replace("REPO_PLACEHOLDER", str(repo).replace("\\", "\\\\"))
    if os.name == "nt":
        impl = _executable(tmp_path / "bin" / "orca_impl.py", orca_body)
        orca_bin = tmp_path / "bin" / "orca.cmd"
        orca_bin.write_text(f'@"{sys.executable}" "{impl}" %*\r\n', encoding="utf-8")
    else:
        orca_bin = _executable(tmp_path / "bin" / "orca", orca_body)
    env = dict(os.environ)
    env["ORCA_BIN"] = str(orca_bin)
    return {
        "repo": repo,
        "remote": remote,
        "worktree": worktree,
        "branch": branch,
        "capsule": capsule,
        "env": env,
    }


def _remote_refs(repo: Path) -> list[str]:
    proc = _git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/")
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def _run_remote_chain(
    fixture: dict[str, Any], *extra: str
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    proc = _run(
        [
            sys.executable,
            str(MERGE_CHAIN),
            "--repo",
            str(fixture["repo"]),
            "--base",
            "main",
            "--capsule",
            str(fixture["capsule"]),
            fixture["branch"],
            "--json",
            *extra,
        ],
        fixture["repo"],
        env=fixture["env"],
    )
    return proc, json.loads(proc.stdout) if proc.stdout.strip() else {}


def _install_pre_receive(remote: Path, body: str) -> None:
    hook = remote / "hooks" / "pre-receive"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(body, encoding="utf-8")
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def test_merged_remote_branch_deleted_after_push(tmp_path: Path) -> None:
    fixture = _remote_fixture(tmp_path)
    proc, payload = _run_remote_chain(fixture)
    assert proc.returncode == 0, proc.stderr
    assert payload["ok"] is True
    assert "feat/done" not in _remote_refs(fixture["remote"])
    assert "remote_branch_cleanup" in payload
    entries = payload["remote_branch_cleanup"]
    assert [entry["branch"] for entry in entries] == ["feat/done"]
    assert entries[0]["status"] == "deleted"
    assert entries[0]["reason"] == "merged_into_remote_base"
    steps = [step for step in payload["steps"] if step["step"] == "remote_cleanup"]
    assert steps
    assert steps[0]["status"] == "deleted"


def test_keep_remote_branch_flag_skips_deletion(tmp_path: Path) -> None:
    fixture = _remote_fixture(tmp_path)
    proc, payload = _run_remote_chain(fixture, "--keep-remote-branch")
    assert proc.returncode == 0, proc.stderr
    assert "remote_branch_cleanup" in payload
    entries = payload["remote_branch_cleanup"]
    assert entries[0]["status"] == "skipped"
    assert entries[0]["reason"] == "keep_remote_branch"
    assert "feat/done" in _remote_refs(fixture["remote"])


def test_unmerged_remote_branch_is_preserved(tmp_path: Path) -> None:
    fixture = _remote_fixture(tmp_path)
    repo = fixture["repo"]
    _git(repo, "checkout", "-b", "feat/done-extra", "feat/done")
    (repo / "extra.txt").write_text("extra\n", encoding="utf-8")
    _git(repo, "add", "extra.txt")
    _git(repo, "commit", "-m", "feat: 원격 앞선 커밋")
    _git(repo, "push", "origin", "feat/done-extra:refs/heads/feat/done")
    _git(repo, "checkout", "main")
    _git(repo, "branch", "-D", "feat/done-extra")

    proc, payload = _run_remote_chain(fixture)
    assert proc.returncode == 0, proc.stderr
    assert "remote_branch_cleanup" in payload
    entry = payload["remote_branch_cleanup"][0]
    assert entry["status"] == "skipped"
    assert entry["reason"] == "not_merged"
    assert "feat/done" in _remote_refs(fixture["remote"])


def test_protected_master_remote_branch_is_preserved(tmp_path: Path) -> None:
    fixture = _remote_fixture(tmp_path, branch="master")
    proc, payload = _run_remote_chain(fixture)
    assert proc.returncode == 0, proc.stderr
    assert "remote_branch_cleanup" in payload
    entry = payload["remote_branch_cleanup"][0]
    assert entry["status"] == "skipped"
    assert entry["reason"] == "protected_branch"
    assert "master" in _remote_refs(fixture["remote"])


def test_remote_delete_failure_does_not_fail_merge(tmp_path: Path) -> None:
    fixture = _remote_fixture(tmp_path)
    _install_pre_receive(
        fixture["remote"],
        """#!/usr/bin/env python3
import sys

for line in sys.stdin:
    old, new, ref = line.split()
    if ref == "refs/heads/feat/done":
        sys.stderr.write("delete rejected by test hook\\n")
        sys.exit(1)
""",
    )
    proc, payload = _run_remote_chain(fixture)
    assert proc.returncode == 0, proc.stderr
    assert payload["ok"] is True
    assert "remote_branch_cleanup" in payload
    entry = payload["remote_branch_cleanup"][0]
    assert entry["status"] == "failed"
    assert entry["reason"] == "delete_failed"
    assert "delete rejected by test hook" in entry["detail"]
    assert "feat/done" in _remote_refs(fixture["remote"])


def test_push_failure_never_deletes_remote_branch(tmp_path: Path) -> None:
    fixture = _remote_fixture(tmp_path)
    _install_pre_receive(
        fixture["remote"],
        """#!/usr/bin/env python3
import sys

for line in sys.stdin:
    old, new, ref = line.split()
    if ref == "refs/heads/main":
        sys.stderr.write("main push rejected by test hook\\n")
        sys.exit(1)
""",
    )
    proc, payload = _run_remote_chain(fixture)
    assert proc.returncode == 1, proc.stderr
    assert payload["ok"] is False
    assert payload["stopped"]["step"] == "push"
    assert "remote_branch_cleanup" in payload
    assert payload["remote_branch_cleanup"] == []
    assert "feat/done" in _remote_refs(fixture["remote"])


def test_batch_merge_skips_branch_when_head_changes_after_plan(tmp_path: Path) -> None:
    fixture = _remote_fixture(tmp_path)
    repo = fixture["repo"]
    branch = fixture["branch"]
    old_head = _git(repo, "rev-parse", branch).stdout.strip()
    tree = _git(repo, "rev-parse", f"{branch}^{{tree}}").stdout.strip()

    ident_env = dict(os.environ)
    ident_env.update(
        {
            "GIT_AUTHOR_NAME": "worker",
            "GIT_AUTHOR_EMAIL": "worker@example.com",
            "GIT_COMMITTER_NAME": "worker",
            "GIT_COMMITTER_EMAIL": "worker@example.com",
        }
    )
    commit = _run(
        [
            "git",
            "-C",
            str(repo),
            "commit-tree",
            tree,
            "-p",
            old_head,
            "-m",
            "feat: 계획 확정 뒤 브랜치 전진",
        ],
        repo,
        env=ident_env,
    )
    assert commit.returncode == 0, commit.stderr or commit.stdout
    advance_sha = commit.stdout.strip()

    advance_script = f"""\
#!/usr/bin/env python3
import subprocess

subprocess.run(
    ["git", "-C", {str(repo)!r}, "update-ref", "refs/heads/{branch}", {advance_sha!r}],
    check=True,
)
print("1 passed in 0.10s")
"""
    _executable(repo / "scripts" / "premerge_full_suite_gate.py", advance_script)
    _git(repo, "add", "scripts/premerge_full_suite_gate.py")
    _git(repo, "commit", "-m", "test: 계획 뒤 브랜치 변경 훅")

    proc, payload = _run_remote_chain(fixture, "--batch", "--expected-head", f"{branch}={old_head}")
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert payload["ok"] is True
    assert payload["merged"] == []
    assert payload["batch"] is None
    skipped = [
        entry
        for entry in payload["skipped"]
        if entry.get("branch") == branch and entry.get("step") == "merge"
    ]
    assert len(skipped) == 1
    assert skipped[0]["reason"] == "branch_head_changed"
    assert skipped[0]["expected_head"] == old_head
    assert skipped[0]["actual_head"] == advance_sha
    merge_steps = [
        step
        for step in payload["steps"]
        if step.get("branch") == branch
        and step.get("step") == "merge"
        and step.get("status") == "skipped"
    ]
    assert merge_steps
    assert merge_steps[-1]["detail"] == "branch_head_changed"
    assert _git(repo, "rev-parse", branch).stdout.strip() == advance_sha


def _source_copy_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    (repo / ".gitignore").write_text("data/sources/\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: 기준 커밋")
    worktree = tmp_path / "wt_sources"
    _git(repo, "worktree", "add", "-b", "feat/sources", str(worktree), "main")
    relative = "data/sources/qualification/files/적격심사 세부기준.hwp"
    for root in (repo, worktree):
        (root / relative).parent.mkdir(parents=True)
        (root / relative).write_bytes(b"source-bytes")
    fake_orca = tmp_path / "fake_orca.py"
    _executable(
        fake_orca,
        f"#!{sys.executable}\n"
        "import subprocess, sys\n"
        "path = sys.argv[sys.argv.index('--worktree') + 1].removeprefix('path:')\n"
        f"subprocess.run(['git', '-C', {str(repo)!r}, 'worktree', 'remove', '--force', path], check=True)\n",
    )
    monkeypatch.setenv("ORCA_BIN", str(fake_orca))
    return repo, worktree, relative


def _try_cleanup(repo: Path, worktree: Path) -> str:
    from scripts import orca_merge_chain

    try:
        orca_merge_chain.cleanup_worktree(repo, worktree, "feat/sources")
    except orca_merge_chain.ChainError as exc:
        return exc.detail
    return ""


@pytest.mark.skipif(os.name == "nt", reason="가짜 orca 실행 파일이 shebang 에 의존합니다")
def test_cleanup_removes_worktree_with_identical_source_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, worktree, relative = _source_copy_fixture(tmp_path, monkeypatch)

    assert _try_cleanup(repo, worktree) == ""
    assert not worktree.exists()
    assert (repo / relative).read_bytes() == b"source-bytes"


@pytest.mark.parametrize(
    "case", ["different", "same_size", "missing_in_repo", "symlink", "repo_links_to_worktree"]
)
def test_cleanup_preserves_worktree_when_source_differs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    repo, worktree, relative = _source_copy_fixture(tmp_path, monkeypatch)
    if case == "different":
        (worktree / relative).write_bytes(b"edited source bytes")
    elif case == "same_size":
        (worktree / relative).write_bytes(b"SOURCE-BYTES")
    elif case == "missing_in_repo":
        (repo / relative).unlink()
    else:
        link, target = (worktree, repo) if case == "symlink" else (repo, worktree)
        (link / relative).unlink()
        try:
            (link / relative).symlink_to(target / relative)
        except OSError:
            pytest.skip("심볼릭 링크를 만들 수 없습니다")

    assert "워크트리 보존" in _try_cleanup(repo, worktree)
    assert (worktree / relative).exists()
