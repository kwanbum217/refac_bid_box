"""제한 시간에 걸린 하위 명령이 손자 프로세스까지 끝나는지 확인합니다."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.name == "nt", reason="프로세스 그룹은 POSIX 전용입니다")

WAIT_SECONDS = 30

CHILD = """
import pathlib, signal, sys, time
base = pathlib.Path(sys.argv[1])
if sys.argv[2] == "stubborn":
    signal.signal(signal.SIGINT, signal.SIG_IGN)
(base / "pid").write_text(str(__import__("os").getpid()))
try:
    time.sleep(120)
finally:
    (base / "cleaned").write_text("yes")
"""

PARENT = """
import subprocess, sys
try:
    subprocess.run([sys.executable, *sys.argv[1:]])
except KeyboardInterrupt:
    sys.exit(130)
"""


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _run_until_timeout(tmp_path: Path, mode: str, grace: float) -> int:
    from scripts.judge_autopilot import run_with_tree_cleanup

    child = tmp_path / "child.py"
    child.write_text(CHILD, encoding="utf-8")
    parent = tmp_path / "parent.py"
    parent.write_text(PARENT, encoding="utf-8")
    with pytest.raises(subprocess.TimeoutExpired):
        run_with_tree_cleanup(
            [sys.executable, str(parent), str(child), str(tmp_path), mode],
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
            env=dict(os.environ),
            grace_seconds=grace,
        )
    pid = int((tmp_path / "pid").read_text())
    deadline = time.monotonic() + WAIT_SECONDS
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    return pid


def test_timeout_lets_grandchild_clean_up(tmp_path: Path) -> None:
    pid = _run_until_timeout(tmp_path, "polite", WAIT_SECONDS)

    assert not _alive(pid)
    assert (tmp_path / "cleaned").read_text() == "yes"


def test_timeout_kills_grandchild_that_ignores_interrupt(tmp_path: Path) -> None:
    pid = _run_until_timeout(tmp_path, "stubborn", 0.5)

    assert not _alive(pid)
    assert not (tmp_path / "cleaned").exists()


def test_normal_command_returns_output(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_with_tree_cleanup

    result = run_with_tree_cleanup(
        [sys.executable, "-c", "import sys; print('out'); sys.exit(4)"],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=WAIT_SECONDS,
        check=False,
        env=dict(os.environ),
    )

    assert result.returncode == 4
    assert result.stdout.strip() == "out"
