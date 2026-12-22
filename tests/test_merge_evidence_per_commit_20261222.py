"""Level 1 strict 증거의 커밋별 보관과 실제 prepare-commit-msg 훅 통과 시험."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MERGE_CHAIN = PROJECT_ROOT / "scripts" / "orca_merge_chain.py"
PREMERGE_LEVEL1 = PROJECT_ROOT / "scripts" / "premerge_level1_gate.py"
EVIDENCE_SCHEMA = "LEVEL1_STRICT_EVIDENCE_V1"
TARGET_SHA = "c0ffee1234567890abcdef1234567890abcdef12"
OTHER_SHA = "1111111111111111111111111111111111111111"

FAKE_LEVEL1_TEMPLATE = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

sys.path.insert(0, __PROJECT_ROOT__)
from scripts.orca_level1_gate import record_strict_evidence

argv = sys.argv[1:]
branch = argv[argv.index("--branch") + 1] if "--branch" in argv else ""
repo = Path(argv[argv.index("--repo") + 1]) if "--repo" in argv else Path(".")
base = argv[argv.index("--base") + 1] if "--base" in argv else "main"
capsule_arg = argv[argv.index("--capsule") + 1] if "--capsule" in argv else ""
capsule = Path(capsule_arg) if capsule_arg else None
with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"script": "level1", "branch": branch}) + chr(10))
skip = os.environ.get("FAKE_SKIP_EVIDENCE_BRANCH", "")
if skip == branch or skip == "*":
    print(json.dumps({"verdict": "pass", "gates": {}}))
    sys.exit(0)
code, note = record_strict_evidence(repo=repo, branch=branch, base=base, capsule=capsule)
if code != 0:
    print(json.dumps({"verdict": "fail", "gates": {}, "error": note}))
    sys.exit(code)
print(json.dumps({"verdict": "pass", "gates": {}}))
"""

FAKE_FULL_SUITE = """\
#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path

argv = sys.argv[1:]
with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"script": "full_suite", "argv": argv}) + chr(10))
if "--batch-plan" in argv and "--evidence-path" in argv:
    plan_path = Path(argv[argv.index("--batch-plan") + 1])
    evidence_path = Path(argv[argv.index("--evidence-path") + 1])
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    ).stdout.strip()
    evidence = {
        "kind": "batch",
        "suite": "full",
        "target": "tests/",
        "command": "uv run pytest tests/ -q -m not data_assets",
        "base": plan.get("base", "main"),
        "base_tree": plan["base_tree"],
        "branches": plan["branches"],
        "steps": plan["steps"],
        "final_tree": plan["final_tree"],
        "tree": plan["final_tree"],
        "commit": head,
        "branch": "main",
        "worktree_clean": True,
        "exit_code": 0,
        "summary": "7 passed in 1.00s",
    }
    evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
print("7 passed in 1.00s")
"""

FAKE_VALIDATE = """\
#!/usr/bin/env python3
print("통과")
"""

FAKE_ORCA_BODY = (
    "#!/usr/bin/env python3\n"
    "import json, os, subprocess, sys\n"
    "args = sys.argv[1:]\n"
    "if args[:2] == ['worktree', 'rm']:\n"
    "    selector = args[args.index('--worktree') + 1] if '--worktree' in args else ''\n"
    "    wt = selector[5:] if selector.startswith('path:') else selector\n"
    "    if wt:\n"
    "        subprocess.run(['git', '-C', os.environ['FAKE_REPO'], 'worktree', 'remove', '--force', wt], check=False)\n"
    "    print(json.dumps({'ok': True, 'result': {'removed': True}}))\n"
    "    sys.exit(0)\n"
    "print(json.dumps({'ok': True, 'result': {}}))\n"
)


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


def _install_level1_hook(repo: Path) -> None:
    hook = repo / ".git" / "hooks" / "prepare-commit-msg"
    hook.parent.mkdir(parents=True, exist_ok=True)
    python_bin = Path(sys.executable).resolve().as_posix()
    script = PREMERGE_LEVEL1.resolve().as_posix()
    hook.write_text(
        f'#!/bin/sh\nexec "{python_bin}" "{script}"\n',
        encoding="utf-8",
        newline="\n",
    )
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _fixture(tmp_path: Path) -> dict[str, object]:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")
    scripts = repo / "scripts"
    scripts.mkdir()
    level1_body = FAKE_LEVEL1_TEMPLATE.replace(
        "__PROJECT_ROOT__", repr(PROJECT_ROOT.resolve().as_posix())
    )
    _executable(scripts / "orca_level1_gate.py", level1_body)
    _executable(scripts / "premerge_full_suite_gate.py", FAKE_FULL_SUITE)
    _executable(scripts / "validate_agent_rules.py", FAKE_VALIDATE)
    (repo / ".gitignore").write_text(
        ".orca/\n.cache/\n.pytest_cache/\n__pycache__/\n.ruff_cache/\n.mypy_cache/\n"
        ".env\n.venv/\n.hypothesis/\ncatboost_info/\n",
        encoding="utf-8",
    )
    state_dir = repo / "docs" / "context"
    state_dir.mkdir(parents=True)
    (state_dir / "CURRENT_STATE.md").write_text(
        "# 현재 상태\n\n- **source_commit**: `00000000`\n",
        encoding="utf-8",
    )
    (repo / "shared.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: 기준 커밋")

    remote = tmp_path / "remote.git"
    _run(["git", "init", "--bare", str(remote)], tmp_path)
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "origin", "main")

    log = tmp_path / "fake.log"
    env = dict(os.environ)
    env["FAKE_LOG"] = str(log)
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    if os.name == "nt":
        impl = _executable(bindir / "orca_impl.py", FAKE_ORCA_BODY)
        orca = bindir / "orca.cmd"
        orca.write_text(f'@"{sys.executable}" "{impl}" %*\r\n', encoding="utf-8")
    else:
        orca = _executable(bindir / "orca", FAKE_ORCA_BODY)
    env["PATH"] = f"{orca.parent}{os.pathsep}{env.get('PATH', '')}"
    env["ORCA_BIN"] = str(orca)
    env["FAKE_REPO"] = str(repo)
    return {"repo": repo, "remote": remote, "log": log, "env": env}


def _add_branch(repo: Path, wt: Path, branch: str, filename: str, message: str) -> None:
    _git(repo, "worktree", "add", "-b", branch, str(wt), "main")
    (wt / filename).write_text(f"{branch}\n", encoding="utf-8")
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


def test_batch_three_branches_passes_real_level1_hook_with_per_commit_evidence(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    repo = fixture["repo"]
    branch_shas: dict[str, str] = {}
    for index in (1, 2, 3):
        branch = f"feat/b{index}"
        _add_branch(
            repo, tmp_path / f"wt_b{index}", branch, f"b{index}.txt", f"feat: {index}번 브랜치"
        )
        branch_shas[branch] = _git(repo, "rev-parse", branch).stdout.strip()
    _install_level1_hook(repo)

    proc = _run(
        [
            sys.executable,
            str(MERGE_CHAIN),
            "--batch",
            "feat/b1",
            "feat/b2",
            "feat/b3",
            "--repo",
            str(repo),
            "--json",
        ],
        tmp_path,
        env=fixture["env"],
    )

    assert proc.returncode == 0, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["merged"] == ["feat/b1", "feat/b2", "feat/b3"]

    merges = _git(repo, "log", "--merges", "--format=%s", "main").stdout.splitlines()
    assert len(merges) == 3
    for branch, sha in branch_shas.items():
        commit_file = repo / ".cache" / "level1_strict_evidence" / f"{sha}.json"
        assert commit_file.is_file(), branch
        evidence = json.loads(commit_file.read_text(encoding="utf-8"))
        assert evidence["schema"] == EVIDENCE_SCHEMA
        assert evidence["commit"] == sha
        assert evidence["strict"] is True
        assert evidence["verdict"] == "pass"
    single_file = repo / ".cache" / "level1_strict_evidence.json"
    assert single_file.is_file()
    assert json.loads(single_file.read_text(encoding="utf-8"))["schema"] == EVIDENCE_SCHEMA

    parents = _git(repo, "log", "--merges", "-3", "--format=%P", "main").stdout.splitlines()
    merged_seconds = {line.split()[1] for line in parents if len(line.split()) >= 2}
    assert merged_seconds == set(branch_shas.values())


def test_batch_branch_without_evidence_is_rejected_by_hook_and_rolled_back(
    tmp_path: Path,
) -> None:
    fixture = _fixture(tmp_path)
    repo = fixture["repo"]
    for index in (1, 2):
        _add_branch(
            repo,
            tmp_path / f"wt_b{index}",
            f"feat/b{index}",
            f"b{index}.txt",
            f"feat: {index}번 브랜치",
        )
    head_before = _git(repo, "rev-parse", "main").stdout.strip()
    _install_level1_hook(repo)
    env = dict(fixture["env"])
    env["FAKE_SKIP_EVIDENCE_BRANCH"] = "feat/b2"

    proc = _run(
        [
            sys.executable,
            str(MERGE_CHAIN),
            "--batch",
            "feat/b1",
            "feat/b2",
            "--repo",
            str(repo),
            "--json",
        ],
        tmp_path,
        env=env,
    )

    assert proc.returncode == 1, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["stopped"]["step"] == "merge"
    assert "Level 1 strict" in payload["stopped"]["detail"]
    assert _git(repo, "rev-parse", "main").stdout.strip() == head_before
    assert not (repo / "b1.txt").exists()
    assert not (repo / "b2.txt").exists()


def _make_runner():
    def mock_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        cmd_list = list(cmd)
        if cmd_list == ["git", "branch", "--show-current"]:
            return subprocess.CompletedProcess(cmd_list, 0, stdout="main\n", stderr="")
        if cmd_list == ["git", "rev-parse", "--git-path", "MERGE_HEAD"]:
            return subprocess.CompletedProcess(cmd_list, 1, stdout="", stderr="not a git path")
        if cmd_list == ["git", "rev-parse", "--git-common-dir"]:
            return subprocess.CompletedProcess(cmd_list, 0, stdout=".git\n", stderr="")
        if cmd_list == ["git", "rev-parse", "--verify", "MERGE_HEAD"]:
            return subprocess.CompletedProcess(cmd_list, 0, stdout=f"{TARGET_SHA}\n", stderr="")
        if len(cmd_list) >= 4 and cmd_list[:3] == ["git", "rev-parse", "--verify"]:
            ref = cmd_list[3].replace("^{commit}", "")
            return subprocess.CompletedProcess(cmd_list, 0, stdout=f"{ref}\n", stderr="")
        return subprocess.CompletedProcess(cmd_list, 0, stdout="", stderr="")

    return mock_runner


def _write_evidence(path: Path, **overrides: object) -> Path:
    data: dict[str, object] = {
        "schema": EVIDENCE_SCHEMA,
        "commit": TARGET_SHA,
        "branch": "feat/b1",
        "base": "main",
        "capsule": None,
        "strict": True,
        "verdict": "pass",
        "recorded_at": "2026-12-22T00:00:00+00:00",
    }
    data.update(overrides)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def test_hook_prefers_per_commit_evidence_and_keeps_fail_closed(
    tmp_path: Path, monkeypatch
) -> None:
    from scripts.premerge_level1_gate import BYPASS_ENV_VAR, verify_premerge_gate

    monkeypatch.delenv(BYPASS_ENV_VAR, raising=False)
    runner = _make_runner()
    single = tmp_path / "level1_strict_evidence.json"
    commit_file = tmp_path / "level1_strict_evidence" / f"{TARGET_SHA}.json"

    _write_evidence(single, commit=OTHER_SHA)
    _write_evidence(commit_file)
    code, message = verify_premerge_gate(evidence_path=single, runner=runner)
    assert code == 0, message

    _write_evidence(commit_file, schema="OTHER_SCHEMA")
    code, message = verify_premerge_gate(evidence_path=single, runner=runner)
    assert code == 1, message
    assert "schema" in message

    _write_evidence(commit_file, strict=False)
    code, message = verify_premerge_gate(evidence_path=single, runner=runner)
    assert code == 1, message
    assert "strict" in message

    _write_evidence(commit_file, verdict="fail")
    code, message = verify_premerge_gate(evidence_path=single, runner=runner)
    assert code == 1, message
    assert "verdict" in message

    _write_evidence(commit_file, commit=OTHER_SHA)
    code, message = verify_premerge_gate(evidence_path=single, runner=runner)
    assert code == 1, message
    assert "일치하지 않습니다" in message

    commit_file.write_text("{not json", encoding="utf-8")
    code, message = verify_premerge_gate(evidence_path=single, runner=runner)
    assert code == 1, message
    assert "JSON" in message

    commit_file.unlink()
    code, message = verify_premerge_gate(evidence_path=single, runner=runner)
    assert code == 1, message
    assert "일치하지 않습니다" in message

    single.unlink()
    code, message = verify_premerge_gate(evidence_path=single, runner=runner)
    assert code == 1, message
    assert "존재하지 않습니다" in message
