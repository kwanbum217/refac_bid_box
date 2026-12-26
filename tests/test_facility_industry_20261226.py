"""시설관리(면허 1260)를 다섯 번째 대상 업종으로 넣은 계약을 고정합니다.

화면·통계·매일 판정 모집단은 1260 을 포함하고, 가격 모델의 학습·승격·감시·적용
업종은 기존 4개 그대로여야 합니다.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.bid_restrictions import BidAnnouncementLicenseLimit
from src.app.models.bids import BidAnnouncement, BidCompareStatsSnapshot, BidResult
from src.app.services import bid_queries, compare_stats_snapshots, home_summary

FACILITY = "1260"
CORE4_CODES = (
    "1172",
    "1164",
    "1167",
    "1165",
    "1168",
    "2775",
    "1166",
    "1162",
    "5603",
    "5604",
    "5601",
    "5602",
)
CORE4_KEYS = ("dispatch", "security", "sanitation", "job_placement")


@pytest.fixture(autouse=True)
def _sqlite_datetime_adapter() -> Any:
    key = (datetime, sqlite3.PrepareProtocol)
    previous = getattr(sqlite3, "adapters", {}).get(key)
    sqlite3.register_adapter(datetime, lambda value: value.isoformat(" "))
    yield
    if previous is not None:
        sqlite3.register_adapter(datetime, previous)


def _notice(
    db: Any,
    bid_no: str,
    code: str | None,
    *,
    name: str = "종합관리 용역",
    dt: datetime | None = None,
    close: datetime | None = None,
    result: bool = False,
) -> None:
    now = utcnow()
    dt = dt or now - timedelta(days=1)
    db.add(
        BidAnnouncement(
            bid_ntce_no=bid_no,
            bid_ntce_ord="000",
            bid_ntce_nm=name,
            category="Servc",
            dminstt_nm="서울특별시",
            ntce_kind_nm="공고",
            bid_ntce_dt=dt,
            bid_clse_dt=close or now + timedelta(days=2),
            openg_dt=close or now + timedelta(days=2),
            presmpt_prce=100_000_000,
            collected_at=now,
            raw_data={"sucsfbidMthdCd": "낙030001", "sucsfbidMthdNm": "적격심사"},
        )
    )
    if code is not None:
        db.add(
            BidAnnouncementLicenseLimit(
                bid_ntce_no=bid_no,
                bid_ntce_ord="000",
                lmt_grp_no="1",
                lmt_sno="1",
                lcns_lmt_nm=f"업종/{code}",
                collected_at=now,
            )
        )
    if result:
        db.add(
            BidResult(
                bid_ntce_no=bid_no,
                bid_ntce_ord="000",
                bid_ntce_nm=name,
                category="Servc",
                dminstt_nm="서울특별시",
                bidwinnr_nm="테스트업체",
                sucsf_bid_amt=90_000_000,
                rl_openg_dt=now - timedelta(days=1),
                collected_at=now,
            )
        )
    db.commit()


def _client(db: Any) -> TestClient:
    user = CustomUser(
        username="facility_tester",
        password=make_password("pw-facility-1234"),
        email="facility@example.com",
        nickname="시설",
        is_active=True,
        is_staff=False,
        is_superuser=False,
        date_joined=utcnow(),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    token = create_session(user.id, user.username)
    return TestClient(app, cookies={SESSION_COOKIE_NAME: token})


def test_list_and_results_include_facility_notice(isolated_db) -> None:
    _notice(isolated_db, "FAC-1", FACILITY, name="본관 종합관리 용역", result=True)
    _notice(isolated_db, "OTHER-1", "9999", name="무관 업종 용역", result=True)
    client = _client(isolated_db)

    listed = client.get("/bids/")
    results = client.get("/bids/results/")

    assert "시설관리" in listed.text
    assert "본관 종합관리 용역" in listed.text
    assert "본관 종합관리 용역" in results.text
    assert "무관 업종 용역" not in listed.text
    assert "5대 업종" in results.text


def test_four_industry_selection_excludes_facility(isolated_db) -> None:
    """기존 4개 업종만 고르면 시설관리 공고가 끼지 않아 목록이 main 과 같습니다."""
    _notice(isolated_db, "DIS-1", "1172")
    _notice(isolated_db, "FAC-1", FACILITY)

    page = bid_queries.list_announcements(isolated_db, lic=",".join(CORE4_CODES))

    assert [row.bid_ntce_no for row in page.object_list] == ["DIS-1"]


def test_facility_filter_selects_only_facility(isolated_db) -> None:
    _notice(isolated_db, "DIS-1", "1172")
    _notice(isolated_db, "FAC-1", FACILITY)

    codes = bid_queries.industry_filter_codes(FACILITY)
    page = bid_queries.list_announcements(isolated_db, lic=",".join(codes))

    assert codes == [FACILITY]
    assert [row.bid_ntce_no for row in page.object_list] == ["FAC-1"]


def test_home_and_compare_stats_count_facility(isolated_db) -> None:
    now = datetime(2026, 12, 26, 12)
    _notice(
        isolated_db,
        "FAC-1",
        FACILITY,
        dt=now - timedelta(days=1),
        close=now + timedelta(days=1),
        result=True,
    )

    summary = home_summary.get_home_summary(isolated_db, now=now)
    compare_stats_snapshots.rebuild_compare_stats_snapshots(isolated_db)
    totals = isolated_db.scalar(
        select(BidCompareStatsSnapshot.payload).where(
            BidCompareStatsSnapshot.snapshot_key
            == compare_stats_snapshots.SNAPSHOT_KEY_INDUSTRY_TOTALS
        )
    )

    assert summary["open_count"] == 1
    assert totals["announce_count"] == 1
    assert totals["result_count"] == 1


def test_old_scope_cache_and_snapshot_keys_are_retired() -> None:
    assert compare_stats_snapshots.COMPARE_STATS_DEFINITION_VERSION > 4
    assert compare_stats_snapshots.SNAPSHOT_KEY_INDUSTRY_TOTALS != "industry_totals:v4"
    assert home_summary.SERVIC_COUNTS_CACHE_KEY != "home:summary:servc_counts:v4"


def test_stored_four_industry_preference_stays_and_facility_can_be_saved(isolated_db) -> None:
    from src.app.services.bid_preferences import get_bid_preferences, save_bid_preferences

    save_bid_preferences(isolated_db, 1, license_codes=list(CORE4_CODES), region_code="")
    isolated_db.commit()
    assert FACILITY not in get_bid_preferences(isolated_db, 1).license_codes

    save_bid_preferences(isolated_db, 2, license_codes=[FACILITY], region_code="")
    isolated_db.commit()
    assert get_bid_preferences(isolated_db, 2).license_codes == [FACILITY]


def test_daily_judge_population_and_coverage_split(isolated_db) -> None:
    from scripts.reclass_batch import iter_core4_candidates
    from src.tasks.core4_coverage_history import compute_key_coverage

    dt = datetime(2026, 12, 5, 1)
    _notice(isolated_db, "20261205-001", "1162", name="본관 용역", dt=dt)
    _notice(isolated_db, "20261205-002", FACILITY, name="별관 용역", dt=dt)
    _notice(isolated_db, "20261205-003", "9999", name="별관 용역", dt=dt)

    population = iter_core4_candidates(isolated_db, since=datetime(2026, 12, 1))
    record = compute_key_coverage(
        isolated_db, since=datetime(2026, 1, 1), exclusions={}, now=datetime(2026, 12, 6)
    )

    assert sorted(t.bid_ntce_no for t in population) == ["20261205-001", "20261205-002"]
    assert record["population"] == 1
    assert [row["bid_ntce_no"] for row in record["missing_keys"]] == ["20261205-001"]
    assert record["facility"]["population"] == 1
    assert record["facility"]["missing_keys"][0]["bid_ntce_no"] == "20261205-002"


def test_model_industries_match_main_and_exclude_facility(isolated_db) -> None:
    from scripts.copilot_gold_candidates import INDUSTRY_LABELS
    from src.ml import auto_promotion, core4_floor_frame, floor_excess_model

    _notice(isolated_db, "FAC-1", FACILITY)

    assert floor_excess_model.core4_industry_codes() == CORE4_CODES
    assert auto_promotion.INDUSTRY_KEYS == CORE4_KEYS
    assert tuple(auto_promotion.INDUSTRY_CODES_BY_KEY) == CORE4_KEYS
    assert core4_floor_frame.INDUSTRY_FLAG_KEYS == CORE4_KEYS
    assert tuple(INDUSTRY_LABELS) == CORE4_KEYS
    assert floor_excess_model.bid_matches_core4_industry(isolated_db, "FAC-1", "000") is False
    assert FACILITY in bid_queries.BID_INDUSTRY_CODES
