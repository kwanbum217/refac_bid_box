"""launchd 최소 환경 실행 회귀 시험(2026-12-21).

자동 병합이 원 빌더 Capsule 을 병합 체인에 명시적으로 넘기고, 하위 프로세스
환경에서 VIRTUAL_ENV·UV_RUN_RECURSION_DEPTH·GIT_*·PYTHONPATH 를 제거하며
로케일과 UTF-8 을 고정하는지 확인합니다.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

FAKE_CHAIN = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

record = {
    "argv": sys.argv[1:],
    "env": {
        key: value
        for key, value in os.environ.items()
        if key
        in {
            "VIRTUAL_ENV",
            "UV_RUN_RECURSION_DEPTH",
            "GIT_DIR",
            "PYTHONPATH",
            "LANG",
            "LC_ALL",
            "PYTHONUTF8",
            "PYTHONIOENCODING",
            "FAKE_CHAIN_OUT",
        }
    },
    "cwd": os.getcwd(),
}
Path(os.environ["FAKE_CHAIN_OUT"]).write_text(
    json.dumps(record, ensure_ascii=False), encoding="utf-8"
)
sys.exit(1)
"""


def test_merge_chain_capsule_uses_builder_capsule() -> None:
    from scripts.orca_auto_merge import merge_chain_capsule

    assert (
        merge_chain_capsule({"builder_capsule": "/repo/.orca/capsules/task_a/capsule.yaml"})
        == "/repo/.orca/capsules/task_a/capsule.yaml"
    )
    assert merge_chain_capsule({"builder_capsule": ""}) is None
    assert merge_chain_capsule({"builder_capsule": None}) is None
    assert merge_chain_capsule({}) is None


def test_normalized_subprocess_env_removes_launchd_volatile_values() -> None:
    from scripts.orca_contract import normalized_subprocess_env

    base = {
        "PATH": "/usr/bin:/bin",
        "HOME": "/Users/someone",
        "VIRTUAL_ENV": "/repo/.venv",
        "UV_RUN_RECURSION_DEPTH": "1",
        "GIT_DIR": "/repo/.git",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "core.hooksPath",
        "PYTHONPATH": "/polluted",
        "LANG": "ko_KR.UTF-8",
        "LC_CTYPE": "ko_KR.UTF-8",
        "FAKE_KEEP": "yes",
    }
    env = normalized_subprocess_env(base)
    assert env["FAKE_KEEP"] == "yes"
    assert env["HOME"] == "/Users/someone"
    for dropped in (
        "VIRTUAL_ENV",
        "UV_RUN_RECURSION_DEPTH",
        "GIT_DIR",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_KEY_0",
        "PYTHONPATH",
        "LC_CTYPE",
    ):
        assert dropped not in env
    assert env["LANG"] == "en_US.UTF-8"
    assert env["LC_ALL"] == "en_US.UTF-8"
    assert env["PYTHONUTF8"] == "1"
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert "/opt/homebrew/bin" in env["PATH"].split(os.pathsep)


def test_run_merge_chain_passes_capsule_and_cleans_env(tmp_path: Path, monkeypatch) -> None:
    from scripts.orca_auto_merge import run_merge_chain

    repo = tmp_path / "repo"
    script = repo / "scripts" / "orca_merge_chain.py"
    script.parent.mkdir(parents=True)
    script.write_text(FAKE_CHAIN, encoding="utf-8")
    out = tmp_path / "chain.json"
    capsule = "/repo/.orca/capsules/task_builder/capsule.yaml"
    monkeypatch.setenv("FAKE_CHAIN_OUT", str(out))
    monkeypatch.setenv("VIRTUAL_ENV", "/repo/.venv")
    monkeypatch.setenv("UV_RUN_RECURSION_DEPTH", "1")
    monkeypatch.setenv("GIT_DIR", "/repo/.git")
    monkeypatch.setenv("PYTHONPATH", "/polluted")
    monkeypatch.setenv("LANG", "ko_KR.UTF-8")

    proc = run_merge_chain(
        repo,
        "feat/launchd",
        base="main",
        remote="origin",
        message="merge: 시험",
        verify_commands=("uv run mypy src",),
        archive_cache=False,
        capsule=capsule,
    )
    assert proc.returncode == 1
    record = json.loads(out.read_text(encoding="utf-8"))
    argv = record["argv"]
    assert argv[argv.index("--capsule") + 1] == capsule
    assert record["cwd"] == str(repo)
    env = record["env"]
    assert "VIRTUAL_ENV" not in env
    assert "UV_RUN_RECURSION_DEPTH" not in env
    assert "GIT_DIR" not in env
    assert "PYTHONPATH" not in env
    assert env["LC_ALL"] == "en_US.UTF-8"
    assert env["LANG"] == "en_US.UTF-8"
    assert env["PYTHONUTF8"] == "1"
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["FAKE_CHAIN_OUT"] == str(out)


def test_run_merge_chain_without_capsule_keeps_worktree_fallback(
    tmp_path: Path, monkeypatch
) -> None:
    from scripts.orca_auto_merge import run_merge_chain

    repo = tmp_path / "repo"
    script = repo / "scripts" / "orca_merge_chain.py"
    script.parent.mkdir(parents=True)
    script.write_text(FAKE_CHAIN, encoding="utf-8")
    out = tmp_path / "chain.json"
    monkeypatch.setenv("FAKE_CHAIN_OUT", str(out))
    proc = run_merge_chain(repo, "feat/launchd", archive_cache=False)
    assert proc.returncode == 1
    argv = json.loads(out.read_text(encoding="utf-8"))["argv"]
    assert "--capsule" not in argv
