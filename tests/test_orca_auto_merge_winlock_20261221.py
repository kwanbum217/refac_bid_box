"""자동 병합 잠금의 Windows(msvcrt) 경로 회귀 시험.

msvcrt.locking 은 현재 파일 위치의 바이트를 잠그므로 잠금과 해제 위치가 같아야 하고,
잠긴 바이트에는 같은 프로세스도 쓸 수 없습니다(2026-12-21 Windows CI PermissionError).
"""

from __future__ import annotations

import os
import sys
import types


def _fake_msvcrt(events: list[tuple[str, int]], locked: dict[int, int]) -> types.ModuleType:
    mod = types.ModuleType("msvcrt")
    mod.LK_NBLCK = 2  # type: ignore[attr-defined]
    mod.LK_UNLCK = 0  # type: ignore[attr-defined]

    def locking(fd: int, mode: int, nbytes: int) -> None:
        pos = os.lseek(fd, 0, os.SEEK_CUR)
        if mode == mod.LK_UNLCK:
            events.append(("unlock", pos))
            if locked.get(fd) != pos:
                raise PermissionError(13, "Permission denied")
            locked.pop(fd)
            return
        events.append(("lock", pos))
        if pos in locked.values():
            raise OSError(36, "Resource deadlock avoided")
        locked[fd] = pos

    mod.locking = locking  # type: ignore[attr-defined]
    return mod


def test_windows_lock_and_unlock_use_same_offset_across_runs(tmp_path, monkeypatch):
    from scripts import orca_auto_merge as am

    events: list[tuple[str, int]] = []
    locked: dict[int, int] = {}
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "msvcrt", _fake_msvcrt(events, locked))

    for _ in range(3):
        handle = am.acquire_lock(tmp_path)
        assert handle is not None
        am.release_lock(handle)

    assert events == [("lock", 0), ("unlock", 0)] * 3
    assert locked == {}


def test_windows_second_acquire_is_rejected_while_held(tmp_path, monkeypatch):
    from scripts import orca_auto_merge as am

    events: list[tuple[str, int]] = []
    locked: dict[int, int] = {}
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "msvcrt", _fake_msvcrt(events, locked))

    held = am.acquire_lock(tmp_path)
    assert held is not None
    try:
        assert am.acquire_lock(tmp_path) is None
    finally:
        am.release_lock(held)
    again = am.acquire_lock(tmp_path)
    assert again is not None
    am.release_lock(again)


def test_lock_metadata_is_written_outside_locked_file(tmp_path):
    from scripts import orca_auto_merge as am

    handle = am.acquire_lock(tmp_path)
    assert handle is not None
    lock_file = tmp_path / am.LOCK_PATH
    info_file = lock_file.with_name(lock_file.name + ".info")
    try:
        assert info_file.read_text(encoding="utf-8").startswith(f"pid={os.getpid()} ")
    finally:
        am.release_lock(handle)
    # Windows 는 잠긴 바이트를 같은 프로세스도 읽지 못하므로 해제 뒤에 확인합니다.
    assert lock_file.read_text(encoding="utf-8") == ""
