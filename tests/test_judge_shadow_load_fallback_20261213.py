"""섀도 적재가 주 캐시에 없는 공고를 보조 캐시(k2)에서 읽는지 확인한다.

2026-12-13 r16 섀도에서 reclass_batch 캐시에 없는 3,932건 중 3,914건이 k2 캐시에
있었는데 읽지 않아 매번 첨부를 다시 받았다.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_judge_shadow_load_20261205 import (
    _factory,
    _method_row_count,
    _seed_cache,
    _seed_notice,
)


def test_fallback_cache_hit_avoids_refetch(isolated_db, tmp_path: Path) -> None:
    shadow = pytest.importorskip("scripts.judge_shadow_load")
    from src.app.services.method_reclass_rules import RULE_VERSION

    notice_no = "NOTICE-FB1"
    _seed_notice(isolated_db, notice_no, version="method-old")
    _seed_cache(tmp_path / "k2", notice_no)
    downloads: list[str] = []

    def fake_download(url: str) -> bytes:
        downloads.append(url)
        return b""

    summary, exit_code = shadow.run_shadow_load(
        domain="method_reclass",
        base_version="method-old",
        execute=True,
        allow_refetch=True,
        work_dir=tmp_path / "work",
        text_cache_root=tmp_path / "primary",
        text_cache_fallbacks=[tmp_path / "k2"],
        session_factory=_factory(isolated_db),
        download=fake_download,
    )

    assert exit_code == 0
    assert downloads == []
    assert summary["refetched"] == 0
    assert _method_row_count(isolated_db, RULE_VERSION) == 1


def test_autopilot_config_has_no_separate_text_cache_fallback() -> None:
    """세 캐시를 공유 저장소 하나로 합쳤으므로 보조 캐시 경로를 두지 않는다."""
    config = json.loads(
        (Path(__file__).parents[1] / "config/judge_autopilot.json").read_text(encoding="utf-8")
    )
    from scripts.text_store import DEFAULT_TEXT_STORE

    assert config["shadow"]["text_cache_fallbacks"] == []
    assert DEFAULT_TEXT_STORE == "data/text_store"
