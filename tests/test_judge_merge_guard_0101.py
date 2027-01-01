from __future__ import annotations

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
REAL_GIT = shutil.which("git") or "git"

LEVEL1_OK = """\
#!/usr/bin/env python3
import json
print(json.dumps({"verdict": "pass", "gates": {}}))
"""

FULL_SUITE_OK = """\
#!/usr/bin/env python3
print("1 passed in 0.10s")
"""

VALIDATE_OK = """\
#!/usr/bin/env python3
print("통과")
"""


def _run(
    argv: list[str],
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603  # nosec B603 - 고정 시험 인자입니다
        argv,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=env,
    )


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    proc = _run([REAL_GIT, "-C", str(cwd), *args], env=env)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return proc.stdout.strip()


def _executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _hook_script(body: str) -> str:
    return f"#!/usr/bin/env python3\nimport json\n{body}\n"


def _make_fixture(
    tmp_path: Path,
    *,
    level1_body: str = LEVEL1_OK,
    full_suite_body: str = FULL_SUITE_OK,
) -> dict[str, Any]:
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "--bare", str(remote))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    _executable(repo / "scripts" / "orca_level1_gate.py", level1_body)
    _executable(repo / "scripts" / "premerge_full_suite_gate.py", full_suite_body)
    _executable(repo / "scripts" / "validate_agent_rules.py", VALIDATE_OK)
    (repo / ".gitignore").write_text(".cache/\n.orca/\n.env\n__pycache__/\n", encoding="utf-8")
    (repo / "shared.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: 기준 커밋")
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "-u", "origin", "main")

    worktree = tmp_path / "wt_feat"
    _git(repo, "worktree", "add", "-b", "feat/judge", str(worktree), "main")
    (worktree / "shared.txt").write_text("candidate\n", encoding="utf-8")
    _git(worktree, "add", "shared.txt")
    _git(worktree, "commit", "-m", "feat: 판정 후보")

    base_sha = _git(repo, "rev-parse", "refs/heads/main")
    candidate_sha = _git(repo, "rev-parse", "refs/heads/feat/judge")
    merge_tree = _git(repo, "merge-tree", "--write-tree", "main", "feat/judge").splitlines()[0]
    capsule = tmp_path / "capsule.yaml"
    capsule.write_text(
        "schema: ORCA_TASK_CAPSULE_V2\n"
        'allowed_write_files:\n  - "shared.txt"\n'
        "verification_commands: []\n",
        encoding="utf-8",
    )
    return {
        "remote": remote,
        "repo": repo,
        "worktree": worktree,
        "branch": "feat/judge",
        "base_sha": base_sha,
        "candidate_sha": candidate_sha,
        "merge_tree": merge_tree,
        "capsule": capsule,
    }


def _judge_argv(
    fixture: dict[str, Any],
    *,
    candidate: str | None = None,
    base: str | None = None,
    tree: str | None = None,
    remote: str | None = None,
    extra: list[str] | None = None,
) -> list[str]:
    argv = [
        sys.executable,
        str(MERGE_CHAIN),
        "--repo",
        str(fixture["repo"]),
        "--capsule",
        str(fixture["capsule"]),
        "--judge",
        "--expected-head",
        f"{fixture['branch']}={candidate or fixture['candidate_sha']}",
        "--expected-base",
        base or fixture["base_sha"],
        "--expected-tree",
        tree or fixture["merge_tree"],
        "--expected-remote",
        remote or fixture["base_sha"],
        fixture["branch"],
        "--json",
    ]
    if extra:
        argv[1:1] = []
        argv.extend(extra)
    return argv


def _run_cli(
    fixture: dict[str, Any],
    argv: list[str],
    *,
    env: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    run_env = dict(os.environ if env is None else env)
    proc = _run(argv, fixture["repo"], env=run_env)
    payload: dict[str, Any] = {}
    if proc.stdout.strip():
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            payload = {}
    return proc, payload


def _git_wrapper(tmp_path: Path, *, name: str = "git", push_script: str) -> Path:
    wrapper = tmp_path / f"bin_{name}" / "git"
    wrapper.parent.mkdir(parents=True, exist_ok=True)
    wrapper.write_text(
        "#!/bin/sh\n"
        f'REAL_GIT="{REAL_GIT}"\n'
        "IS_PUSH=0\n"
        'for arg in "$@"; do\n'
        '  if [ "$arg" = "push" ]; then IS_PUSH=1; fi\n'
        "done\n"
        'if [ "$IS_PUSH" = "1" ]; then\n'
        f"{push_script}\n"
        "fi\n"
        'exec "$REAL_GIT" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return wrapper


def test_dirty_worktree_reports_edited_env_orca_and_notes(tmp_path: Path) -> None:
    from scripts import orca_merge_chain as chain

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    (repo / ".gitignore").write_text(".orca/\n.env\n.cache/\n", encoding="utf-8")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: 기준")

    header = "# 워커 워크트리 최소 .env (scripts/orca_worker_env.py 자동 생성)"
    (repo / ".env").write_text(
        f"{header}\nSECRET_KEY={'a' * 64}\nMEILI_MASTER_KEY=compose-syntax-check-only\n"
        "# 개인 메모\n",
        encoding="utf-8",
    )
    (repo / ".orca").mkdir()
    (repo / ".orca" / "worker_done.json").write_text('{"ok": true}\n', encoding="utf-8")
    (repo / "notes.md").write_text("일반 메모\n", encoding="utf-8")

    dirty = chain.dirty_worktree_entries(repo)
    assert any(".env" in entry for entry in dirty), dirty
    assert any(".orca/worker_done.json" in entry for entry in dirty), dirty
    assert any("notes.md" in entry for entry in dirty), dirty

    (repo / ".env").write_text(
        f"{header}\nSECRET_KEY={'a' * 64}\nMEILI_MASTER_KEY=compose-syntax-check-only\n",
        encoding="utf-8",
    )
    dirty_after = chain.dirty_worktree_entries(repo)
    assert not any(".env" in entry for entry in dirty_after), dirty_after
    assert any(".orca/worker_done.json" in entry for entry in dirty_after), dirty_after


def test_cleanup_preserves_worktree_when_edited_env_and_orca_notes_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import orca_merge_chain as chain

    fixture = _make_fixture(tmp_path)
    repo = fixture["repo"]
    worktree = fixture["worktree"]
    _git(
        repo,
        "merge",
        "--no-ff",
        "-m",
        "merge: 판정 후보",
        fixture["candidate_sha"],
    )
    header = "# 워커 워크트리 최소 .env (scripts/orca_worker_env.py 자동 생성)"
    (worktree / ".env").write_text(
        f"{header}\nSECRET_KEY={'a' * 64}\n# 개인 메모\n", encoding="utf-8"
    )
    (worktree / ".orca").mkdir(exist_ok=True)
    (worktree / ".orca" / "worker_done.json").write_text('{"note": 1}\n', encoding="utf-8")

    marker = tmp_path / "orca_called"
    orca_bin = _executable(
        tmp_path / "bin" / "orca",
        "#!/usr/bin/env python3\n"
        "import subprocess, sys\n"
        f"open({str(marker)!r}, 'w').write('called')\n"
        "args = sys.argv[1:]\n"
        "if args[:2] == ['worktree', 'rm']:\n"
        "    path = args[args.index('--worktree') + 1]\n"
        "    path = path.split(':', 1)[1] if path.startswith('path:') else path\n"
        "    sys.exit(subprocess.run(['git', 'worktree', 'remove', '--force', path]).returncode)\n"
        "sys.exit(0)\n",
    )
    monkeypatch.setenv("ORCA_BIN", str(orca_bin))

    with pytest.raises(chain.ChainError):
        chain.cleanup_worktree(repo, worktree, fixture["branch"], base="main")
    assert not marker.exists()
    assert worktree.exists()
    assert (worktree / ".env").read_text(encoding="utf-8").endswith("# 개인 메모\n")
    assert (worktree / ".orca" / "worker_done.json").is_file()
    assert fixture["branch"] in _git(repo, "branch", "--list", "feat/judge")


def test_judge_rejects_short_candidate_sha(tmp_path: Path) -> None:
    fixture = _make_fixture(tmp_path)
    short = fixture["candidate_sha"][:8]
    proc, payload = _run_cli(
        fixture,
        _judge_argv(fixture, candidate=short),
    )
    assert proc.returncode != 0, proc.stderr
    assert payload.get("ok") is False
    assert _git(fixture["repo"], "rev-parse", "refs/heads/main") == fixture["base_sha"]


def test_judge_stops_before_merge_when_candidate_moves_after_verification(
    tmp_path: Path,
) -> None:
    hook = (
        "import subprocess\n"
        "subprocess.run(['git', '-C', "
        f"{str(tmp_path / 'wt_feat')!r}, 'commit', '--allow-empty', '-m', 'feat: 이동'], check=True)\n"
    )
    fixture = _make_fixture(tmp_path, full_suite_body=_hook_script(hook))
    proc, payload = _run_cli(fixture, _judge_argv(fixture))
    assert proc.returncode != 0, proc.stderr
    assert payload.get("ok") is False
    assert payload.get("stopped", {}).get("step") == "merge"
    assert _git(fixture["repo"], "rev-parse", "refs/heads/main") == fixture["base_sha"]
    assert fixture["worktree"].exists()


def test_judge_stops_before_local_merge_when_remote_base_diverges(tmp_path: Path) -> None:
    remote = tmp_path / "remote.git"
    hook = (
        "import subprocess, tempfile, pathlib\n"
        "with tempfile.TemporaryDirectory() as tmp:\n"
        f"    subprocess.run(['git', 'clone', '-b', 'main', {str(remote)!r}, tmp], check=True, capture_output=True)\n"
        "    subprocess.run(['git', '-C', tmp, 'config', 'user.email', 'r@example.com'], check=True)\n"
        "    subprocess.run(['git', '-C', tmp, 'config', 'user.name', 'r'], check=True)\n"
        "    pathlib.Path(tmp, 'remote.txt').write_text('remote\\n', encoding='utf-8')\n"
        "    subprocess.run(['git', '-C', tmp, 'add', '.'], check=True)\n"
        "    subprocess.run(['git', '-C', tmp, 'commit', '-m', 'chore: 원격 변경'], check=True, capture_output=True)\n"
        "    subprocess.run(['git', '-C', tmp, 'push', 'origin', 'main'], check=True, capture_output=True)\n"
    )
    fixture = _make_fixture(tmp_path, full_suite_body=_hook_script(hook))
    proc, payload = _run_cli(fixture, _judge_argv(fixture))
    assert proc.returncode != 0, proc.stderr
    assert payload.get("ok") is False
    assert payload.get("stopped", {}).get("step") == "merge"
    assert _git(fixture["remote"], "rev-parse", "refs/heads/main") != fixture["base_sha"]
    assert _git(fixture["remote"], "rev-parse", "refs/heads/main^") == fixture["base_sha"]
    assert _git(fixture["remote"], "show", "refs/heads/main:remote.txt") == "remote"
    assert _git(fixture["repo"], "rev-parse", "refs/heads/main") == fixture["base_sha"]
    assert fixture["worktree"].exists()


def test_judge_aborts_merge_when_result_tree_differs(tmp_path: Path) -> None:
    fixture = _make_fixture(tmp_path)
    wrong_tree = _git(fixture["repo"], "rev-parse", "refs/heads/main^{tree}")
    proc, payload = _run_cli(fixture, _judge_argv(fixture, tree=wrong_tree))
    assert proc.returncode != 0, proc.stderr
    assert payload.get("ok") is False
    assert _git(fixture["repo"], "rev-parse", "refs/heads/main") == fixture["base_sha"]
    merge_head = fixture["repo"] / ".git" / "MERGE_HEAD"
    assert not merge_head.exists()
    assert fixture["worktree"].exists()


def test_judge_confirms_lost_push_response_and_defers_cleanup(tmp_path: Path) -> None:
    fixture = _make_fixture(tmp_path)
    log = tmp_path / "git_calls.log"
    wrapper_script = (
        f'echo "$@" >> {str(log)!r}\n'
        '"$REAL_GIT" "$@"\n'
        "rc=$?\n"
        'if [ "$rc" = "0" ]; then echo "fatal: the remote end hung up unexpectedly" >&2; exit 128; fi\n'
        "exit $rc"
    )
    wrapper = _git_wrapper(tmp_path, push_script=wrapper_script)
    env = dict(os.environ)
    env["PATH"] = f"{wrapper.parent}{os.pathsep}{env.get('PATH', '')}"
    proc, payload = _run_cli(fixture, _judge_argv(fixture), env=env)
    assert proc.returncode == 0, proc.stderr
    assert payload.get("ok") is True
    assert payload.get("merged") == [fixture["branch"]]
    assert payload.get("remote_confirmed") == [fixture["branch"]]
    merge_sha = _git(fixture["repo"], "rev-parse", "refs/heads/main")
    assert merge_sha != fixture["base_sha"]
    assert _git(fixture["remote"], "rev-parse", "refs/heads/main") == merge_sha
    assert _git(fixture["repo"], "show", "-s", "--format=%P", merge_sha).split() == [
        fixture["base_sha"],
        fixture["candidate_sha"],
    ]
    assert _git(fixture["repo"], "rev-parse", f"{merge_sha}^{{tree}}") == fixture["merge_tree"]
    assert fixture["worktree"].exists()
    branch_lines = _git(fixture["repo"], "branch", "--list", "feat/judge").splitlines()
    assert any(line.strip().lstrip("+* ") == "feat/judge" for line in branch_lines)
    cleanup_steps = [step for step in payload.get("steps", []) if step.get("step") == "cleanup"]
    assert cleanup_steps
    assert cleanup_steps[0].get("status") == "skipped"
    assert any(
        entry.get("branch") == fixture["branch"] for entry in payload.get("cleanup_pending", [])
    )
    calls = log.read_text(encoding="utf-8").splitlines()
    push_lines = [line for line in calls if " push " in f" {line} "]
    assert push_lines
    for line in push_lines:
        tokens = line.split()
        assert "--force" not in tokens
        assert "-f" not in tokens
        assert "--force-with-lease" not in tokens
        assert not any(token.startswith("+") for token in tokens)
        assert f"{merge_sha}:refs/heads/main" in tokens


def test_push_base_does_not_repeat_push_when_remote_already_has_merge_sha(
    tmp_path: Path,
) -> None:
    from scripts import orca_merge_chain as chain

    fixture = _make_fixture(tmp_path)
    base = fixture["base_sha"]
    candidate = fixture["candidate_sha"]
    _git(fixture["repo"], "merge", "--no-ff", "-m", "merge: 판정 후보", candidate)
    merge_sha = _git(fixture["repo"], "rev-parse", "refs/heads/main")
    _git(fixture["repo"], "push", "origin", "main")

    log = tmp_path / "git_calls.log"
    wrapper = _git_wrapper(
        tmp_path,
        push_script=f'echo "$@" >> {str(log)!r}\nexit 99',
    )
    env = dict(os.environ)
    env["PATH"] = f"{wrapper.parent}{os.pathsep}{env.get('PATH', '')}"
    result = chain.push_base(
        fixture["repo"],
        "origin",
        "main",
        expected_sha=merge_sha,
        expected_remote=base,
    )
    assert result.get("status") == "already_remote"
    assert not log.exists()
    assert _git(fixture["remote"], "rev-parse", "refs/heads/main") == merge_sha


def test_push_base_preserves_local_merge_when_remote_has_different_sha_after_loss(
    tmp_path: Path,
) -> None:
    from scripts import orca_merge_chain as chain

    fixture = _make_fixture(tmp_path)
    base = fixture["base_sha"]
    candidate = fixture["candidate_sha"]
    _git(fixture["repo"], "merge", "--no-ff", "-m", "merge: 판정 후보", candidate)
    merge_sha = _git(fixture["repo"], "rev-parse", "refs/heads/main")

    wrapper_script = (
        f'"{REAL_GIT}" "$@"\n'
        "rc=$?\n"
        f'"{REAL_GIT}" --git-dir={str(fixture["remote"])!r} update-ref refs/heads/main {base}\n'
        'echo "fatal: the remote end hung up unexpectedly" >&2\n'
        "exit 128\n"
    )
    wrapper = _git_wrapper(tmp_path, push_script=wrapper_script)
    env = dict(os.environ)
    env["PATH"] = f"{wrapper.parent}{os.pathsep}{env.get('PATH', '')}"

    old_path = os.environ.get("PATH", "")
    os.environ["PATH"] = env["PATH"]
    try:
        with pytest.raises(chain.ChainError) as excinfo:
            chain.push_base(
                fixture["repo"],
                "origin",
                "main",
                expected_sha=merge_sha,
                expected_remote=base,
            )
    finally:
        os.environ["PATH"] = old_path
    assert excinfo.value.step == "push"
    assert _git(fixture["repo"], "rev-parse", "refs/heads/main") == merge_sha
    assert _git(fixture["remote"], "rev-parse", "refs/heads/main") == base


def _install_post_commit_tree_hook(repo: Path) -> Path:
    hook = repo / ".git" / "hooks" / "post-commit"
    body = """import subprocess
from pathlib import Path

repo = Path.cwd()
marker = repo / ".git" / "post_commit_tree_hook_done"
if marker.exists():
    raise SystemExit(0)
marker.write_text("done", encoding="utf-8")
Path("hook_commit.txt").write_text("hook\\n", encoding="utf-8")
subprocess.run(["git", "add", "hook_commit.txt"], check=True, capture_output=True)
subprocess.run(
    ["git", "commit", "--amend", "--no-edit"], check=True, capture_output=True
)
Path("staged_after_hook.txt").write_text("staged by hook\\n", encoding="utf-8")
subprocess.run(
    ["git", "add", "staged_after_hook.txt"], check=True, capture_output=True
)
Path("shared.txt").write_text("user pending\\n", encoding="utf-8")
"""
    return _executable(hook, _hook_script(body))


def _git_wrapper_lookup_unavailable_after_push(tmp_path: Path, *, log: Path, marker: Path) -> Path:
    wrapper = tmp_path / "bin_lookup_lost" / "git"
    wrapper.parent.mkdir(parents=True, exist_ok=True)
    wrapper.write_text(
        "#!/bin/sh\n"
        f'REAL_GIT="{REAL_GIT}"\n'
        "IS_PUSH=0\n"
        "IS_LS_REMOTE=0\n"
        'for arg in "$@"; do\n'
        '  if [ "$arg" = "push" ]; then IS_PUSH=1; fi\n'
        '  if [ "$arg" = "ls-remote" ]; then IS_LS_REMOTE=1; fi\n'
        "done\n"
        'if [ "$IS_PUSH" = "1" ]; then\n'
        f'  echo "$@" >> {str(log)!r}\n'
        '  "$REAL_GIT" "$@"\n'
        "  rc=$?\n"
        '  if [ "$rc" = "0" ]; then\n'
        f"    : > {str(marker)!r}\n"
        '    echo "fatal: the remote end hung up unexpectedly" >&2\n'
        "    exit 128\n"
        "  fi\n"
        '  exit "$rc"\n'
        "fi\n"
        f'if [ "$IS_LS_REMOTE" = "1" ] && [ -f {str(marker)!r} ]; then\n'
        '  echo "fatal: unable to access remote" >&2\n'
        "  exit 128\n"
        "fi\n"
        'exec "$REAL_GIT" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return wrapper


def test_merge_branch_preserves_unexpected_post_commit_tree_and_worktree(
    tmp_path: Path,
) -> None:
    from scripts import orca_merge_chain as chain

    fixture = _make_fixture(tmp_path)
    repo = fixture["repo"]
    _install_post_commit_tree_hook(repo)

    with pytest.raises(chain.ChainError) as excinfo:
        chain.merge_branch(
            repo,
            fixture["branch"],
            "merge: 판정 후보",
            expected_base=fixture["base_sha"],
            expected_head=fixture["candidate_sha"],
            expected_tree=fixture["merge_tree"],
            judge=True,
        )

    assert excinfo.value.step == "merge"
    assert excinfo.value.meta.get("reason") == "merge_result_mismatch"
    head = _git(repo, "rev-parse", "HEAD")
    assert head != fixture["base_sha"]
    assert _git(repo, "show", f"{head}:hook_commit.txt") == "hook"
    assert (repo / "shared.txt").read_text(encoding="utf-8") == "user pending\n"
    assert _git(repo, "diff", "--cached", "--name-only").splitlines() == ["staged_after_hook.txt"]
    assert (repo / "staged_after_hook.txt").read_text(encoding="utf-8") == "staged by hook\n"


def test_judge_preserves_unexpected_merge_state_and_stops_push_and_cleanup(
    tmp_path: Path,
) -> None:
    fixture = _make_fixture(tmp_path)
    repo = fixture["repo"]
    _install_post_commit_tree_hook(repo)

    proc, payload = _run_cli(fixture, _judge_argv(fixture))

    assert proc.returncode != 0
    assert payload.get("ok") is False
    assert payload.get("status") == "preserved_stop"
    assert payload.get("preserved_stop") is True
    assert payload.get("merged") == []
    step_names = [step.get("step") for step in payload.get("steps", [])]
    assert "merge" in step_names
    assert "push" not in step_names
    assert "cleanup" not in step_names
    assert payload.get("cleanup_pending") == []
    assert _git(fixture["remote"], "rev-parse", "refs/heads/main") == fixture["base_sha"]
    head = _git(repo, "rev-parse", "refs/heads/main")
    assert head != fixture["base_sha"]
    assert _git(repo, "show", f"{head}:hook_commit.txt") == "hook"
    assert (repo / "shared.txt").read_text(encoding="utf-8") == "user pending\n"
    assert "staged_after_hook.txt" in _git(repo, "diff", "--cached", "--name-only").splitlines()
    assert fixture["worktree"].exists()
    branch_lines = _git(repo, "branch", "--list", fixture["branch"]).splitlines()
    assert any(line.strip().lstrip("+* ") == fixture["branch"] for line in branch_lines)


def test_merge_branch_normal_merge_and_clean_verification_failure_contract(
    tmp_path: Path,
) -> None:
    from scripts import orca_merge_chain as chain

    fixture = _make_fixture(tmp_path)
    repo = fixture["repo"]
    short = chain.merge_branch(
        repo,
        fixture["branch"],
        "merge: 정상 계약",
        expected_base=fixture["base_sha"],
        expected_head=fixture["candidate_sha"],
        expected_tree=fixture["merge_tree"],
        judge=True,
    )
    merge_sha = _git(repo, "rev-parse", "HEAD")
    assert merge_sha.startswith(short)
    assert _git(repo, "show", "-s", "--format=%P", merge_sha).split() == [
        fixture["base_sha"],
        fixture["candidate_sha"],
    ]
    assert _git(repo, "rev-parse", f"{merge_sha}^{{tree}}") == fixture["merge_tree"]
    assert _git(repo, "status", "--porcelain", "--untracked-files=all") == ""
    assert not (repo / ".git" / "MERGE_HEAD").exists()

    clean_tmp = tmp_path / "clean_failure"
    clean_tmp.mkdir()
    clean_fixture = _make_fixture(clean_tmp)
    clean_repo = clean_fixture["repo"]
    wrong_tree = _git(clean_repo, "rev-parse", "refs/heads/main^{tree}")
    with pytest.raises(chain.ChainError) as excinfo:
        chain.merge_branch(
            clean_repo,
            clean_fixture["branch"],
            "merge: 검증 실패",
            expected_base=clean_fixture["base_sha"],
            expected_head=clean_fixture["candidate_sha"],
            expected_tree=wrong_tree,
            judge=True,
        )
    assert excinfo.value.meta.get("reason") == "merge_tree_mismatch"
    assert _git(clean_repo, "rev-parse", "HEAD") == clean_fixture["base_sha"]
    assert _git(clean_repo, "status", "--porcelain", "--untracked-files=all") == ""
    assert not (clean_repo / ".git" / "MERGE_HEAD").exists()


def test_push_base_preserves_local_merge_when_remote_lookup_unavailable_after_loss(
    tmp_path: Path,
) -> None:
    from scripts import orca_merge_chain as chain

    fixture = _make_fixture(tmp_path)
    repo = fixture["repo"]
    _git(repo, "merge", "--no-ff", "-m", "merge: 판정 후보", fixture["candidate_sha"])
    merge_sha = _git(repo, "rev-parse", "refs/heads/main")
    marker = tmp_path / "pushed.marker"
    log = tmp_path / "git_calls.log"
    wrapper = _git_wrapper_lookup_unavailable_after_push(tmp_path, log=log, marker=marker)
    old_path = os.environ.get("PATH", "")
    os.environ["PATH"] = f"{wrapper.parent}{os.pathsep}{old_path}"
    try:
        with pytest.raises(chain.ChainError) as excinfo:
            chain.push_base(
                repo,
                "origin",
                "main",
                expected_sha=merge_sha,
                expected_remote=fixture["base_sha"],
            )
    finally:
        os.environ["PATH"] = old_path
    assert excinfo.value.step == "push"
    assert "확인할 수 없습니다" in excinfo.value.detail
    assert marker.exists()
    assert _git(repo, "rev-parse", "refs/heads/main") == merge_sha
    assert (repo / "shared.txt").read_text(encoding="utf-8") == "candidate\n"
    assert _git(fixture["remote"], "rev-parse", "refs/heads/main") == merge_sha


def test_judge_preserves_local_merge_and_exit_state_when_remote_lookup_unavailable_after_loss(
    tmp_path: Path,
) -> None:
    fixture = _make_fixture(tmp_path)
    marker = tmp_path / "pushed.marker"
    log = tmp_path / "git_calls.log"
    wrapper = _git_wrapper_lookup_unavailable_after_push(tmp_path, log=log, marker=marker)
    env = dict(os.environ)
    env["PATH"] = f"{wrapper.parent}{os.pathsep}{env.get('PATH', '')}"

    proc, payload = _run_cli(fixture, _judge_argv(fixture), env=env)

    assert proc.returncode != 0
    assert payload.get("ok") is False
    assert payload.get("status") == "local_merge_only"
    assert payload.get("stopped", {}).get("step") == "push"
    assert payload.get("merged") == []
    assert marker.exists()
    repo = fixture["repo"]
    merge_sha = _git(repo, "rev-parse", "refs/heads/main")
    assert merge_sha != fixture["base_sha"]
    assert _git(fixture["remote"], "rev-parse", "refs/heads/main") == merge_sha
    assert _git(repo, "show", "-s", "--format=%P", merge_sha).split() == [
        fixture["base_sha"],
        fixture["candidate_sha"],
    ]
    assert _git(repo, "rev-parse", f"{merge_sha}^{{tree}}") == fixture["merge_tree"]
    assert (repo / "shared.txt").read_text(encoding="utf-8") == "candidate\n"
    assert _git(repo, "status", "--porcelain", "--untracked-files=all") == ""
    assert fixture["worktree"].exists()
    branch_lines = _git(repo, "branch", "--list", fixture["branch"]).splitlines()
    assert any(line.strip().lstrip("+* ") == fixture["branch"] for line in branch_lines)
    assert not any(step.get("step") == "cleanup" for step in payload.get("steps", []))
