"""자식 프로세스 묶음 전체를 시간 초과 시 종료·회수하는 공용 실행 함수.

POSIX 에서는 자식을 새 세션으로 띄워 그 프로세스 그룹에만 SIGTERM 뒤 짧은 유예 후
SIGKILL 을 보냅니다. Windows 에서는 taskkill /T /F /PID 로 프로세스 트리를
종료합니다. 이름으로 프로세스를 찾아 죽이지 않습니다.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess  # nosec B404 - 프로세스 묶음 실행에 필요합니다
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_GRACE_SECONDS = 2.0
KILL_WAIT_SECONDS = 5.0
POLL_INTERVAL_SECONDS = 0.05


@dataclass(frozen=True)
class ProcessTreeResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _terminate_process_tree(proc: subprocess.Popen[str], grace_seconds: float) -> None:
    if os.name == "nt":
        pid = str(proc.pid)
        with contextlib.suppress(OSError):
            subprocess.run(  # nosec B603 B607 - 고정 인자 목록으로 프로세스 트리만 종료합니다
                ["taskkill", "/T", "/F", "/PID", pid],
                capture_output=True,
                check=False,
            )
        with contextlib.suppress(OSError):
            proc.kill()
        proc.wait()
        return

    pgid = proc.pid
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, signal.SIGTERM)

    deadline = time.monotonic() + max(grace_seconds, 0.0)
    while time.monotonic() < deadline:
        proc.poll()
        if not _group_alive(pgid):
            break
        time.sleep(POLL_INTERVAL_SECONDS)

    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, signal.SIGKILL)

    kill_deadline = time.monotonic() + KILL_WAIT_SECONDS
    while time.monotonic() < kill_deadline:
        proc.poll()
        if not _group_alive(pgid):
            break
        time.sleep(POLL_INTERVAL_SECONDS)


def _communicate_after_termination(proc: subprocess.Popen[str]) -> tuple[str, str]:
    try:
        stdout, stderr = proc.communicate(timeout=KILL_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            proc.kill()
        stdout, stderr = proc.communicate()
    return stdout or "", stderr or ""


def run_process_tree(
    argv: Sequence[str],
    cwd: str | Path | None = None,
    timeout: float | None = None,
    env: Mapping[str, str] | None = None,
    grace_seconds: float = DEFAULT_GRACE_SECONDS,
) -> ProcessTreeResult:
    """argv 를 새 프로세스 묶음으로 실행하고 시간 초과 시 묶음 전체를 회수합니다."""
    creationflags = 0
    start_new_session = False
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        start_new_session = True

    proc = subprocess.Popen(  # nosec B603 - shell 없이 고정 인자 목록으로 실행합니다
        list(argv),
        cwd=str(cwd) if cwd is not None else None,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=dict(env) if env is not None else None,
        start_new_session=start_new_session,
        creationflags=creationflags,
    )

    previous_sigterm: Any = None
    sigterm_installed = False
    if (
        os.name != "nt"
        and hasattr(signal, "SIGTERM")
        and threading.current_thread() is threading.main_thread()
    ):
        previous_sigterm = signal.getsignal(signal.SIGTERM)

        def handle_sigterm(signum: int, frame: Any) -> None:
            _terminate_process_tree(proc, grace_seconds)
            signal.signal(signal.SIGTERM, previous_sigterm)
            os.kill(os.getpid(), signal.SIGTERM)

        signal.signal(signal.SIGTERM, handle_sigterm)
        sigterm_installed = True

    try:
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
            return ProcessTreeResult(
                returncode=proc.returncode if proc.returncode is not None else -1,
                stdout=stdout or "",
                stderr=stderr or "",
                timed_out=False,
            )
        except subprocess.TimeoutExpired:
            _terminate_process_tree(proc, grace_seconds)
            stdout, stderr = _communicate_after_termination(proc)
            return ProcessTreeResult(
                returncode=proc.returncode if proc.returncode is not None else -1,
                stdout=stdout or "",
                stderr=stderr or "",
                timed_out=True,
            )
    except BaseException:
        _terminate_process_tree(proc, grace_seconds)
        with contextlib.suppress(Exception):
            proc.communicate(timeout=KILL_WAIT_SECONDS)
        raise
    finally:
        if sigterm_installed:
            signal.signal(signal.SIGTERM, previous_sigterm)
