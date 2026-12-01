"""AI 입찰 코파일럿 2단계 인쇄용 리포트 시험.

설계서 6.4(경로 `/bids/{pk}/strategy/print`, 카드 데이터를 인쇄 전용 템플릿으로
렌더, `@media print`)와 9.2(고지 문구)를 고정합니다. SQLite 인메모리 DB 만 쓰고
운영 DB·Redis·Docker 에 붙지 않습니다. 기준 코드에는 라우트와 템플릿이 없어
200·리다이렉트를 단언하는 시험이 실패합니다(수집 오류 아님).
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
    return f"/bids/{pk}/strategy/print"


def test_print_report_renders_cards_and_disclaimer(print_client, isolated_db) -> None:
    """로그인 회원은 카드·3줄 요약·고지 문구가 담긴 인쇄용 HTML 을 받는다."""
    bid = _seed_notice(isolated_db)
    _seed_interval(isolated_db)

    response = print_client.get(_print_path(bid.id))
    body = response.text

    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "AI 입찰 코파일럿 리포트" in body
    assert f"{NOTICE_NO}-000" in body
    assert "경비 용역" in body
    assert "100,000,000원" in body
    assert "3줄 요약" in body
    assert "01 자격 요건" in body
    assert "02 원문 리스크" in body
    assert "03 발주처 성향" in body
    assert "준비 중" in body
    assert "근거 목록" in body
    assert "lmt_grp_no=1, lmt_sno=1" in body
    assert "95.00%" in body
    assert DISCLAIMER in body
    assert "생성 시각" in body
    assert "데이터 기준일" in body
    assert "Asia/Seoul" in body


def test_print_report_has_print_only_layout(print_client, isolated_db) -> None:
    """인쇄 CSS 와 화면 전용 인쇄 버튼을 두고, base.html 메뉴는 쓰지 않는다."""
    bid = _seed_notice(isolated_db)
    _seed_interval(isolated_db)

    body = print_client.get(_print_path(bid.id)).text

    assert "@page" in body
    assert "size: A4" in body
    assert "@media print" in body
    assert "window.print()" in body
    assert 'id="sidebar"' not in body
    assert "mobile-nav-drawer" not in body
    assert "로그아웃" not in body
    assert "|safe" not in body


def test_print_report_keeps_wording_policy(print_client, isolated_db) -> None:
    """9.1 문구 정책대로 '확률' 표현을 쓰지 않는다."""
    bid = _seed_notice(isolated_db)
    _seed_interval(isolated_db)

    body = print_client.get(_print_path(bid.id)).text

    assert "확률" not in body


def test_print_report_redirects_anonymous_to_login(client, isolated_db) -> None:
    """비로그인은 기존 상세 화면과 같이 로그인으로 보낸다."""
    bid = _seed_notice(isolated_db)

    response = client.get(_print_path(bid.id), follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/accounts/login/?next=")
    assert _print_path(bid.id) in response.headers["location"]


def test_print_report_returns_404_for_unknown_pk(print_client) -> None:
    response = print_client.get(_print_path(999_999))

    assert response.status_code == 404
