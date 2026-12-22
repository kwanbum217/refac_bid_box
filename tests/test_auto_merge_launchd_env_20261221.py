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
        "ORCA_TERMINAL_HANDLE": "term_parent",
        "ORCA_USER_DATA_PATH": "/tmp/orca-parent",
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
        "ORCA_TERMINAL_HANDLE",
        "ORCA_USER_DATA_PATH",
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


def test_launchd_plist_sets_locale_and_utf8_environment() -> None:
    import plistlib

    plist = plistlib.loads(Path("ops/launchd/com.refacbidbox.auto-merge.plist").read_bytes())
    env = plist["EnvironmentVariables"]
    assert env["PATH"]
    assert env["HOME"]
    assert env["LANG"]
    assert env["LC_ALL"] == "en_US.UTF-8"
    assert env["PYTHONUTF8"] == "1"
    assert env["PYTHONIOENCODING"] == "utf-8"
    args = plist["ProgramArguments"]
    for flag in ("--once", "--run-id", "--notify"):
        assert flag in args


def test_launchd_plist_does_not_throttle_full_suite() -> None:
    import plistlib

    plist = plistlib.loads(Path("ops/launchd/com.refacbidbox.auto-merge.plist").read_bytes())
    assert plist["ProcessType"] == "Standard"


def _set_volatile_launchd_env(monkeypatch) -> None:
    monkeypatch.setenv("VIRTUAL_ENV", "/repo/.venv")
    monkeypatch.setenv("UV_RUN_RECURSION_DEPTH", "1")
    monkeypatch.setenv("GIT_DIR", "/repo/.git")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.hooksPath")
    monkeypatch.setenv("PYTHONPATH", "/polluted")
    monkeypatch.setenv("LC_CTYPE", "ko_KR.UTF-8")
    monkeypatch.setenv("LANG", "ko_KR.UTF-8")
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", "term_parent")
    monkeypatch.setenv("ORCA_USER_DATA_PATH", "/tmp/orca-parent")


def _assert_normalized_env(env: dict[str, str], expected: dict[str, str]) -> None:
    assert env == expected
    for dropped in (
        "VIRTUAL_ENV",
        "UV_RUN_RECURSION_DEPTH",
        "GIT_DIR",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_KEY_0",
        "PYTHONPATH",
        "LC_CTYPE",
        "ORCA_TERMINAL_HANDLE",
        "ORCA_USER_DATA_PATH",
    ):
        assert dropped not in env
    assert env["LANG"] == "en_US.UTF-8"
    assert env["LC_ALL"] == "en_US.UTF-8"
    assert env["PYTHONUTF8"] == "1"
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert "/opt/homebrew/bin" in env["PATH"].split(os.pathsep)


def test_gate_subprocess_calls_pass_normalized_env(tmp_path: Path, monkeypatch) -> None:
    import subprocess

    from scripts import orca_level1_gate as gate
    from scripts.orca_contract import normalized_subprocess_env

    _set_volatile_launchd_env(monkeypatch)
    expected = normalized_subprocess_env()
    seen: list[dict[str, str] | None] = []

    def fake_run(argv, *args, **kwargs):
        cmd = [str(part) for part in argv]
        seen.append(kwargs.get("env"))
        junit = next((part for part in cmd if part.startswith("--junitxml=")), None)
        if junit is not None:
            Path(junit.split("=", 1)[1]).write_text(
                '<testsuite tests="1"><testcase classname="t" name="test_ok"/></testsuite>',
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(cmd, 0, "1 passed in 0.01s", "")
        if kwargs.get("text"):
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    from scripts.orca_process_tree import ProcessTreeResult

    def fake_run_tree(argv, *args, **kwargs):
        cmd = [str(part) for part in argv]
        seen.append(kwargs.get("env"))
        junit = next((part for part in cmd if part.startswith("--junitxml=")), None)
        if junit is not None:
            Path(junit.split("=", 1)[1]).write_text(
                '<testsuite tests="1"><testcase classname="t" name="test_ok"/></testsuite>',
                encoding="utf-8",
            )
        return ProcessTreeResult(
            returncode=0, stdout="1 passed in 0.01s", stderr="", timed_out=False
        )

    monkeypatch.setattr(gate, "run_process_tree", fake_run_tree)
    repo = tmp_path / "repo"
    repo.mkdir()
    destination = tmp_path / "destination"
    destination.mkdir()

    gate.run_command_safe(["echo", "ok"], repo, 5)
    gate._help_text(["uv"])
    assert gate._gate11_git_bytes(repo, ["archive", "--format=tar", "HEAD"], 5) == b""
    gate._gate11_extract_tree(repo, "HEAD", destination, 5)
    monkeypatch.setattr(gate, "_gate11_extract_tree", lambda *args, **kwargs: None)
    monkeypatch.setattr(gate, "_gate11_overlay_test_files", lambda *args, **kwargs: None)
    counts = gate._gate11_run_tree(
        repo, "main", "HEAD", destination, ["tests/test_x.py"], "python3", 5
    )

    assert counts.passed == 1
    assert len(seen) == 6
    for env in seen:
        assert env is not None
        _assert_normalized_env(env, expected)


def test_contract_subprocess_calls_pass_normalized_env(tmp_path: Path, monkeypatch) -> None:
    import subprocess

    from scripts import orca_contract
    from scripts.orca_contract import normalized_subprocess_env, verify_verification_truth

    _set_volatile_launchd_env(monkeypatch)
    expected = normalized_subprocess_env()
    seen: list[dict[str, str] | None] = []

    def fake_run(argv, *args, **kwargs):
        seen.append(kwargs.get("env"))
        return subprocess.CompletedProcess(list(argv), 0, "1 passed in 0.01s", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    from scripts.orca_process_tree import ProcessTreeResult

    def fake_run_tree(argv, *args, **kwargs):
        seen.append(kwargs.get("env"))
        return ProcessTreeResult(
            returncode=0, stdout="1 passed in 0.01s", stderr="", timed_out=False
        )

    monkeypatch.setattr(orca_contract, "run_process_tree", fake_run_tree)

    assert orca_contract._run_git_command(tmp_path, ["status"])[0] == 0
    verify_verification_truth(
        tmp_path,
        [{"command": "uv run pytest tests/test_x.py -q", "result": "1 passed in 0.01s"}],
        timeout=30,
        no_reuse=True,
    )

    assert len(seen) == 2
    for env in seen:
        assert env is not None
        _assert_normalized_env(env, expected)
