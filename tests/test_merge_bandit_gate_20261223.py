"""병합 전 bandit 보안 게이트 회귀 시험(2026-12-23).

Capsule 검증 명령 허용 목록은 CI 와 같은 bandit 형태만 받고, 병합 체인은
src/·scripts/ 의 파이썬이 바뀐 병합 결과를 푸시 전에 직접 검사해야 합니다.
"""

from __future__ import annotations

import argparse
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
MERGE_CHAIN = REPO_ROOT / "scripts" / "orca_merge_chain.py"

LEVEL1_OK_SCRIPT = """\
#!/usr/bin/env python3
import json

print(json.dumps({"verdict": "pass", "gates": {}}))
"""

FULL_SUITE_OK = """\
#!/usr/bin/env python3
import json
import subprocess
import sys
from pathlib import Path

argv = sys.argv[1:]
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
        "summary": "1 passed in 0.10s",
    }
    evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
print("1 passed in 0.10s")
"""

FAKE_VALIDATE = """\
#!/usr/bin/env python3
print("통과")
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


def _fixture(tmp_path: Path, *, branch: str, changed_rel: str, content: str) -> dict[str, Any]:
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

    worktree = tmp_path / "wt"
    _git(repo, "worktree", "add", "-b", branch, str(worktree), "main")
    changed = worktree / changed_rel
    changed.parent.mkdir(parents=True, exist_ok=True)
    changed.write_text(content, encoding="utf-8")
    _git(worktree, "add", ".")
    _git(worktree, "commit", "-m", "feat: 병합 대상 변경")
    _git(repo, "push", "origin", branch)

    capsule = tmp_path / "capsules" / "task_x" / "capsule.yaml"
    _executable(
        capsule, f'schema: ORCA_TASK_CAPSULE_V2\nallowed_write_files:\n  - "{changed_rel}"\n'
    )

    orca_body = ORCA_RM_SCRIPT.replace("REPO_PLACEHOLDER", str(repo).replace("\\", "\\\\"))
    if os.name == "nt":
        impl = _executable(tmp_path / "bin" / "orca_impl.py", orca_body)
        orca_bin = tmp_path / "bin" / "orca.cmd"
        orca_bin.write_text(f'@"{sys.executable}" "{impl}" %*\r\n', encoding="utf-8")
    else:
        orca_bin = _executable(tmp_path / "bin" / "orca", orca_body)
    return {
        "repo": repo,
        "remote": remote,
        "branch": branch,
        "capsule": capsule,
        "orca_bin": orca_bin,
    }


def _single_args(fixture: dict[str, Any]) -> argparse.Namespace:
    return argparse.Namespace(
        repo=str(fixture["repo"]),
        base="main",
        remote="origin",
        branches=[fixture["branch"]],
        capsule=str(fixture["capsule"]),
        message=None,
        verify=[],
        tests=[],
        keep_remote_branch=False,
        archive_cache=False,
    )


def _install_bandit_stub(
    monkeypatch: Any,
    *,
    exit_code: int = 0,
    missing: bool = False,
    timeout: bool = False,
    calls: list[list[str]] | None = None,
) -> None:
    import scripts.orca_merge_chain as chain

    original = chain._run

    def stub(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if list(argv[:2]) == ["uv", "run"] and "bandit" in argv:
            if calls is not None:
                calls.append(list(argv))
            if missing:
                raise chain.ChainError("command", "명령을 찾을 수 없습니다: uv")
            if timeout:
                raise chain.ChainError(
                    "timeout",
                    f"명령이 제한 시간(600초)을 초과했습니다: {' '.join(argv)}",
                )
            return subprocess.CompletedProcess(
                argv, exit_code, "", "B105 hardcoded password" if exit_code else ""
            )
        return original(argv, **kwargs)

    monkeypatch.setattr(chain, "_run", stub)


def _remote_main(remote: Path) -> str:
    return _git(remote, "rev-parse", "main").stdout.strip()


def test_parse_verification_command_allows_ci_bandit_forms_only() -> None:
    from scripts.orca_level1_gate import parse_verification_command

    plain = parse_verification_command("uv run bandit -c pyproject.toml -r src/ scripts/")
    assert plain.argv == [
        "uv",
        "run",
        "bandit",
        "-c",
        "pyproject.toml",
        "-r",
        "src/",
        "scripts/",
    ]
    quiet = parse_verification_command("uv run bandit -q -c pyproject.toml -r src/ scripts/")
    assert quiet.argv == [
        "uv",
        "run",
        "bandit",
        "-q",
        "-c",
        "pyproject.toml",
        "-r",
        "src/",
        "scripts/",
    ]
    bare = parse_verification_command("bandit -c pyproject.toml -r src/ scripts/")
    assert bare.argv == plain.argv

    rejected = [
        "uv run bandit --exit-zero -c pyproject.toml -r src/ scripts/",
        "uv run bandit -ll -c pyproject.toml -r src/ scripts/",
        "uv run bandit -c pyproject.toml -r .",
        "uv run bandit -c pyproject.toml -r src/ scripts/ tests/",
        "uv run bandit -c other.toml -r src/ scripts/",
        "uv run bandit -c pyproject.toml -r src/ scripts/ -s B105",
        "uv run bandit -c pyproject.toml -r src/ scripts/ -x scripts/eval.py",
        "uv run bandit -q -q -c pyproject.toml -r src/ scripts/",
    ]
    for command in rejected:
        try:
            parse_verification_command(command)
        except ValueError:
            continue
        raise AssertionError(f"허용되지 않아야 할 명령: {command}")


def test_level1_paths_do_not_require_bandit_capability() -> None:
    from scripts.orca_level1_gate import required_capabilities

    required = required_capabilities(["src/app.py", "scripts/tool.py"])
    assert not any("bandit" in capability for capability in required)


def test_single_merge_bandit_failure_blocks_push_and_rolls_back(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import scripts.orca_merge_chain as chain

    fixture = _fixture(
        tmp_path,
        branch="feat/security",
        changed_rel="scripts/guarded.py",
        content="print('ok')\n",
    )
    remote = fixture["remote"]
    repo = fixture["repo"]
    before_remote = _remote_main(remote)
    before_local = _git(repo, "rev-parse", "main").stdout.strip()
    calls: list[list[str]] = []
    _install_bandit_stub(monkeypatch, exit_code=1, calls=calls)

    payload = chain.run_chain_single(_single_args(fixture))

    assert payload["ok"] is False
    assert payload["stopped"]["step"] == "bandit"
    assert "bandit 검사 실패" in payload["stopped"]["detail"]
    assert calls
    assert calls[-1][2:] == [
        "bandit",
        "-c",
        "pyproject.toml",
        "-r",
        "src/",
        "scripts/",
    ]
    assert _remote_main(remote) == before_remote
    assert _git(repo, "rev-parse", "main").stdout.strip() == before_local
    assert not any(step.get("step") == "push" for step in payload["steps"])


def test_single_merge_without_src_or_scripts_python_skips_bandit(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import scripts.orca_merge_chain as chain

    fixture = _fixture(
        tmp_path,
        branch="feat/docs",
        changed_rel="docs/note.md",
        content="# 문서\n",
    )
    monkeypatch.setenv("ORCA_BIN", str(fixture["orca_bin"]))
    calls: list[list[str]] = []
    _install_bandit_stub(monkeypatch, calls=calls)

    payload = chain.run_chain_single(_single_args(fixture))

    assert payload["ok"] is True
    assert calls == []
    assert any(
        step.get("step") == "bandit" and step.get("status") == "skipped"
        for step in payload["steps"]
    )


def test_single_merge_blocks_when_bandit_cannot_execute(tmp_path: Path, monkeypatch: Any) -> None:
    import scripts.orca_merge_chain as chain

    fixture = _fixture(
        tmp_path,
        branch="feat/unavailable",
        changed_rel="src/new_module.py",
        content="VALUE = 1\n",
    )
    remote = fixture["remote"]
    before_remote = _remote_main(remote)
    _install_bandit_stub(monkeypatch, missing=True)

    payload = chain.run_chain_single(_single_args(fixture))

    assert payload["ok"] is False
    assert payload["stopped"]["step"] == "bandit"
    assert "실행할 수 없" in payload["stopped"]["detail"]
    assert _remote_main(remote) == before_remote


def test_batch_merge_bandit_failure_blocks_push_and_rolls_back(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import scripts.orca_merge_chain as chain

    fixture = _fixture(
        tmp_path,
        branch="feat/batch-security",
        changed_rel="src/batch_guarded.py",
        content="print('batch')\n",
    )
    remote = fixture["remote"]
    repo = fixture["repo"]
    before_remote = _remote_main(remote)
    before_local = _git(repo, "rev-parse", "main").stdout.strip()
    calls: list[list[str]] = []
    _install_bandit_stub(monkeypatch, exit_code=1, calls=calls)

    args = _single_args(fixture)
    args.expected_head = None
    args.batch_capsule = None
    args.batch_message = None
    args.allow_rework_round_exceed = False
    payload = chain.run_batch_chain(args)

    assert payload["ok"] is False
    assert payload["stopped"]["step"] == "bandit"
    assert calls
    assert _remote_main(remote) == before_remote
    assert _git(repo, "rev-parse", "main").stdout.strip() == before_local
    assert payload["rollback"]["reason"] == "rolled_back"


def test_single_merge_bandit_pass_then_pushes_main(tmp_path: Path, monkeypatch: Any) -> None:
    import scripts.orca_merge_chain as chain

    fixture = _fixture(
        tmp_path,
        branch="feat/bandit-pass",
        changed_rel="scripts/clean.py",
        content="VALUE = 1\n",
    )
    remote = fixture["remote"]
    repo = fixture["repo"]
    before_remote = _remote_main(remote)
    monkeypatch.setenv("ORCA_BIN", str(fixture["orca_bin"]))
    calls: list[list[str]] = []
    _install_bandit_stub(monkeypatch, exit_code=0, calls=calls)

    payload = chain.run_chain_single(_single_args(fixture))

    assert payload["ok"] is True
    assert calls
    assert calls[-1][2:] == [
        "bandit",
        "-c",
        "pyproject.toml",
        "-r",
        "src/",
        "scripts/",
    ]
    bandit_steps = [step for step in payload["steps"] if step.get("step") == "bandit"]
    assert bandit_steps
    assert bandit_steps[-1]["status"] == "ok"
    push_steps = [step for step in payload["steps"] if step.get("step") == "push"]
    assert push_steps
    assert push_steps[-1]["status"] == "ok"
    local_main = _git(repo, "rev-parse", "main").stdout.strip()
    assert _remote_main(remote) == local_main
    assert local_main != before_remote


def test_single_merge_bandit_timeout_blocks_push_and_rolls_back(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import scripts.orca_merge_chain as chain

    fixture = _fixture(
        tmp_path,
        branch="feat/bandit-timeout",
        changed_rel="src/slow.py",
        content="VALUE = 1\n",
    )
    remote = fixture["remote"]
    repo = fixture["repo"]
    before_remote = _remote_main(remote)
    before_local = _git(repo, "rev-parse", "main").stdout.strip()
    calls: list[list[str]] = []
    _install_bandit_stub(monkeypatch, timeout=True, calls=calls)

    payload = chain.run_chain_single(_single_args(fixture))

    assert payload["ok"] is False
    assert payload["stopped"]["step"] == "bandit"
    assert "제한 시간" in payload["stopped"]["detail"]
    assert "초과" in payload["stopped"]["detail"]
    assert calls
    assert _remote_main(remote) == before_remote
    assert _git(repo, "rev-parse", "main").stdout.strip() == before_local
    assert not any(step.get("step") == "push" for step in payload["steps"])


def test_batch_merge_docs_only_skips_bandit_and_pushes(tmp_path: Path, monkeypatch: Any) -> None:
    import scripts.orca_merge_chain as chain

    fixture = _fixture(
        tmp_path,
        branch="feat/batch-docs",
        changed_rel="docs/batch_note.md",
        content="# 배치 문서\n",
    )
    remote = fixture["remote"]
    repo = fixture["repo"]
    before_remote = _remote_main(remote)
    monkeypatch.setenv("ORCA_BIN", str(fixture["orca_bin"]))
    calls: list[list[str]] = []
    _install_bandit_stub(monkeypatch, calls=calls)

    args = _single_args(fixture)
    args.expected_head = None
    args.batch_capsule = None
    args.batch_message = None
    args.allow_rework_round_exceed = False
    payload = chain.run_batch_chain(args)

    assert payload["ok"] is True
    assert calls == []
    bandit_steps = [step for step in payload["steps"] if step.get("step") == "bandit"]
    assert bandit_steps
    assert bandit_steps[-1]["status"] == "skipped"
    push_steps = [step for step in payload["steps"] if step.get("step") == "push"]
    assert push_steps
    assert push_steps[-1]["status"] == "ok"
    local_main = _git(repo, "rev-parse", "main").stdout.strip()
    assert _remote_main(remote) == local_main
    assert local_main != before_remote
