import sys
import types

import pytest


def _fake_msvcrt(calls: list, fail: bool) -> types.ModuleType:
    module = types.ModuleType("msvcrt")
    module.LK_NBLCK = 2  # type: ignore[attr-defined]
    module.LK_UNLCK = 0  # type: ignore[attr-defined]

    def locking(fd: int, mode: int, nbytes: int) -> None:
        calls.append((fd, mode, nbytes))
        if fail and mode == module.LK_NBLCK:  # type: ignore[attr-defined]
            raise OSError(36, "Resource deadlock avoided")

    module.locking = locking  # type: ignore[attr-defined]
    return module


def test_windows_lock_uses_msvcrt_and_releases(monkeypatch, tmp_path):
    from scripts.judge_autopilot import _lock_nonblocking, _unlock

    calls: list = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "msvcrt", _fake_msvcrt(calls, fail=False))
    with (tmp_path / "lock").open("a+", encoding="utf-8") as handle:
        _lock_nonblocking(handle.fileno())
        _unlock(handle.fileno())
    assert [mode for _, mode, _ in calls] == [2, 0]


def test_windows_lock_contention_raises_blocking_io_error(monkeypatch, tmp_path):
    from scripts.judge_autopilot import _lock_nonblocking

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "msvcrt", _fake_msvcrt([], fail=True))
    with (tmp_path / "lock").open("a+", encoding="utf-8") as handle, pytest.raises(BlockingIOError):
        _lock_nonblocking(handle.fileno())
