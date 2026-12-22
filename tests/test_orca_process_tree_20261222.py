"""공용 프로세스 묶음 실행 함수 회귀 시험(2026-12-22).

새 심볼은 시험 함수 안에서 import 해 기준 코드에서 수집 오류가 아니라
단언 실패로 떨어지게 합니다.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        # Windows 의 os.kill(pid, 0) 은 생존 확인이 아니라 CTRL_C_EVENT 전송입니다.
        listing = subprocess.run(  # noqa: S603 - 고정 tasklist 인자 목록입니다
            ["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],  # noqa: S607
            capture_output=True,
            timeout=15,
            check=True,
        )
        return f'"{pid}"'.encode() in listing.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        proc = subprocess.run(  # noqa: S603 - 고정 ps 인자 목록입니다
            ["ps", "-o", "stat=", "-p", str(pid)],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except OSError:
        return True
    if proc.returncode != 0:
        return False
    return "Z" not in proc.stdout


def _write_grandchild_script(tmp_path: Path) -> tuple[Path, Path]:
    pid_file = tmp_path / "grandchild.pid"
    child_script = tmp_path / "child.py"
    child_script.write_text(
        f"import os, time\nopen({str(pid_file)!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)\n",
        encoding="utf-8",
    )
    parent_script = tmp_path / "parent.py"
    parent_script.write_text(
        "import subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, {str(child_script)!r}])\n"
        "print('started', flush=True)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    return parent_script, pid_file


def _wait_for_pid_file(pid_file: Path, timeout: float = 5.0) -> int:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pid_file.exists():
            text = pid_file.read_text(encoding="utf-8").strip()
            if text.isdigit():
                return int(text)
        time.sleep(0.05)
    raise AssertionError("손자 프로세스 PID 파일이 생성되지 않음")


def test_run_process_tree_normal_completion_keeps_env_and_cwd(tmp_path: Path):
    from scripts.orca_process_tree import run_process_tree

    env = {**os.environ, "ORCA_PROCESS_TREE_TEST": "ok"}
    result = run_process_tree(
        [
            sys.executable,
            "-c",
            "import os; print(os.environ['ORCA_PROCESS_TREE_TEST']); print(os.getcwd())",
        ],
        cwd=tmp_path,
        timeout=10,
        env=env,
    )
    assert result.timed_out is False
    assert result.returncode == 0
    lines = result.stdout.splitlines()
    assert lines[0] == "ok"
    assert Path(lines[1]).resolve() == tmp_path.resolve()


def test_run_process_tree_uses_new_session_group(tmp_path: Path):
    if os.name == "nt":
        return
    from scripts.orca_process_tree import run_process_tree

    script = tmp_path / "group.py"
    script.write_text(
        "import os\nprint(os.getpgrp() == os.getpid())\n",
        encoding="utf-8",
    )
    result = run_process_tree([sys.executable, str(script)], cwd=tmp_path, timeout=10)
    assert result.timed_out is False
    assert result.stdout.strip() == "True"


def test_run_process_tree_timeout_kills_and_reaps_grandchild(tmp_path: Path):
    if os.name == "nt":
        return
    from scripts.orca_process_tree import run_process_tree

    parent_script, pid_file = _write_grandchild_script(tmp_path)
    result = run_process_tree(
        [sys.executable, str(parent_script)],
        cwd=tmp_path,
        timeout=1,
        grace_seconds=0.2,
    )
    assert result.timed_out is True
    assert "started" in result.stdout
    grandchild_pid = _wait_for_pid_file(pid_file)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and _pid_alive(grandchild_pid):
        time.sleep(0.05)
    assert _pid_alive(grandchild_pid) is False


def test_run_command_safe_uses_shared_process_tree(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from scripts import orca_level1_gate as gate
    from scripts.orca_process_tree import ProcessTreeResult

    captured = {}

    def fake_run(argv, cwd=None, timeout=None, env=None, grace_seconds=0.0):
        captured["argv"] = list(argv)
        captured["timeout"] = timeout
        return ProcessTreeResult(returncode=-9, stdout="out", stderr="err", timed_out=True)

    monkeypatch.setattr(gate, "run_process_tree", fake_run)
    code, stdout, stderr, timed_out = gate.run_command_safe(["pytest", "-q"], tmp_path, 3)
    assert code == -1
    assert (stdout, stderr, timed_out) == ("out", "err", True)
    assert captured == {"argv": ["pytest", "-q"], "timeout": 3}


def test_run_verification_run_maps_timeout_and_missing_binary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from scripts import orca_run_verification as verification
    from scripts.orca_process_tree import ProcessTreeResult

    monkeypatch.setattr(
        verification,
        "run_process_tree",
        lambda argv, cwd=None, timeout=None, env=None, grace_seconds=0.0: ProcessTreeResult(
            returncode=-9, stdout="partial", stderr="err", timed_out=True
        ),
    )
    assert verification._run(["pytest", "-q"], tmp_path, 7) == (
        124,
        "",
        "시간 초과(7초): pytest -q",
    )

    def missing(argv, cwd=None, timeout=None, env=None, grace_seconds=0.0):
        raise FileNotFoundError(argv[0])

    monkeypatch.setattr(verification, "run_process_tree", missing)
    assert verification._run(["nope"], tmp_path, 7) == (127, "", "실행 파일을 찾을 수 없음: nope")


def test_gate11_pytest_run_uses_shared_process_tree_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    if os.name == "nt":
        return
    from scripts import orca_level1_gate as gate
    from scripts.orca_process_tree import ProcessTreeResult

    repo = tmp_path / "repo"
    repo.mkdir()
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    git_bin = shutil.which("git") or "git"
    subprocess.run(  # noqa: S603 - 고정 git 인자 목록입니다
        [git_bin, "init", "-b", "main"], cwd=repo, env=env, check=True, capture_output=True
    )
    (repo / "tests").mkdir()
    (repo / "tests" / "test_dummy.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    subprocess.run(  # noqa: S603 - 고정 git 인자 목록입니다
        [git_bin, "add", "."], cwd=repo, env=env, check=True, capture_output=True
    )
    subprocess.run(  # noqa: S603 - 고정 git 인자 목록입니다
        [git_bin, "commit", "-m", "chore: 초기"],
        cwd=repo,
        env=env,
        check=True,
        capture_output=True,
    )

    called = {}

    def fake_run(argv, cwd=None, timeout=None, env=None, grace_seconds=0.0):
        called["argv"] = list(argv)
        return ProcessTreeResult(returncode=-9, stdout="", stderr="", timed_out=True)

    monkeypatch.setattr(gate, "run_process_tree", fake_run)
    destination = tmp_path / "tree"
    destination.mkdir()
    with pytest.raises(gate.GateToolError, match="타임아웃"):
        gate._gate11_run_tree(
            repo,
            "HEAD",
            "HEAD",
            destination,
            ["tests/test_dummy.py"],
            sys.executable,
            5,
        )
    assert called["argv"][0] == sys.executable


def test_windows_branch_uses_taskkill_tree(monkeypatch: pytest.MonkeyPatch):
    from scripts import orca_process_tree as process_tree

    calls: list[list[str]] = []

    class FakeProc:
        pid = 9876

        def kill(self) -> None:
            calls.append(["kill"])

        def wait(self, timeout=None) -> int:
            calls.append(["wait"])
            return 0

        def poll(self):
            return None

    def fake_subprocess_run(argv, **kwargs):
        calls.append([str(part) for part in argv])
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(process_tree.os, "name", "nt")
    monkeypatch.setattr(process_tree.subprocess, "run", fake_subprocess_run)
    process_tree._terminate_process_tree(FakeProc(), grace_seconds=0.1)
    assert calls[0] == ["taskkill", "/T", "/F", "/PID", "9876"]
    assert ["kill"] in calls
    assert ["wait"] in calls


def _write_sleep_child(tmp_path: Path) -> tuple[Path, Path]:
    pid_file = tmp_path / "sleep_child.pid"
    child = tmp_path / "sleep_child.py"
    child.write_text(
        f"import os, time\nopen({str(pid_file)!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)\n",
        encoding="utf-8",
    )
    return child, pid_file


def _write_interrupt_helper(tmp_path: Path, repo_root: Path, child_script: Path) -> Path:
    helper = tmp_path / "interrupt_helper.py"
    helper.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(repo_root)!r})\n"
        "from scripts.orca_process_tree import run_process_tree\n"
        "try:\n"
        f"    run_process_tree([sys.executable, {str(child_script)!r}], timeout=60, grace_seconds=0.2)\n"
        "except KeyboardInterrupt:\n"
        "    print('interrupted', flush=True)\n"
        "    sys.exit(130)\n",
        encoding="utf-8",
    )
    return helper


def _assert_pid_dead(pid: int) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and _pid_alive(pid):
        time.sleep(0.05)
    assert _pid_alive(pid) is False


def test_verify_verification_truth_timeout_kills_grandchild(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from scripts import orca_contract

    parent_script, pid_file = _write_grandchild_script(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(
        orca_contract,
        "classify_verification_command",
        lambda command: ("pytest", [sys.executable, str(parent_script)]),
    )
    ok, violations, details = orca_contract.verify_verification_truth(
        repo,
        [{"command": "uv run pytest tests/test_x.py -q", "result": "1 passed in 0.01s"}],
        timeout=1,
        no_reuse=True,
    )
    assert ok is False
    assert details[0]["timed_out"] is True
    assert details[0]["actual_exit_code"] == -1
    assert any("재실행 타임아웃" in message for message in violations)
    _assert_pid_dead(_wait_for_pid_file(pid_file))


def test_run_process_tree_sigint_kills_child(tmp_path: Path):
    if os.name == "nt":
        return
    child_script, pid_file = _write_sleep_child(tmp_path)
    repo_root = Path(__file__).resolve().parent.parent
    helper = _write_interrupt_helper(tmp_path, repo_root, child_script)
    proc = subprocess.Popen(  # noqa: S603 - 고정 시험 스크립트 실행입니다
        [sys.executable, str(helper)],
        cwd=str(repo_root),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        child_pid = _wait_for_pid_file(pid_file)
        proc.send_signal(signal.SIGINT)
        stdout, stderr = proc.communicate(timeout=15)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert proc.returncode == 130, (stdout, stderr)
    assert "interrupted" in stdout
    _assert_pid_dead(child_pid)


def test_run_process_tree_sigterm_kills_child_and_exits(tmp_path: Path):
    if os.name == "nt":
        return
    child_script, pid_file = _write_sleep_child(tmp_path)
    repo_root = Path(__file__).resolve().parent.parent
    helper = _write_interrupt_helper(tmp_path, repo_root, child_script)
    proc = subprocess.Popen(  # noqa: S603 - 고정 시험 스크립트 실행입니다
        [sys.executable, str(helper)],
        cwd=str(repo_root),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        child_pid = _wait_for_pid_file(pid_file)
        proc.send_signal(signal.SIGTERM)
        proc.communicate(timeout=15)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert proc.returncode != 0
    _assert_pid_dead(child_pid)
