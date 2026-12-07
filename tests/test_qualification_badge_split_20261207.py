"""공고 목록·검색·상세의 적격심사 표시를 점수 계산 가능 여부와 분리한 계약 시험.

적격심사 공고(낙찰방법 코드·낙찰방법명 계열이 적격심사이거나 재분류 판정이
qualification)는 계산이 차단되어도 목록에 적격심사 뱃지를 달고, 계산할 수 없을
때만 그 사유를 뱃지 옆에 짧게 붙입니다. qual 필터는 적격심사 전체가 기본이고
'계산 가능만' 선택지가 기존 결과를 그대로 냅니다.

Meilisearch·운영 DB·Redis·Docker 에 닿지 않습니다. conftest 의 SQLite 인메모리 DB
와 httpx 대역만 씁니다.
"""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import Mock

import httpx

from src.app.core.config import settings
from src.app.core.timeutil import utcnow
from src.app.models.bid_restrictions import BidAnnouncementLicenseLimit
from src.app.models.bids import BidAnnouncement
from src.app.services import bid_queries
from src.app.services.bid_queries import is_qualification_analyzable
from src.app.services.search_index import MeiliSearchClient, announcement_document
from tests.test_ui_ssr import auth_client, seeded_user  # noqa: F401

BADGE_TEXT = "적격심사 분석"
BLOCKED_TEXT = "기관 기준·계산 불가"
NO_BASE_AMOUNT_TEXT = "예정가격 기준액 없음·계산 불가"

QUALIFICATION_RAW = {
    "prearngPrceDcsnMthdNm": "복수예가",
    "sucsfbidMthdNm": "시설분야용역 적격심사 추정가격 5억원 미만",
    "sucsfbidLwltRate": "89.995",
    "srvceDivNm": "일반용역",
}
MANUAL_RAW = {
    "prearngPrceDcsnMthdNm": "복수예가",
    "sucsfbidMthdNm": "적격심사제-관리규정외 수기심사",
    "sucsfbidLwltRate": "88.0",
    "srvceDivNm": "일반용역",
}
NEGOTIATION_RAW = {
    "prearngPrceDcsnMthdNm": "복수예가",
    "sucsfbidMthdNm": "협상에의한계약",
    "sucsfbidLwltRate": "89.995",
    "srvceDivNm": "일반용역",
}
# 수기심사(MANUAL_EVALUATION) 표기이면서 첨부 판정이 경기도 일반용역 별표를
# 인용한 공고입니다. MANUAL_EVAL_RECLASS_PIN_ENABLED 가 켜지면 그 별표로 계산합니다.
MANUAL_EVAL_PIN_RAW = {
    "prearngPrceDcsnMthdNm": "복수예가",
    "sucsfbidMthdNm": "적격심사제-관리규정외 수기심사",
    "sucsfbidMthdCd": "낙030001",
    "sucsfbidLwltRate": "86.745",
    "srvceDivNm": "일반용역",
    "bidNtceDt": "2026-07-10 11:30:45",
    "ntceInsttNm": "경기도",
    "dminsttNm": "경기도",
    "presmptPrce": "400000000",
}
GG_GENERAL_RULE_ID = "SERVC_LOCAL_GG_20250808_ATTACH_1_6"


def _bid(
    bid_id: int,
    raw: dict,
    *,
    presmpt_prce: int | None = 500_000_000,
    category: str = "Servc",
) -> BidAnnouncement:
    return BidAnnouncement(
        id=bid_id,
        bid_ntce_no=f"QBADGE-{bid_id}",
        bid_ntce_ord="000",
        bid_ntce_nm=f"적격심사 뱃지 분리 시험 {bid_id}",
        dminstt_nm="뱃지 분리 수요기관",
        category=category,
        presmpt_prce=presmpt_prce,
        raw_data=dict(raw),
    )


def _seed(
    db,
    ntce_no: str,
    raw: dict,
    *,
    presmpt_prce: int | None = 500_000_000,
    day_offset: int = 0,
) -> BidAnnouncement:
    """목록 기본 조건(4개 업종)에 걸리도록 면허제한 행을 함께 심습니다."""
    now = utcnow()
    bid = BidAnnouncement(
        bid_ntce_no=ntce_no,
        bid_ntce_ord="000",
        bid_ntce_nm=f"적격심사 뱃지 분리 시험 {ntce_no}",
        dminstt_nm="뱃지 분리 수요기관",
        category="Servc",
        presmpt_prce=presmpt_prce,
        bid_ntce_dt=now - timedelta(days=day_offset),
        bid_clse_dt=now + timedelta(days=7),
        collected_at=now,
        raw_data=dict(raw),
    )
    db.add(bid)
    db.commit()
    db.add(
        BidAnnouncementLicenseLimit(
            bid_ntce_no=ntce_no,
            bid_ntce_ord="000",
            lmt_grp_no="1",
            lmt_sno="1",
            lcns_lmt_nm="건물위생관리업/1162",
            collected_at=now,
        )
    )
    db.commit()
    db.refresh(bid)
    return bid


def _row_html(html: str, title: str) -> str:
    start = html.index(title)
    row_start = html.rfind("<tr", 0, start)
    row_end = html.index("</tr>", start)
    return html[row_start:row_end]


def test_blocked_qualification_is_badge_target_but_not_analyzable():
    from src.app.services.bid_queries import (
        is_qualification_announcement,
        qualification_badge_labels,
    )

    bid = _bid(1, MANUAL_RAW)

    assert is_qualification_announcement(bid) is True
    assert is_qualification_analyzable(bid) is False
    assert qualification_badge_labels([bid]) == {1: BLOCKED_TEXT}


def test_qualification_without_reference_amount_keeps_badge_and_shows_reason():
    from src.app.services.bid_queries import (
        is_qualification_announcement,
        qualification_badge_labels,
    )

    bid = _bid(2, QUALIFICATION_RAW, presmpt_prce=None)

    assert is_qualification_announcement(bid) is True
    assert is_qualification_analyzable(bid) is False
    assert qualification_badge_labels([bid]) == {2: NO_BASE_AMOUNT_TEXT}


def test_computable_qualification_has_badge_without_reason():
    from src.app.services.bid_queries import (
        is_qualification_announcement,
        qualification_badge_labels,
    )

    bid = _bid(3, QUALIFICATION_RAW)

    assert is_qualification_announcement(bid) is True
    assert is_qualification_analyzable(bid) is True
    assert qualification_badge_labels([bid]) == {3: None}


def test_non_qualification_bid_is_not_a_badge_target():
    from src.app.services.bid_queries import (
        is_qualification_announcement,
        qualification_badge_labels,
    )

    bid = _bid(4, NEGOTIATION_RAW)

    assert is_qualification_announcement(bid) is False
    assert qualification_badge_labels([bid]) == {}


def test_qualification_code_family_marks_badge_regardless_of_name():
    """낙찰방법 코드가 적격심사 계열이면 낙찰방법명이 비적격 계열이어도 뱃지 대상이다."""
    from src.app.services.bid_queries import is_qualification_announcement

    bid = _bid(
        5,
        {"sucsfbidMthdCd": "낙030001", "sucsfbidMthdNm": "제한적최저가(낙찰하한율)"},
    )

    assert is_qualification_announcement(bid) is True


def test_qual_filter_all_includes_blocked_qualification_but_calc_does_not(monkeypatch, isolated_db):
    monkeypatch.setattr(settings, "MEILI_ENABLED", False, raising=False)
    computable = _seed(isolated_db, "QB-ALL-1", QUALIFICATION_RAW, day_offset=0)
    blocked = _seed(isolated_db, "QB-ALL-2", MANUAL_RAW, day_offset=1)
    other = _seed(isolated_db, "QB-ALL-3", NEGOTIATION_RAW, day_offset=2)

    everything = bid_queries.list_announcements(isolated_db, qualification_include_blocked=True)
    assert [row.id for row in everything.object_list] == [computable.id, blocked.id]

    calc_only = bid_queries.list_announcements(isolated_db, qualification_only=True)
    assert [row.id for row in calc_only.object_list] == [computable.id]

    unfiltered = bid_queries.list_announcements(isolated_db)
    assert {row.id for row in unfiltered.object_list} == {computable.id, blocked.id, other.id}


def test_calc_option_matches_is_qualification_analyzable(monkeypatch, isolated_db):
    """'계산 가능만' 선택지는 기존 is_qualification_analyzable 결과와 같다."""
    monkeypatch.setattr(settings, "MEILI_ENABLED", False, raising=False)
    bids = [
        _seed(isolated_db, "QB-CALC-1", QUALIFICATION_RAW, day_offset=0),
        _seed(isolated_db, "QB-CALC-2", MANUAL_RAW, day_offset=1),
        _seed(isolated_db, "QB-CALC-3", QUALIFICATION_RAW, presmpt_prce=None, day_offset=2),
    ]

    page = bid_queries.list_announcements(isolated_db, qualification_only=True)

    expected = {
        row.id
        for row in bid_queries.list_announcements(isolated_db).object_list
        if is_qualification_analyzable(row)
    }
    assert {row.id for row in page.object_list} == expected == {bids[0].id}


def _pin_reclass():
    from src.app.services.method_reclass_store import MethodReclassification

    return MethodReclassification(verdict="qualification", rule_key=GG_GENERAL_RULE_ID)


def test_manual_eval_pin_off_keeps_badge_and_block_reason(monkeypatch):
    """수기심사 재분류 고정이 꺼져 있으면 뱃지는 달고 기관 기준 차단을 표시한다."""
    from src.app.services.band_regime_lookup import attachment_regime_key
    from src.app.services.bid_queries import (
        is_qualification_announcement,
        qualification_badge_labels,
    )

    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", False, raising=False)
    bid = _bid(21, MANUAL_EVAL_PIN_RAW, presmpt_prce=400_000_000)
    reclass = _pin_reclass()

    assert is_qualification_announcement(bid, reclass) is True
    assert is_qualification_analyzable(bid, None, reclass) is False
    labels = qualification_badge_labels(
        [bid], method_reclassifications={attachment_regime_key(bid): reclass}
    )
    assert labels == {21: BLOCKED_TEXT}


def test_manual_eval_pin_on_follows_rule_resolution(monkeypatch):
    """고정이 켜지고 규칙이 해석되면 같은 공고가 계산 가능해져 사유가 사라진다."""
    from src.app.services.band_regime_lookup import attachment_regime_key
    from src.app.services.bid_queries import (
        is_qualification_announcement,
        qualification_badge_labels,
    )

    monkeypatch.setattr(settings, "MANUAL_EVAL_RECLASS_PIN_ENABLED", True, raising=False)
    bid = _bid(22, MANUAL_EVAL_PIN_RAW, presmpt_prce=400_000_000)
    reclass = _pin_reclass()

    assert is_qualification_announcement(bid, reclass) is True
    assert is_qualification_analyzable(bid, None, reclass) is True
    labels = qualification_badge_labels(
        [bid], method_reclassifications={attachment_regime_key(bid): reclass}
    )
    assert labels == {22: None}


def test_index_document_splits_qualification_and_analyzable():
    blocked_doc = announcement_document(_bid(11, MANUAL_RAW))
    computable_doc = announcement_document(_bid(12, QUALIFICATION_RAW))
    other_doc = announcement_document(_bid(13, NEGOTIATION_RAW))

    assert blocked_doc.get("qualification") is True
    assert blocked_doc.get("qualification_analyzable") is False
    assert computable_doc.get("qualification") is True
    assert computable_doc.get("qualification_analyzable") is True
    assert other_doc.get("qualification") is False
    assert other_doc.get("qualification_analyzable") is False


def _meili_search(monkeypatch, **kwargs) -> str:
    response = Mock()
    response.content = b"{}"
    response.json.return_value = {"hits": [], "estimatedTotalHits": 0}
    response.raise_for_status.return_value = None
    request = Mock(return_value=response)
    monkeypatch.setattr(httpx, "request", request)
    client = MeiliSearchClient(base_url="http://search", master_key="test-key")
    client.search(
        query="",
        dataset="announcement",
        category=None,
        region=None,
        sort=["bid_ntce_dt:desc"],
        offset=0,
        limit=20,
        **kwargs,
    )
    return request.call_args.kwargs["json"]["filter"]


def test_meili_search_filters_qualification_and_analyzable_separately(monkeypatch):
    blocked_filter = _meili_search(monkeypatch, qualification_include_blocked=True)
    assert "qualification = true" in blocked_filter
    assert "qualification_analyzable" not in blocked_filter

    calc_filter = _meili_search(monkeypatch, qualification_only=True)
    assert "qualification_analyzable = true" in calc_filter


def test_bid_list_shows_badge_and_blocked_reason(auth_client, isolated_db):  # noqa: F811
    computable = _seed(isolated_db, "QB-LIST-1", QUALIFICATION_RAW, day_offset=0)
    blocked = _seed(isolated_db, "QB-LIST-2", MANUAL_RAW, day_offset=1)
    other = _seed(isolated_db, "QB-LIST-3", NEGOTIATION_RAW, day_offset=2)

    response = auth_client.get("/bids/")

    assert response.status_code == 200
    blocked_row = _row_html(response.text, blocked.bid_ntce_nm)
    assert BADGE_TEXT in blocked_row
    assert BLOCKED_TEXT in blocked_row
    computable_row = _row_html(response.text, computable.bid_ntce_nm)
    assert BADGE_TEXT in computable_row
    assert BLOCKED_TEXT not in computable_row
    assert BADGE_TEXT not in _row_html(response.text, other.bid_ntce_nm)


def test_bid_list_qual_filter_options(auth_client, isolated_db):  # noqa: F811
    blocked = _seed(isolated_db, "QB-OPT-1", MANUAL_RAW, day_offset=0)
    computable = _seed(isolated_db, "QB-OPT-2", QUALIFICATION_RAW, day_offset=1)

    all_qualification = auth_client.get("/bids/", params={"qual": "1"})
    assert all_qualification.status_code == 200
    assert blocked.bid_ntce_nm in all_qualification.text
    assert computable.bid_ntce_nm in all_qualification.text

    calc_only = auth_client.get("/bids/", params={"qual": "calc"})
    assert calc_only.status_code == 200
    assert blocked.bid_ntce_nm not in calc_only.text
    assert computable.bid_ntce_nm in calc_only.text


def test_bid_detail_shows_badge_and_blocked_reason(auth_client, isolated_db):  # noqa: F811
    blocked = _seed(isolated_db, "QB-DETAIL-1", MANUAL_RAW)
    other = _seed(isolated_db, "QB-DETAIL-2", NEGOTIATION_RAW, day_offset=1)

    response = auth_client.get(f"/bids/{blocked.id}/")

    assert response.status_code == 200
    assert 'title="적격심사 공고입니다"' in response.text
    assert BLOCKED_TEXT in response.text

    other_response = auth_client.get(f"/bids/{other.id}/")
    assert other_response.status_code == 200
    assert 'title="적격심사 공고입니다"' not in other_response.text


def test_qual_filter_reaches_meili_as_qualification_condition(monkeypatch, isolated_db):
    """목록 필터가 검색 계층에 적격심사 조건으로 전달된다."""
    from unittest.mock import patch

    from src.app.services.search_index import SearchPage

    search = Mock(return_value=SearchPage(ids=[], has_next=False))
    monkeypatch.setattr(settings, "MEILI_ENABLED", True, raising=False)
    with patch("src.app.services.search_index.MeiliSearchClient.search", search):
        bid_queries.list_announcements(isolated_db, qualification_include_blocked=True)

    assert search.call_args.kwargs["qualification_only"] is True
    assert search.call_args.kwargs["qualification_include_blocked"] is True


def test_qual_filter_all_uses_sql_fallback_when_meili_disabled(monkeypatch, isolated_db):
    monkeypatch.setattr(settings, "MEILI_ENABLED", False, raising=False)
    blocked = _seed(isolated_db, "QB-SQL-1", MANUAL_RAW)

    page = bid_queries.list_announcements(isolated_db, qualification_include_blocked=True)

    assert [row.id for row in page.object_list] == [blocked.id]
