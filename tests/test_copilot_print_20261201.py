"""공고분석 보고서 통합 뒤 옛 인쇄용 리포트 경로 시험.

사용자 결정(2026-12-05)으로 `/bids/{pk}/strategy/print` 와
`/bids/{pk}/strategy/report.pdf` 는 새 보고서 경로로 307 리다이렉트만 합니다.
이 파일은 다른 시험이 함께 쓰는 공고·분위 통계 시드 도우미와 새 경로 상수를
제공하고, 옛 경로가 자체 렌더링·정산 없이 새 주소만 가리키는지 고정합니다.
SQLite 인메모리 DB 만 쓰고 운영 DB·Redis·Docker 에 붙지 않습니다.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.bid_restrictions import (
    BidAnnouncementLicenseLimit,
    BidAnnouncementParticipationRegion,
)
from src.app.models.bids import BidAnnouncement
from src.app.models.prearng_prices import WinIntervalStat
from src.app.services.bid_preferences import save_bid_preferences
from src.app.services.win_interval_stats import WIN_INTERVAL_QUANTILE_COLUMNS

USER_LICENSE = "1164"
USER_REGION = "seoul"
NOTICE_NO = "R26BK00000001"
INSTITUTION = "서울특별시교육청"
CATEGORY = "Servc"
LWLT_RATE = Decimal("87.745")
DISCLAIMER = (
    "이 정보는 나라장터 공개 데이터와 사용자 등록 정보를 바탕으로 자동 계산한 "
    "참고 자료입니다. 입찰 참가 판단과 그 결과의 책임은 사용자에게 있습니다."
)


def _quantile_values() -> dict[str, Decimal]:
    start = Decimal("90")
    return {
        column: start + Decimal(int(column[1:])) / Decimal("10")
        for column in WIN_INTERVAL_QUANTILE_COLUMNS
    }


@pytest.fixture
def print_client(isolated_db):
    user = CustomUser(
        username="copilot-b4-print",
        password=make_password("pw-b4-1234"),
        email="copilot-b4@example.com",
        nickname="인쇄 검증",
        is_active=True,
        is_staff=False,
        is_superuser=False,
        date_joined=utcnow(),
    )
    isolated_db.add(user)
    isolated_db.commit()
    save_bid_preferences(isolated_db, user.id, [USER_LICENSE], USER_REGION)
    isolated_db.commit()
    token = create_session(user.id, user.username)
    return TestClient(app, cookies={SESSION_COOKIE_NAME: token})


def _seed_interval(db: Any) -> None:
    db.add(
        WinIntervalStat(
            scope="institution",
            institution_name=INSTITUTION,
            category=CATEGORY,
            lwlt_rate=LWLT_RATE,
            window_days=365,
            sample_count=40,
            rebuilt_at=utcnow(),
            **_quantile_values(),
        )
    )
    db.commit()


def _seed_notice(db: Any, *, attachments: int = 2) -> BidAnnouncement:
    now = utcnow()
    raw_data: dict[str, Any] = {"sucsfbidLwltRate": "87.745"}
    for number in range(1, attachments + 1):
        raw_data[f"ntceSpecDocUrl{number}"] = f"https://www.g2b.go.kr/att{number}.pdf"
    row = BidAnnouncement(
        bid_ntce_no=NOTICE_NO,
        bid_ntce_ord="000",
        bid_ntce_nm="경비 용역",
        dminstt_nm=INSTITUTION,
        category=CATEGORY,
        presmpt_prce=100_000_000,
        base_amount=100_000_000,
        bid_ntce_dt=now,
        bid_clse_dt=now + timedelta(days=7),
        openg_dt=now + timedelta(days=8),
        collected_at=now,
        raw_data=raw_data,
    )
    db.add(row)
    db.add(
        BidAnnouncementLicenseLimit(
            bid_ntce_no=NOTICE_NO,
            bid_ntce_ord="000",
            lmt_grp_no="1",
            lmt_sno="1",
            lcns_lmt_nm="경비업/1164",
            permsn_indstryty_list=None,
        )
    )
    db.add(
        BidAnnouncementParticipationRegion(
            bid_ntce_no=NOTICE_NO,
            bid_ntce_ord="000",
            lmt_sno="1",
            prtcpt_psbl_rgn_nm="서울특별시",
        )
    )
    db.commit()
    return row


def _print_path(pk: int) -> str:
    return f"/bids/{pk}/report"


def _legacy_print_path(pk: int) -> str:
    return f"/bids/{pk}/strategy/print"


def _legacy_pdf_path(pk: int) -> str:
    return f"/bids/{pk}/strategy/report.pdf"


def test_legacy_print_redirects_to_report(isolated_db) -> None:
    """옛 인쇄 주소는 자체 렌더링 없이 새 보고서 화면으로 307 만 돌려준다."""
    bid = _seed_notice(isolated_db)

    response = TestClient(app).get(_legacy_print_path(bid.id), follow_redirects=False)

    assert response.status_code == 307
    assert response.headers["location"] == _print_path(bid.id)


def test_legacy_pdf_redirects_to_report_pdf(isolated_db) -> None:
    """옛 PDF 주소는 자체 정산 없이 새 보고서 PDF 로 307 만 돌려준다."""
    bid = _seed_notice(isolated_db)

    response = TestClient(app).get(_legacy_pdf_path(bid.id), follow_redirects=False)

    assert response.status_code == 307
    assert response.headers["location"] == f"/bids/{bid.id}/report.pdf"


def test_report_redirects_anonymous_to_login(client, isolated_db) -> None:
    """새 보고서 화면도 비로그인이면 기존 상세 화면과 같이 로그인으로 보낸다."""
    bid = _seed_notice(isolated_db)

    response = client.get(_print_path(bid.id), follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/accounts/login/?next=")
    assert _print_path(bid.id) in response.headers["location"]


def test_report_returns_404_for_unknown_pk(print_client) -> None:
    response = print_client.get(_print_path(999_999))

    assert response.status_code == 404
