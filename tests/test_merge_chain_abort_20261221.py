"""병합 커밋 거부 시 되돌림(merge --abort)과 push 미실행 고정 시험(2026-12-21).

prepare-commit-msg·pre-commit 훅 실패, source_commit 갱신 실패처럼 병합 커밋이
거부되는 경로에서 main 작업 트리가 되돌려지고 원격으로 push 하지 않는지 확인합니다.
모든 시험은 임시 Git 저장소와 가짜 스크립트로만 실행합니다.
"""

from __future__ import annotations

import importlib
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
MERGE_CHAIN = REPO_ROOT / "scripts" / "orca_merge_chain.py"

FAKE_LEVEL1 = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"script": "level1", "argv": args, "cwd": os.getcwd()}) + chr(10))
print(json.dumps({"verdict": "pass", "gates": {}}))
"""

FAKE_FULL_SUITE = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"script": "full_suite", "argv": args, "cwd": os.getcwd()}) + chr(10))
print("7 passed in 1.00s")
"""

FAKE_VALIDATE = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"script": "validate", "argv": args, "cwd": os.getcwd()}) + chr(10))
"""


def _run(
    argv: list[str], cwd: Path, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - 고정 인자 목록으로 시험용 명령만 실행합니다
        argv,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
        env=env,
    )


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    proc = _run(["git", *args], cwd)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return proc


def _executable(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _write_command(bindir: Path, name: str, body: str) -> None:
    """Windows 에서도 PATH 로 찾히는 실행 파일을 만듭니다."""
    if os.name == "nt":
        script = bindir / f"{name}_impl.py"
        script.write_text(body, encoding="utf-8")
        launcher = bindir / f"{name}.cmd"
        launcher.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        return
    script = bindir / name
    script.write_text(body, encoding="utf-8")
    script.chmod(0o755)


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")


def _merge_fixture(tmp_path: Path) -> dict[str, Any]:
    repo = tmp_path / "repo"
    _init_repo(repo)
    scripts = repo / "scripts"
    scripts.mkdir()
    _executable(scripts / "orca_level1_gate.py", FAKE_LEVEL1)
    _executable(scripts / "premerge_full_suite_gate.py", FAKE_FULL_SUITE)
    _executable(scripts / "validate_agent_rules.py", FAKE_VALIDATE)
    state = repo / "docs" / "context" / "CURRENT_STATE.md"
    state.parent.mkdir(parents=True)
    state.write_text(
        "# 현재 상태\n\n> **updated_at**: 2026-12-20\n> **source_commit**: `aaaaaaaa`\n",
        encoding="utf-8",
    )
    (repo / "shared.txt").write_text("base\n", encoding="utf-8")
    (repo / ".gitignore").write_text(
        ".orca/\n.cache/\n.pytest_cache/\n__pycache__/\n.ruff_cache/\n.mypy_cache/\n"
        ".env\n.venv/\n.hypothesis/\nnode_modules/\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: 기준 커밋")

    remote = tmp_path / "remote.git"
    _run(["git", "init", "--bare", str(remote)], tmp_path)
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "origin", "main")

    log = tmp_path / "fake.log"
    env = dict(os.environ)
    env["FAKE_LOG"] = str(log)

    hook = remote / "hooks" / "post-receive"
    _executable(hook, f'#!/bin/sh\necho \'{{"script": "push"}}\' >> {str(log)!r}\n')

    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    return {
        "repo": repo,
        "remote": remote,
        "log": log,
        "env": env,
        "bindir": bindir,
        "tmp": tmp_path,
    }


def _add_branch_worktree(
    repo: Path,
    wt: Path,
    branch: str,
    files: dict[str, str],
    message: str,
) -> None:
    _git(repo, "worktree", "add", "-b", branch, str(wt), "main")
    for rel, content in files.items():
        target = wt / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(wt, "add", ".")
    _git(wt, "commit", "-m", message)
    _git(wt, "config", "extensions.worktreeConfig", "true")
    _git(
        wt,
        "config",
        "--worktree",
        "orca.capsule",
        str(wt / ".orca" / "capsules" / "task_demo" / "capsule.yaml"),
    )


def _log_events(log: Path) -> list[dict[str, Any]]:
    if not log.exists():
        return []
    return [
        json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def _merge_head(repo: Path) -> Path:
    proc = _git(repo, "rev-parse", "--git-path", "MERGE_HEAD")
    path = Path(proc.stdout.strip())
    return path if path.is_absolute() else repo / path


def _install_failing_python_hook(repo: Path, tmp_path: Path, name: str) -> None:
    """훅 본체는 python 으로 쓰고, 실행은 sh 래퍼로 감싸 Windows 에서도 돕니다."""
    impl = tmp_path / f"hook_{name}.py"
    impl.write_text(
        "import sys\nprint('simulated hook failure', file=sys.stderr)\nsys.exit(1)\n",
        encoding="utf-8",
    )
    hook = repo / ".git" / "hooks" / name
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(
        f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "{impl.as_posix()}" "$@"\n',
        encoding="utf-8",
    )
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _assert_aborted_without_push(fixture: dict[str, Any], payload: dict[str, Any]) -> None:
    repo = fixture["repo"]
    remote = fixture["remote"]
    assert payload["ok"] is False
    assert payload["stopped"]["step"] == "merge"
    assert payload["merged"] == []
    assert not _merge_head(repo).exists(), "MERGE_HEAD 가 남아 있습니다"
    assert _git(repo, "status", "--porcelain").stdout.strip() == ""
    assert _state_source_commit(repo) == "`aaaaaaaa`"
    assert _git(remote, "rev-parse", "main").stdout.strip() == fixture["remote_head"]
    assert [e for e in _log_events(fixture["log"]) if e["script"] == "push"] == []


def _state_source_commit(repo: Path) -> str:
    text = (repo / "docs" / "context" / "CURRENT_STATE.md").read_text(encoding="utf-8")
    for line in text.splitlines():
        if "source_commit" in line:
            return line.split(":")[1].strip()
    raise AssertionError("CURRENT_STATE 에서 source_commit 을 찾지 못했습니다")


@pytest.mark.parametrize("hook_name", ["prepare-commit-msg", "pre-commit"])
def test_commit_hook_failure_aborts_merge_without_push(tmp_path: Path, hook_name: str) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    fixture["remote_head"] = _git(fixture["remote"], "rev-parse", "main").stdout.strip()
    head_before = _git(repo, "rev-parse", "main").stdout.strip()
    wt_one = tmp_path / "wt_one"
    _add_branch_worktree(
        repo,
        wt_one,
        "feat/one",
        {"tests/test_one.py": "def test_one():\n    assert True\n"},
        "feat: 첫 번째 기능",
    )
    _install_failing_python_hook(repo, tmp_path, hook_name)

    proc = _run(
        [sys.executable, str(MERGE_CHAIN), "--repo", str(repo), "feat/one", "--json"],
        tmp_path,
        env=fixture["env"],
    )
    assert proc.returncode != 0
    payload = json.loads(proc.stdout)
    _assert_aborted_without_push(fixture, payload)
    assert _git(repo, "rev-parse", "main").stdout.strip() == head_before
    assert _git(repo, "branch", "--list", "feat/one").stdout.strip() != ""
    assert wt_one.exists()


def test_source_commit_stage_failure_aborts_merge_without_push(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    fixture["remote_head"] = _git(fixture["remote"], "rev-parse", "main").stdout.strip()
    head_before = _git(repo, "rev-parse", "main").stdout.strip()
    wt_one = tmp_path / "wt_one"
    _add_branch_worktree(
        repo,
        wt_one,
        "feat/one",
        {"tests/test_one.py": "def test_one():\n    assert True\n"},
        "feat: 첫 번째 기능",
    )
    real_git = shutil.which("git")
    assert real_git, "git 실행 파일을 찾지 못했습니다"
    bindir = fixture["bindir"]
    _write_command(
        bindir,
        "git",
        "#!/usr/bin/env python3\n"
        "import os, subprocess, sys\n"
        "args = sys.argv[1:]\n"
        "if 'add' in args and any('CURRENT_STATE.md' in a for a in args):\n"
        "    sys.stderr.write('fatal: simulated index write failure\\n')\n"
        "    sys.exit(1)\n"
        "sys.exit(subprocess.call([os.environ['FAKE_REAL_GIT'], *args]))\n",
    )
    env = dict(fixture["env"])
    env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
    env["FAKE_REAL_GIT"] = real_git

    proc = _run(
        [sys.executable, str(MERGE_CHAIN), "--repo", str(repo), "feat/one", "--json"],
        tmp_path,
        env=env,
    )
    assert proc.returncode != 0
    payload = json.loads(proc.stdout)
    _assert_aborted_without_push(fixture, payload)
    assert "스테이징 실패" in payload["stopped"]["detail"]
    assert _git(repo, "rev-parse", "main").stdout.strip() == head_before
    assert wt_one.exists()


def test_source_commit_update_oserror_aborts_merge(tmp_path: Path, monkeypatch) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    head_before = _git(repo, "rev-parse", "main").stdout.strip()
    wt_one = tmp_path / "wt_one"
    _add_branch_worktree(
        repo,
        wt_one,
        "feat/one",
        {"tests/test_one.py": "def test_one():\n    assert True\n"},
        "feat: 첫 번째 기능",
    )
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    module = importlib.import_module("scripts.orca_merge_chain")

    def raise_oserror(_repo: Path, _pre_merge_head: str) -> bool:
        raise OSError("disk full")

    monkeypatch.setattr(module, "_refresh_state_source_commit", raise_oserror)
    with pytest.raises(module.ChainError) as excinfo:
        module.merge_branch(repo, "feat/one", "merge: 첫 번째 기능")

    assert excinfo.value.step == "merge"
    assert not _merge_head(repo).exists(), "MERGE_HEAD 가 남아 있습니다"
    assert _git(repo, "rev-parse", "main").stdout.strip() == head_before
    assert _git(repo, "status", "--porcelain").stdout.strip() == ""
    assert _state_source_commit(repo) == "`aaaaaaaa`"
