"""
tests/test_chroma_isolation_20261221.py

전량 시험이 저장소 루트의 chroma_db 를 열거나 만들지 않아야 합니다.

2026-12-21 04:12 빌더 워크트리 전량 시험 뒤 워크트리 루트에
chroma_db/chroma.sqlite3(164KB) 가 새로 생겨 병합 체인 정리가 멈췄습니다.
주 저장소에서 같은 시험이 돌면 운영 벡터DB(bidding_kb, chroma_db/chroma.sqlite3 1.5GB)
를 열어 쓸 수 있어 G1 데이터 무손실 위험입니다.
"""

from __future__ import annotations

import os
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_REPO_CHROMA_DB = _REPO_ROOT / "chroma_db"


def _directory_state(path: Path) -> list[tuple[str, int, int]] | None:
    if not path.exists():
        return None
    return sorted(
        (
            str(entry.relative_to(path)),
            entry.stat().st_size,
            entry.stat().st_mtime_ns,
        )
        for entry in path.rglob("*")
        if entry.is_file()
    )


# 수집 시점은 어떤 시험도 실행되기 전입니다. 시험 실행 뒤 상태를 여기에 대조합니다.
_SESSION_START_REPO_CHROMA_STATE = _directory_state(_REPO_CHROMA_DB)


def test_settings_and_env_chroma_path_are_isolated_from_repo_root():
    """시험 중 settings·환경변수 CHROMA_DB_PATH 는 저장소 루트 chroma_db 가 아닙니다."""
    from src.app.core.config import PROJECT_ROOT, settings

    repo_chroma = (PROJECT_ROOT / "chroma_db").resolve()
    configured = Path(settings.CHROMA_DB_PATH).resolve()
    env_value = os.environ.get("CHROMA_DB_PATH")

    assert configured != repo_chroma, (
        "시험이 저장소 루트 chroma_db 를 설정 경로로 쓰고 있습니다. "
        "conftest 의 CHROMA_DB_PATH 격리가 빠졌습니다."
    )
    assert not configured.is_relative_to(repo_chroma)
    assert env_value, "자식 프로세스에 전달할 CHROMA_DB_PATH 환경변수가 격리되지 않았습니다."
    assert Path(env_value).resolve() == configured


def test_opening_chroma_client_does_not_touch_repo_root_chroma_db():
    """클라이언트를 실제로 열어도 저장소 루트 chroma_db 는 변하지 않습니다."""
    from src.app.core.config import PROJECT_ROOT, settings
    from src.rag import chroma_client

    repo_chroma = PROJECT_ROOT / "chroma_db"
    before = _directory_state(repo_chroma)

    assert Path(settings.CHROMA_DB_PATH).resolve() != repo_chroma.resolve()

    chroma_client.reset_chroma_client()
    try:
        assert chroma_client.get_chroma_client() is not None
    finally:
        chroma_client.reset_chroma_client()

    assert _directory_state(repo_chroma) == before


def test_repo_root_chroma_db_state_unchanged_by_test_suite():
    """전량 시험은 저장소 루트 chroma_db 를 새로 만들거나 변경하지 않습니다."""
    from src.app.core.config import PROJECT_ROOT, settings

    repo_chroma = PROJECT_ROOT / "chroma_db"

    assert Path(settings.CHROMA_DB_PATH).resolve() != repo_chroma.resolve()
    assert _directory_state(repo_chroma) == _SESSION_START_REPO_CHROMA_STATE
