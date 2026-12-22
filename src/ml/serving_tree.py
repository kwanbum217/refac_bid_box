"""서빙 슬롯의 포인터(LIVE.local·LIVE)와 세대 폴더를 해석합니다."""

from __future__ import annotations

import logging
import stat as stat_module
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

LIVE_FILENAME = "LIVE"
LOCAL_LIVE_FILENAME = "LIVE.local"
GENERATIONS_DIRNAME = "generations"
AUTO_PROMOTED_MARKER = ".auto_promoted"


def _safe_generation_version(version: str) -> bool:
    value = Path(version)
    return (
        bool(version)
        and not value.is_absolute()
        and len(value.parts) == 1
        and version not in {".", ".."}
    )


def _valid_generation_tree(slot_path: Path, version: str) -> Path | None:
    if not _safe_generation_version(version):
        return None
    gen_dir = slot_path / GENERATIONS_DIRNAME / version
    if (gen_dir / "metadata.json").is_file():
        return gen_dir
    return None


def _pointer_version(pointer: Path) -> str:
    try:
        return pointer.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""


def resolve_serving_tree(slot: Path | str) -> Path:
    """서빙 슬롯 디렉터리에서 실제 서빙할 모델 트리의 경로를 반환합니다.

    1. Git 이 무시하는 slot / LIVE.local 이 유효한 세대를 가리키면 그 세대를 반환합니다.
    2. LIVE.local 이 없거나 깨졌으면 경고를 남기고 Git 이 추적하는 slot / LIVE 를 읽습니다.
    3. 둘 다 없거나 세대가 온전하지 않으면 레거시 슬롯 루트(slot)를 반환합니다.
    """
    slot_path = Path(slot)
    local_pointer = slot_path / LOCAL_LIVE_FILENAME
    if local_pointer.is_file():
        version = _pointer_version(local_pointer)
        gen_dir = _valid_generation_tree(slot_path, version)
        if gen_dir is not None:
            return gen_dir
        logger.warning(
            "로컬 LIVE 포인터가 온전한 세대를 가리키지 않아 %s 로 폴백합니다 (slot=%s, version=%r)",
            LIVE_FILENAME,
            slot_path,
            version,
        )
    live_file = slot_path / LIVE_FILENAME
    if live_file.is_file():
        gen_dir = _valid_generation_tree(slot_path, _pointer_version(live_file))
        if gen_dir is not None:
            return gen_dir
    return slot_path


def _file_stat(path: Path) -> tuple[int, int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_ino, stat.st_mtime_ns, stat.st_size)


def serving_pointer_signature(model_root: Path, model_ids: list[str]) -> tuple[Any, ...]:
    """포인터 파일 stat 만으로 서빙 시그니처를 만들어 매 요청 디스크 읽기를 줄입니다."""
    entries: list[tuple[str, tuple[Any, ...]]] = []
    for model_id in model_ids:
        slot = model_root / model_id
        states: list[tuple[str, tuple[int, int, int] | None]] = []
        for name in (LOCAL_LIVE_FILENAME, LIVE_FILENAME):
            states.append((name, _file_stat(slot / name)))
        entries.append((model_id, tuple(states)))
    return tuple(entries)


_RESOLUTION_CACHE: dict[str, tuple[tuple[Any, ...], str, tuple[Any, ...]]] = {}
_RESOLUTION_CACHE_LIMIT = 256
_RESOLUTION_LOCK = threading.Lock()


def _pointer_stat_state(slot_path: Path) -> tuple[Any, ...]:
    return tuple(
        (name, _file_stat(slot_path / name)) for name in (LOCAL_LIVE_FILENAME, LIVE_FILENAME)
    )


def _resolution_watch(slot_path: Path) -> tuple[Any, ...]:
    watched: list[tuple[str, tuple[int, int, int] | None]] = []
    for name in (LOCAL_LIVE_FILENAME, LIVE_FILENAME):
        pointer = slot_path / name
        version = _pointer_version(pointer) if pointer.is_file() else ""
        if _safe_generation_version(version):
            metadata = slot_path / GENERATIONS_DIRNAME / version / "metadata.json"
            watched.append((str(metadata), _file_stat(metadata)))
    return tuple(watched)


def _resolved_tree_with_stat_only(slot_path: Path, pointer_state: tuple[Any, ...]) -> str:
    key = str(slot_path)
    with _RESOLUTION_LOCK:
        cached = _RESOLUTION_CACHE.get(key)
    if cached is not None:
        cached_pointer, tree, watched = cached
        if cached_pointer == pointer_state and all(
            _file_stat(Path(path)) == signature for path, signature in watched
        ):
            return tree
    tree = str(resolve_serving_tree(slot_path))
    watched = _resolution_watch(slot_path)
    with _RESOLUTION_LOCK:
        if len(_RESOLUTION_CACHE) >= _RESOLUTION_CACHE_LIMIT:
            _RESOLUTION_CACHE.clear()
        _RESOLUTION_CACHE[key] = (pointer_state, tree, watched)
    return tree


def _tree_artifact_signature(tree_path: Path) -> tuple[Any, ...]:
    entries: list[tuple[Any, ...]] = []
    try:
        children = sorted(tree_path.iterdir(), key=lambda child: child.name)
    except OSError:
        return ()
    for child in children:
        if child.name in (LIVE_FILENAME, LOCAL_LIVE_FILENAME):
            continue
        try:
            stat = child.stat()
        except OSError:
            entries.append((child.name, None))
        else:
            entries.append(
                (
                    child.name,
                    stat_module.S_ISDIR(stat.st_mode),
                    stat.st_ino,
                    stat.st_mtime_ns,
                    stat.st_size,
                )
            )
    return tuple(entries)


def serving_disk_state(model_root: Path, model_ids: list[str]) -> tuple[Any, ...]:
    """마지막으로 시도한 디스크 상태를 stat 만으로 계산합니다.

    모델 id 목록, 포인터 파일 stat, 해석된 서빙 트리와 그 안 파일들의 inode·mtime·
    크기를 담습니다. 포인터 내용은 stat 이 바뀌었거나 대상 metadata 가 바뀐
    경우에만 다시 읽습니다.
    """
    entries: list[tuple[Any, ...]] = []
    for model_id in model_ids:
        slot_path = model_root / model_id
        pointer_state = _pointer_stat_state(slot_path)
        tree = _resolved_tree_with_stat_only(slot_path, pointer_state)
        entries.append((model_id, pointer_state, tree, _tree_artifact_signature(Path(tree))))
    return tuple(entries)
