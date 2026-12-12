"""기준 판정도 빈 텍스트로 미정이었던 공고는 재수집 실패 때 같은 미정 행으로 적재한다.

2026-12-13 r16 섀도가 22,391건을 적재하고 18건(스캔·암호 PDF)을 refetch_failed 로
남겨 커버리지 100% 를 못 채웠다. 18건의 r15 행은 모두 undetermined(no_text) 였다.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from tests.test_judge_shadow_load_20261205 import _factory, _method_row_count


def _seed_undetermined(session, notice_no: str) -> None:
    from src.app.models.bids import BidAnnouncement
    from src.app.models.method_reclass import NoticeMethodReclassification

    session.add(
        BidAnnouncement(
            bid_ntce_no=notice_no,
            bid_ntce_ord="000",
            bid_ntce_nm="스캔본 공고",
            dminstt_nm="서울특별시",
            category="Servc",
            raw_data={
                "sucsfbidMthdCd": "낙030022",
                "ntceSpecDocUrl1": f"https://example.com/{notice_no}.pdf",
                "ntceSpecFileNm1": "공고문.pdf",
            },
        )
    )
    session.add(
        NoticeMethodReclassification(
            bid_ntce_no=notice_no,
            bid_ntce_ord="000",
            category="Servc",
            source_method_code="낙030022",
            verdict="undetermined",
            rule_version="method-old",
            judged_at=datetime(2026, 12, 5),
        )
    )
    session.commit()


def test_no_text_refetch_of_undetermined_base_is_loaded(isolated_db, tmp_path: Path) -> None:
    shadow = pytest.importorskip("scripts.judge_shadow_load")
    from src.app.services.method_reclass_rules import RULE_VERSION

    _seed_undetermined(isolated_db, "NOTICE-NT1")

    summary, exit_code = shadow.run_shadow_load(
        domain="method_reclass",
        base_version="method-old",
        execute=True,
        allow_refetch=True,
        work_dir=tmp_path / "work",
        text_cache_root=tmp_path / "texts",
        session_factory=_factory(isolated_db),
        download=lambda url: None,
    )

    assert exit_code == 0
    assert summary["unresolved_count"] == 0
    assert summary["coverage"] == 1.0
    assert _method_row_count(isolated_db, RULE_VERSION) == 1
