"""서빙 슬롯의 포인터(LIVE.local·LIVE)와 세대 폴더를 해석합니다."""

from __future__ import annotations

import logging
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


def serving_pointer_signature(model_root: Path, model_ids: list[str]) -> tuple[Any, ...]:
    """포인터 파일 stat 만으로 서빙 시그니처를 만들어 매 요청 디스크 읽기를 줄입니다."""
    entries: list[tuple[str, tuple[Any, ...]]] = []
    for model_id in model_ids:
        slot = model_root / model_id
        states: list[tuple[str, tuple[int, int, int] | None]] = []
        for name in (LOCAL_LIVE_FILENAME, LIVE_FILENAME):
            try:
                stat = (slot / name).stat()
            except OSError:
                states.append((name, None))
            else:
                states.append((name, (stat.st_ino, stat.st_mtime_ns, stat.st_size)))
        entries.append((model_id, tuple(states)))
    return tuple(entries)
