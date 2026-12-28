"""AI 입찰 코파일럿 설계서 완료 기준 보강 시험(2026-12-03).

설계 정본: docs/design/ai_bid_copilot_stages_design_20261130.md
  5.9 시험, 5.10 완료 기준, 6.5 완료 기준, 7.7 완료 기준, 8.7 완료 기준,
  9 횡단 관심사.

기존 tests/test_copilot_*.py 20개와 항목별로 대조한 감사표는
docs/analysis/copilot_test_audit_20261203.md 에 있다. 이 파일은 감사에서
'없음' 또는 '약함'으로 판정한 항목만 보강한다.

과거 감사에서 xfail 로 남겼던 결함 3건은 2026-12-03 에 운영 코드를 고쳐
정상 통과한다. 새 심볼은 시험 함수 안에서 import 해 기준 코드에서 수집 오류가
아닌 단언 실패가 되게 한다.
SQLite 인메모리 DB 만 쓰고 운영 DB·Redis·네트워크에 붙지 않는다.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from decimal import Decimal

from sqlalchemy import event, select

from src.app.core.config import settings
from src.app.core.timeutil import utcnow
from src.app.models.bids import BidAnnouncement, BidResult
from src.app.models.prearng_prices import BidPrearngPrice, WinIntervalStat
from tests.test_copilot_api_20261201 import (
    CATEGORY,
    NOTICE_NO,
    _seed_interval,
    _seed_notice,
    api_client,  # noqa: F401 - pytest fixture
)
from tests.test_copilot_ui_20261201 import (
    DISCLAIMER,
    _logged_in_client,
    _seed_bid,
)

# --------------------------------------------------------------------------- #
# 5.9 성향 카드: 표본 30건 미만이면 발주처 -> 시·도 -> 업종 순으로 넓힌다.
# --------------------------------------------------------------------------- #

SMALL_INSTITUTION = "서울특별시교육청"
LARGE_INSTITUTION = "서울특별시청"


def _add_win_case(session, *, institution: str, index: int) -> None:
    """win_interval_stats 재집계 입력 세트 한 건을 넣습니다."""
    notice_no = f"R26T2{index:08d}"
    opened_at = utcnow()
    session.add(
        BidAnnouncement(
            bid_ntce_no=notice_no,
            bid_ntce_ord="000",
            category=CATEGORY,
            dminstt_nm=institution,
            raw_data={"sucsfbidLwltRate": "88.000"},
        )
    )
    session.add(
        BidResult(
            bid_ntce_no=notice_no,
            bid_ntce_ord="000",
            category=CATEGORY,
            sucsf_bid_amt=900,
            sucsf_bid_rate=Decimal("90.0"),
            rl_openg_dt=opened_at,
        )
    )
    session.add(
        BidPrearngPrice(
            bid_ntce_no=notice_no,
            bid_ntce_ord="000",
            bid_clsfc_no="0",
            rbid_no="000",
            category=CATEGORY,
            dminstt_nm=institution,
            bssamt=1000,
            plnprc=1000,
            sajeong_rate=Decimal("100.0"),
            rl_openg_dt=opened_at,
        )
    )


def test_market_falls_back_to_region_below_thirty_institution_samples(isolated_db) -> None:
    """발주처 표본 29건은 버리고 같은 시·도 60건으로 넓히는지 확인합니다(5.3, 5.9)."""
    from src.app.services.copilot import market as market_module
    from src.app.services.win_interval_stats import rebuild_win_interval_stats

    for index in range(29):
        _add_win_case(isolated_db, institution=SMALL_INSTITUTION, index=index)
    for index in range(29, 60):
        _add_win_case(isolated_db, institution=LARGE_INSTITUTION, index=index)
    isolated_db.commit()

    outcome = rebuild_win_interval_stats(isolated_db)
    assert outcome["institution_rows"] >= 1
    assert outcome["region_rows"] >= 1

    small_rows = isolated_db.scalars(
        select(WinIntervalStat).where(
            WinIntervalStat.scope == "institution",
            WinIntervalStat.institution_name == SMALL_INSTITUTION,
        )
    ).all()
    assert small_rows == []

    facts = market_module.market_facts(
        isolated_db,
        institution_name=SMALL_INSTITUTION,
        category=CATEGORY,
        lwlt_rate=Decimal("88.000"),
        now=datetime.now().astimezone(),
    )

    assert facts.scope == "region"
    assert facts.scope_label == "시·도"
    assert facts.sample_count == 60


# --------------------------------------------------------------------------- #
# 5.9 칩: 목록 30건 일괄 질의는 3회 이하이어야 한다.
# --------------------------------------------------------------------------- #


def test_chips_bulk_thirty_notices_within_three_queries(
    api_client,  # noqa: F811 - pytest fixture
    isolated_db,
) -> None:
    for index in range(30):
        _seed_notice(isolated_db, no=f"R26T2{index:08d}")
    _seed_interval(isolated_db)

    statements: list[str] = []
    engine = isolated_db.get_bind()

    def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _before_cursor_execute)
    try:
        response = api_client.post(
            "/api/v1/copilot/chips",
            json={"notices": [{"no": f"R26T2{index:08d}"} for index in range(30)]},
        )
    finally:
        event.remove(engine, "before_cursor_execute", _before_cursor_execute)

    assert response.status_code == 200
    assert len(response.json()["notices"]) == 30
    generation_statements = [
        statement for statement in statements if "accounts_session_generation" in statement
    ]
    chip_statements = [
        statement
        for statement in statements
        if "accounts_customuser" not in statement and "accounts_session_generation" not in statement
    ]
    assert len(generation_statements) == 1, generation_statements
    assert len(chip_statements) <= 3, (
        f"설계 5.5 는 3회 이하인데 {len(chip_statements)}회 실행했다: {chip_statements}"
    )


# --------------------------------------------------------------------------- #
# 5.6, 5.9 화면: 탭 4개, 해시 유지, 비로그인 리다이렉트.
# --------------------------------------------------------------------------- #


def test_detail_has_four_strategy_tabs(isolated_db) -> None:
    bid = _seed_bid(isolated_db)
    client = _logged_in_client(isolated_db)

    response = client.get(f"/bids/{bid.id}/")

    assert response.status_code == 200
    html = response.text
    for label in ("공고 정보", "낙찰예상금액", "AI 입찰 전략", "첨부파일"):
        assert label in html
    assert html.count('role="tab"') >= 4
    assert 'role="tablist"' in html
    assert html.count('role="tabpanel"') >= 4
    for panel in ("panel-notice", "panel-price", "panel-strategy", "panel-attachments"):
        assert f'id="{panel}"' in html
        tag = re.search(rf'<div id="{panel}"[^>]*>', html)
        assert tag is not None
        assert " hidden" not in tag.group(0)
    assert 'aria-controls="panel-strategy"' in html
    assert 'id="strategy"' in html


def test_strategy_hash_deep_link_is_wired(isolated_db) -> None:
    """#strategy 해시로 전략 영역에 바로 닿는 배선을 확인합니다(5.6)."""
    bid = _seed_bid(isolated_db)
    client = _logged_in_client(isolated_db)

    html = client.get(f"/bids/{bid.id}/").text
    script = client.get("/static/js/copilot-strategy.js").text
    tabs_script = client.get("/static/js/copilot-tabs.js").text

    assert 'id="strategy"' in html
    assert "location.hash" in script
    assert "'#strategy'" in script or '"#strategy"' in script
    assert "location.hash" in tabs_script
    assert "'#strategy'" in tabs_script or '"#strategy"' in tabs_script
    assert "'panel-' + key" in tabs_script


def test_detail_redirects_anonymous_visitor(client, isolated_db) -> None:
    """비로그인 사용자는 로그인 화면으로 돌려보냅니다(5.9 화면)."""
    bid = _seed_bid(isolated_db)

    response = client.get(f"/bids/{bid.id}/", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/accounts/login/")


# --------------------------------------------------------------------------- #
# 5.10, 9.1, 9.2: 문구 정책과 고지 문구.
# --------------------------------------------------------------------------- #


def test_all_copilot_screens_have_no_probability_wording(isolated_db, monkeypatch) -> None:
    monkeypatch.setattr(settings, "MEILI_ENABLED", False, raising=False)
    bid = _seed_bid(isolated_db)
    client = _logged_in_client(isolated_db)

    list_html = client.get("/bids/").text
    detail_html = client.get(f"/bids/{bid.id}/").text

    assert "확률" not in list_html
    assert "확률" not in detail_html


def test_api_payloads_follow_wording_policy_and_disclaimer(
    api_client,  # noqa: F811 - pytest fixture
    isolated_db,
    monkeypatch,
) -> None:
    """9.1 금지 문구 3종과 9.2 고지 문구를 API 응답 전체에서 확인합니다."""
    from src.app.services.copilot import cards as cards_module

    monkeypatch.setattr(
        cards_module,
        "request_collection",
        lambda *args, **kwargs: "queued",
        raising=False,
    )
    _seed_notice(isolated_db, attachments=1)
    _seed_interval(isolated_db)

    summary = api_client.get(f"/api/v1/copilot/notices/{NOTICE_NO}/summary")
    cards = api_client.get(f"/api/v1/copilot/notices/{NOTICE_NO}/cards")

    assert summary.status_code == 200
    assert cards.status_code == 200
    blob = json.dumps([summary.json(), cards.json()], ensure_ascii=False)
    for banned in ("확률", "참가 가능합니다", "독소조항입니다"):
        assert banned not in blob
    assert cards.json()["disclaimer"] == DISCLAIMER


# --------------------------------------------------------------------------- #
# 6.5, 7.7, 8.7 은 기존 시험으로 충분해 여기서 중복하지 않는다.
#   - 6.5 이벤트 5종·한도: tests/test_copilot_events_20261201.py
#   - 6.5 이용권 동시 1건·기간 경계: tests/test_copilot_entitlements_20261201.py
#   - 6.5 보유 면허 기준 전환: tests/test_copilot_self_report_20261201.py
#   - 7.7 02 카드 진행 표시·이후 저장 결과 응답:
#     tests/test_copilot_collect_trigger_20261201.py
#   - 8.7 제재 판정·실적 산출: tests/test_copilot_card_sanction_20261201.py
# --------------------------------------------------------------------------- #
def test_audit_covered_existing_modules_are_importable() -> None:
    """감사표가 인용한 기존 시험 파일이 존재하는지만 고정합니다."""
    from pathlib import Path

    root = Path(__file__).resolve().parent
    for name in (
        "test_copilot_events_20261201.py",
        "test_copilot_entitlements_20261201.py",
        "test_copilot_self_report_20261201.py",
        "test_copilot_collect_trigger_20261201.py",
        "test_copilot_card_sanction_20261201.py",
    ):
        assert (root / name).is_file()
