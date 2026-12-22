"""전량 시험 슬롯 잠금.

같은 git 공통 디렉터리를 쓰는 모든 워크트리에서 전량 pytest 는 한 번에 하나만 실행합니다.
잠금은 운영체제 파일 잠금(POSIX flock, Windows msvcrt)이라 프로세스가 강제 종료돼도
자동으로 풀립니다. 잠금 파일은 git rev-parse --git-common-dir 아래에 둡니다.
"""

from __future__ import annotations

import contextlib
import datetime
import os
import subprocess  # nosec B404 - 고정 인자 목록으로 git 을 실행합니다
import sys
import time
from pathlib import Path
from typing import Any, TextIO

LOCK_FILENAME = "full_suite_slot.lock"
INFO_FILENAME = "full_suite_slot.info"
ENV_HELD = "FULL_SUITE_SLOT_HELD"
ENV_TIMEOUT = "FULL_SUITE_SLOT_TIMEOUT_SECONDS"
ENV_MIN_AVAILABLE_MEMORY = "FULL_SUITE_SLOT_MIN_AVAILABLE_MEMORY_BYTES"
DEFAULT_WAIT_TIMEOUT_SECONDS = 1500.0
DEFAULT_MIN_AVAILABLE_MEMORY_BYTES = 512 * 1024 * 1024
MIN_FULL_SUITE_TEST_FILES = 100
POLL_INTERVAL_SECONDS = 0.25
REPORT_INTERVAL_SECONDS = 60.0
MEMORY_POLL_INTERVAL_SECONDS = 1.0
NICE_INCREMENT = 10


class FullSuiteSlotTimeout(RuntimeError):
    """대기 상한 안에 잠금을 얻지 못했을 때 발생합니다."""


def _now_iso() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")


def _lock_nonblocking(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise BlockingIOError(str(exc)) from exc
        return
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_UN)


class SlotLock:
    """잡은 슬롯 잠금 핸들. release 는 한 번만 동작합니다."""

    def __init__(
        self,
        handle: Any,
        lock_path: Path,
        info_path: Path,
        inherited_before: str | None,
    ) -> None:
        self._handle = handle
        self.lock_path = lock_path
        self.info_path = info_path
        self._inherited_before = inherited_before
        self._released = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        try:
            _unlock(self._handle.fileno())
        finally:
            self._handle.close()
            if self._inherited_before is None:
                os.environ.pop(ENV_HELD, None)
            else:
                os.environ[ENV_HELD] = self._inherited_before


def read_holder_info(info_path: Path) -> str:
    """잠금 점유 정보를 읽습니다. 파일이 없거나 읽을 수 없으면 안내 문구만 돌려줍니다."""
    try:
        text = info_path.read_text(encoding="utf-8").strip()
    except OSError:
        return "정보 없음"
    if not text:
        return "정보 없음"
    return text.replace("\n", " ")


def configured_timeout_seconds() -> float:
    """대기 상한(초). 기본 1500초이며 환경변수로 조정합니다."""
    raw = os.environ.get(ENV_TIMEOUT, "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            return DEFAULT_WAIT_TIMEOUT_SECONDS
        if value > 0:
            return value
    return DEFAULT_WAIT_TIMEOUT_SECONDS


def _is_ci_environment() -> bool:
    for name in ("CI", "GITHUB_ACTIONS", "GITLAB_CI", "BUILDKITE"):
        raw = os.environ.get(name, "").strip().lower()
        if raw in {"1", "true", "yes", "on"}:
            return True
    return False


def configured_min_available_memory_bytes() -> int:
    """전량 시험 시작 전에 요구하는 가용 메모리 바이트. 0 이면 검사를 끕니다."""
    raw = os.environ.get(ENV_MIN_AVAILABLE_MEMORY, "").strip()
    if raw:
        try:
            value = int(raw)
        except ValueError:
            return DEFAULT_MIN_AVAILABLE_MEMORY_BYTES
        if value >= 0:
            return value
    return DEFAULT_MIN_AVAILABLE_MEMORY_BYTES


def available_memory_bytes() -> int | None:
    """운영체제가 보고하는 가용 메모리 바이트. 측정할 수 없으면 None 입니다."""
    try:
        import psutil  # type: ignore[import-not-found]
    except Exception:
        psutil = None
    if psutil is not None:
        try:
            available = int(psutil.virtual_memory().available)
        except Exception:
            available = None
        if available is not None:
            return available
    try:
        meminfo = Path("/proc/meminfo")
        if meminfo.is_file():
            for line in meminfo.read_text(encoding="utf-8").splitlines():
                if line.startswith("MemAvailable:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        return int(parts[1]) * 1024
    except (OSError, ValueError):
        pass
    if sys.platform == "darwin":
        try:
            proc = subprocess.run(  # nosec B603 B607 - 고정 인자로 vm_stat 을 실행합니다
                ["vm_stat"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0:
                pages = 0
                for line in proc.stdout.splitlines():
                    if line.startswith(("Pages free:", "Pages inactive:", "Pages speculative:")):
                        digits = "".join(ch for ch in line.split(":", 1)[-1] if ch.isdigit())
                        if digits:
                            pages += int(digits)
                page_size = int(os.sysconf("SC_PAGE_SIZE"))
                if pages > 0 and page_size > 0:
                    return pages * page_size
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    try:
        pages = int(os.sysconf("SC_AVPHYS_PAGES"))
        page_size = int(os.sysconf("SC_PAGE_SIZE"))
        if pages > 0 and page_size > 0:
            return pages * page_size
    except (AttributeError, OSError, ValueError):
        pass
    return None


def lower_priority(*, increment: int = NICE_INCREMENT) -> int | None:
    """전량 시험 프로세스 우선순위를 낮춥니다. Windows 와 CI 에서는 바꾸지 않습니다."""
    if sys.platform == "win32" or _is_ci_environment():
        return None
    nice_fn = getattr(os, "nice", None)
    if nice_fn is None:
        return None
    try:
        return int(nice_fn(increment))
    except OSError:
        return None


def wait_for_memory_headroom(
    *,
    timeout: float,
    stream: TextIO | None = None,
    poll_interval: float = MEMORY_POLL_INTERVAL_SECONDS,
) -> None:
    """메모리 여유가 부족하면 사유를 남기고 기다리며, 상한을 넘기면 실패합니다."""
    if sys.platform == "win32" or _is_ci_environment():
        return
    required = configured_min_available_memory_bytes()
    if required <= 0:
        return
    out = stream if stream is not None else sys.stderr
    deadline = time.monotonic() + max(0.0, timeout)
    last_report = 0.0
    while True:
        available = available_memory_bytes()
        if available is None or available >= required:
            return
        now_mono = time.monotonic()
        if last_report == 0.0 or now_mono - last_report >= REPORT_INTERVAL_SECONDS:
            print(
                "[full_suite_slot] 메모리 여유가 부족해 전량 시험 시작을 미룹니다. "
                f"가용 {available} 바이트 < 필요 {required} 바이트 (대기 상한 {timeout:g}초)",
                file=out,
                flush=True,
            )
            last_report = now_mono
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise FullSuiteSlotTimeout(
                f"메모리 여유가 부족해 전량 시험을 {timeout:g}초 안에 시작하지 못했습니다. "
                f"가용 {available} 바이트 < 필요 {required} 바이트"
            )
        time.sleep(min(poll_interval, remaining))


def git_common_dir(cwd: Path | None = None) -> Path | None:
    """git 공통 디렉터리를 절대 경로로 돌려줍니다. git 밖이면 None."""
    base = Path.cwd() if cwd is None else Path(cwd)
    try:
        proc = subprocess.run(  # nosec B603 B607 - 고정 인자 목록으로 git 을 실행합니다
            ["git", "rev-parse", "--git-common-dir"],
            cwd=str(base),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    raw = proc.stdout.strip()
    if not raw:
        return None
    common = Path(raw)
    if not common.is_absolute():
        try:
            common = (base / common).resolve()
        except OSError:
            return None
    return common


def count_target_test_files(
    args: list[str],
    *,
    limit: int = MIN_FULL_SUITE_TEST_FILES,
    cwd: Path | None = None,
) -> int:
    """pytest 대상 인자에서 시험 파일 수를 셉니다. limit 에 닿으면 즉시 멈춥니다."""
    base = Path.cwd() if cwd is None else Path(cwd)
    targets = [arg for arg in args if arg and not arg.startswith("-")]
    if not targets:
        targets = ["."]
    count = 0
    seen: set[Path] = set()
    for raw in targets:
        path_part = raw.split("::", 1)[0]
        if not path_part or any(ch in path_part for ch in "*?["):
            continue
        candidate = Path(path_part)
        if not candidate.is_absolute():
            candidate = base / candidate
        try:
            candidate = candidate.resolve()
        except OSError:
            continue
        if candidate in seen:
            continue
        seen.add(candidate)
        if candidate.is_dir():
            for _root, _dirs, files in os.walk(candidate):
                for name in files:
                    if name.startswith("test_") and name.endswith(".py"):
                        count += 1
                        if count >= limit:
                            return count
        elif candidate.is_file():
            count += 1
            if count >= limit:
                return count
    return count


def acquire_slot(
    runtime_dir: Path,
    *,
    timeout: float,
    holder_path: str | None = None,
    stream: TextIO | None = None,
    poll_interval: float = POLL_INTERVAL_SECONDS,
) -> SlotLock | None:
    """운영체제 파일 잠금으로 슬롯을 잡습니다.

    잠금 파일을 만들 수 없으면 경고만 내고 None 을 돌려줍니다(CI, git 없음).
    다른 실행이 쥐고 있으면 비는 대로 기다리고, 상한을 넘기면
    FullSuiteSlotTimeout 을 올립니다.
    """
    out = stream if stream is not None else sys.stderr
    lock_path = runtime_dir / LOCK_FILENAME
    info_path = runtime_dir / INFO_FILENAME
    try:
        runtime_dir.mkdir(parents=True, exist_ok=True)
        handle = lock_path.open("a+", encoding="utf-8")
    except OSError as exc:
        print(
            f"[full_suite_slot] 잠금 파일을 만들 수 없어 잠금 없이 실행합니다: {lock_path} ({exc})",
            file=out,
            flush=True,
        )
        return None

    deadline = time.monotonic() + max(0.0, timeout)
    last_info = ""
    last_report = 0.0
    while True:
        try:
            _lock_nonblocking(handle.fileno())
            break
        except OSError:
            pass
        info = read_holder_info(info_path)
        now_mono = time.monotonic()
        if info != last_info or now_mono - last_report >= REPORT_INTERVAL_SECONDS:
            print(
                "[full_suite_slot] 전량 시험 차례를 기다립니다. "
                f"현재 점유: {info} (대기 상한 {timeout:g}초)",
                file=out,
                flush=True,
            )
            last_info = info
            last_report = now_mono
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            handle.close()
            raise FullSuiteSlotTimeout(
                f"전량 시험 잠금을 {timeout:g}초 안에 얻지 못했습니다. "
                f"현재 점유: {read_holder_info(info_path)}"
            )
        time.sleep(min(poll_interval, remaining))

    inherited_before = os.environ.get(ENV_HELD)
    payload = f"pid={os.getpid()} path={holder_path or os.getcwd()} started={_now_iso()}"
    with contextlib.suppress(OSError):
        info_path.write_text(payload + "\n", encoding="utf-8")
    os.environ[ENV_HELD] = "1"
    return SlotLock(handle, lock_path, info_path, inherited_before)


def acquire_for_pytest(
    config: Any,
    *,
    cwd: Path | None = None,
    stream: TextIO | None = None,
) -> SlotLock | None:
    """pytest 설정을 보고 전량 시험이면 슬롯을 잡습니다.

    xdist worker, --collect-only, 소수 파일 실행, 잠금을 쥔 실행의 자식은 기다리지 않습니다.
    """
    if os.environ.get(ENV_HELD) == "1":
        return None
    if hasattr(config, "workerinput") or os.environ.get("PYTEST_XDIST_WORKER"):
        return None
    option = getattr(config, "option", None)
    if bool(getattr(option, "collectonly", False)):
        return None
    args = [str(arg) for arg in (getattr(config, "args", None) or [])]
    if (
        count_target_test_files(args, limit=MIN_FULL_SUITE_TEST_FILES, cwd=cwd)
        < MIN_FULL_SUITE_TEST_FILES
    ):
        return None
    common_dir = git_common_dir(cwd)
    out = stream if stream is not None else sys.stderr
    if common_dir is None:
        print(
            "[full_suite_slot] git 공통 디렉터리를 찾을 수 없어 전량 시험 잠금 없이 실행합니다.",
            file=out,
            flush=True,
        )
        return None
    holder_path = Path.cwd() if cwd is None else Path(cwd)
    timeout = configured_timeout_seconds()
    lower_priority()
    wait_for_memory_headroom(timeout=timeout, stream=out)
    return acquire_slot(
        common_dir,
        timeout=timeout,
        holder_path=str(holder_path),
        stream=out,
    )
