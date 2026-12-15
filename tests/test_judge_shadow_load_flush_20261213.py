"""섀도 적재가 판정 도중 중단돼도 그때까지의 결과를 남기는지 확인한다.

2026-12-13 r16 섀도 적재가 3시간 제한에 두 번 걸렸다. 결과를 끝에 한 번만 적재해
중단마다 재판정 22,409건이 모두 사라지고 다음 실행이 처음부터 다시 했다.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_judge_shadow_load_20261205 import (
    _factory,
    _method_row_count,
    _seed_cache,
    _seed_notice,
)


def test_interrupted_shadow_load_keeps_flushed_rows_and_resumes(
    isolated_db, tmp_path: Path, monkeypatch
) -> None:
    shadow = pytest.importorskip("scripts.judge_shadow_load")
    from src.app.services.method_reclass_rules import RULE_VERSION, judge_notice_texts

    monkeypatch.setattr(shadow, "METHOD_FLUSH_EVERY", 2, raising=False)
    notices = [f"NOTICE-F{i}" for i in range(5)]
    for notice_no in notices:
        _seed_notice(isolated_db, notice_no, version="method-old")
        _seed_cache(tmp_path / "texts", notice_no)
    factory = _factory(isolated_db)
    calls = {"n": 0}

    def failing_judge(segments, *, notice_date=None, estimated_price=None, **registration):
        calls["n"] += 1
        if calls["n"] == 4:
            raise TimeoutError("중단 모의")
        return judge_notice_texts(segments, notice_date=notice_date)

    kwargs = {
        "domain": "method_reclass",
        "base_version": "method-old",
        "execute": True,
        "allow_refetch": False,
        "work_dir": tmp_path / "work",
        "text_cache_root": tmp_path / "texts",
        "session_factory": factory,
        "download": None,
    }
    with pytest.raises(TimeoutError):
        shadow.run_shadow_load(**kwargs, judge=failing_judge)

    assert _method_row_count(isolated_db, RULE_VERSION) == 2

    seen: list[int] = []

    def counting_judge(segments, *, notice_date=None, estimated_price=None, **registration):
        seen.append(1)
        return judge_notice_texts(segments, notice_date=notice_date)

    summary, exit_code = shadow.run_shadow_load(**kwargs, judge=counting_judge)

    assert exit_code == 0
    assert summary["skipped_existing"] == 2
    assert len(seen) == 3
    assert _method_row_count(isolated_db, RULE_VERSION) == 5
