"""호스트의 대용량 실험 산출물이 이미지 빌드 문맥에 들어가지 않는지 확인합니다."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("entry", [".cache/", "data/", "chroma_db/", ".orca/", ".env"])
def test_heavy_or_secret_host_paths_are_excluded(entry: str) -> None:
    lines = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    active = [line.strip() for line in lines if line.strip() and not line.startswith("#")]

    assert entry in active
    assert f"!{entry}" not in active
