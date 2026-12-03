"""AI 입찰 코파일럿 4단계 서버 PDF 리포트 시험(설계서 8.6, 결정 D4-4).

인쇄용 리포트(6.4)와 같은 카드 데이터로 `/bids/{pk}/strategy/report.pdf` 가
PDF 바이트를 내려주는지, 한글 글꼴 설정(`COPILOT_PDF_FONT_PATH`)이 비었거나
파일이 없으면 404 로 기능을 끄는지, 이용량 차감과 마크업 이스케이프가
지켜지는지 고정합니다. SQLite 인메모리 DB 만 쓰고 운영 DB·Redis 를 쓰지 않습니다.
실제 글꼴 임베딩 시험은 시스템 글꼴이 있을 때만 돌고 없으면 skip 합니다.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src.app.core.config import settings
from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.bid_restrictions import (
    BidAnnouncementLicenseLimit,
    BidAnnouncementParticipationRegion,
)
from src.app.models.bids import BidAnnouncement
from src.app.models.copilot import CopilotPlan, CopilotUsageLedger
from src.app.models.prearng_prices import WinIntervalStat
from src.app.services.bid_preferences import save_bid_preferences
from src.app.services.copilot import features
from src.app.services.copilot.entitlements import ConsumeResult
from src.app.services.win_interval_stats import WIN_INTERVAL_QUANTILE_COLUMNS

USER_LICENSE = "1164"
USER_REGION = "seoul"
NOTICE_NO = "R26BK00000001"
INSTITUTION = "서울특별시교육청"
CATEGORY = "Servc"
LWLT_RATE = Decimal("87.745")

FONT_CANDIDATES: tuple[str, ...] = (
    "/System/Library/Fonts/Supplemental/AppleGothic.ttf",
    "/System/Library/Fonts/Supplemental/NotoSansGothic-Regular.ttf",
    "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
    "/usr/share/fonts/truetype/nanum/NanumBarunGothic.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "C:/Windows/Fonts/malgun.ttf",
    "C:/Windows/Fonts/NanumGothic.ttf",
)


def _system_font() -> str | None:
    for candidate in FONT_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    return None


SYSTEM_FONT = _system_font()
needs_font = pytest.mark.skipif(SYSTEM_FONT is None, reason="시스템에 TTF 한글 글꼴이 없습니다.")


def _quantile_values() -> dict[str, Decimal]:
    start = Decimal("90")
    return {
        column: start + Decimal(int(column[1:])) / Decimal("10")
        for column in WIN_INTERVAL_QUANTILE_COLUMNS
    }


@pytest.fixture
def pdf_client(isolated_db):
    user = CustomUser(
        username="copilot-d6-pdf",
        password=make_password("pw-d6-1234"),
        email="copilot-d6@example.com",
        nickname="PDF 검증",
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


def _pdf_path(pk: int) -> str:
    return f"/bids/{pk}/strategy/report.pdf"


def _print_path(pk: int) -> str:
    return f"/bids/{pk}/strategy/print"


@needs_font
def test_pdf_route_returns_pdf_file(pdf_client, isolated_db, monkeypatch) -> None:
    """카드 데이터를 담은 PDF 바이트를 첨부 파일로 내려준다."""
    assert SYSTEM_FONT is not None
    monkeypatch.setattr(settings, "COPILOT_PDF_FONT_PATH", SYSTEM_FONT)
    bid = _seed_notice(isolated_db)
    _seed_interval(isolated_db)

    response = pdf_client.get(_pdf_path(bid.id))

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"] == (
        f'attachment; filename="{NOTICE_NO}-000.pdf"'
    )
    assert response.content.startswith(b"%PDF-")
    assert b"%%EOF" in response.content[-1024:]
    assert len(response.content) > 2_000


@needs_font
def test_pdf_report_includes_download_link_on_print_page(
    pdf_client, isolated_db, monkeypatch
) -> None:
    """글꼴이 설정되면 인쇄 화면 인쇄 버튼 옆에 PDF 내려받기 링크를 둔다."""
    assert SYSTEM_FONT is not None
    monkeypatch.setattr(settings, "COPILOT_PDF_FONT_PATH", SYSTEM_FONT)
    bid = _seed_notice(isolated_db)
    _seed_interval(isolated_db)

    body = pdf_client.get(_print_path(bid.id)).text

    assert "PDF 내려받기" in body
    assert f'href="{_pdf_path(bid.id)}"' in body
    assert "window.print()" in body


def test_print_page_hides_download_link_without_font(pdf_client, isolated_db, monkeypatch) -> None:
    """글꼴 설정이 비면 인쇄 화면에서 PDF 링크를 숨긴다."""
    monkeypatch.setattr(settings, "COPILOT_PDF_FONT_PATH", "")
    bid = _seed_notice(isolated_db)
    _seed_interval(isolated_db)

    response = pdf_client.get(_print_path(bid.id))
    body = response.text

    assert response.status_code == 200
    assert "PDF 내려받기" not in body
    assert _pdf_path(bid.id) not in body


def test_pdf_route_returns_404_when_font_setting_empty(
    pdf_client, isolated_db, monkeypatch
) -> None:
    """글꼴 설정이 비면 PDF 기능을 끄고 404 를 돌려준다."""
    monkeypatch.setattr(settings, "COPILOT_PDF_FONT_PATH", "")
    bid = _seed_notice(isolated_db)

    response = pdf_client.get(_pdf_path(bid.id))

    assert response.status_code == 404


def test_pdf_route_returns_404_when_font_file_missing(
    pdf_client, isolated_db, monkeypatch, tmp_path
) -> None:
    """설정 경로의 글꼴 파일이 없어도 404 로 기능을 끈다."""
    monkeypatch.setattr(settings, "COPILOT_PDF_FONT_PATH", str(tmp_path / "missing-font.ttf"))
    bid = _seed_notice(isolated_db)

    response = pdf_client.get(_pdf_path(bid.id))

    assert response.status_code == 404


@needs_font
def test_pdf_route_redirects_anonymous_to_login(client, isolated_db, monkeypatch) -> None:
    """비로그인은 인쇄 화면과 같이 로그인으로 보낸다."""
    assert SYSTEM_FONT is not None
    monkeypatch.setattr(settings, "COPILOT_PDF_FONT_PATH", SYSTEM_FONT)
    bid = _seed_notice(isolated_db)

    response = client.get(_pdf_path(bid.id), follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/accounts/login/?next=")
    assert _pdf_path(bid.id) in response.headers["location"]


@needs_font
def test_pdf_route_returns_403_when_quota_exceeded(pdf_client, isolated_db, monkeypatch) -> None:
    """이용량을 다 쓴 회원에게는 PDF 대신 403 과 안내 문구를 돌려준다."""
    assert SYSTEM_FONT is not None
    monkeypatch.setattr(settings, "COPILOT_PDF_FONT_PATH", SYSTEM_FONT)
    bid = _seed_notice(isolated_db)

    def _blocked(*args: Any, **kwargs: Any) -> ConsumeResult:
        return ConsumeResult(
            allowed=False,
            charged=False,
            used=3,
            quota=3,
            reason="quota_exceeded",
        )

    monkeypatch.setattr("src.app.api.ui.entitlements.consume", _blocked)

    response = pdf_client.get(_pdf_path(bid.id))

    assert response.status_code == 403
    assert "이번 달 심층 리포트 사용량을 모두 사용했습니다" in response.json()["detail"]


@needs_font
def test_pdf_403_includes_credit_when_enabled(pdf_client, isolated_db, monkeypatch) -> None:
    """크레딧이 켜져 있으면 PDF 403 문구에 보유·필요 수량과 지급 요청을 넣는다."""
    assert SYSTEM_FONT is not None
    monkeypatch.setattr(settings, "COPILOT_PDF_FONT_PATH", SYSTEM_FONT)
    monkeypatch.setattr(settings, "COPILOT_CREDITS_ENABLED", True)
    monkeypatch.setitem(
        features.FEATURES,
        "deep_report",
        dataclasses.replace(features.FEATURES["deep_report"], tier_now=features.TIER_PAID),
    )
    isolated_db.add(CopilotPlan(code="free", monthly_quota=1, features={}, active=True))
    isolated_db.commit()
    bid = _seed_notice(isolated_db)
    isolated_db.add(
        CopilotUsageLedger(
            user_id=1,
            period_start=datetime(2026, 11, 30, 15, 0, 0),
            bid_ntce_no="R26BK09999999",
            bid_ntce_ord="000",
            feature="deep_report",
            units=1,
        )
    )
    isolated_db.commit()

    detail = pdf_client.get(_pdf_path(bid.id)).json()["detail"]

    assert "보유 크레딧은 0개" in detail
    assert "1개가 필요합니다" in detail
    assert "관리자에게 지급을 요청" in detail


@needs_font
def test_pdf_route_returns_404_for_unknown_pk(pdf_client, isolated_db, monkeypatch) -> None:
    """없는 공고는 인쇄 화면과 같이 404 다."""
    assert SYSTEM_FONT is not None
    monkeypatch.setattr(settings, "COPILOT_PDF_FONT_PATH", SYSTEM_FONT)

    response = pdf_client.get(_pdf_path(999_999))

    assert response.status_code == 404


def test_pdf_route_is_hidden_from_openapi() -> None:
    """UI 라우트 관례대로 OpenAPI 경로 수를 늘리지 않는다."""
    paths = app.openapi()["paths"]

    assert _pdf_path(1) not in paths


@needs_font
def test_render_escapes_paragraph_markup() -> None:
    """공고명·근거 문자열의 <, >, & 가 마크업으로 해석되지 않는다."""
    assert SYSTEM_FONT is not None
    from src.app.services.copilot.pdf_report import render_strategy_pdf

    pdf_bytes = render_strategy_pdf(
        notice={
            "bid_ntce_no": NOTICE_NO,
            "bid_ntce_ord": "000",
            "bid_ntce_nm": '<script>alert("x")</script> & <b>공고</b>',
            "dminstt_nm": "A&B <기관>",
            "notice_at": "2026.12.01",
            "close_at": "2026.12.08",
            "open_at": "2026.12.09",
            "presmpt_prce": 100_000_000,
        },
        summary=[{"key": "risk", "label": "원문 리스크", "text": "3 < 5 & 확인"}],
        cards={
            "qualification": {
                "verdict": {"label": "확인"},
                "items": [
                    {
                        "status": "ok",
                        "text": "면허 <script> 확인",
                        "evidence": [{"source": "notice", "ref": "lmt", "value": "a & b <c>"}],
                    }
                ],
            },
            "risk": {
                "verdict": {"label": "준비 중"},
                "items": [],
                "details": None,
            },
            "market": {
                "verdict": {"label": "데이터 있음"},
                "items": [],
                "details": {
                    "representative": "95.00",
                    "frequent_low": "90",
                    "frequent_high": "96",
                    "competition_average": "3.0",
                    "winner_top": [{"bidwinnr_nm": "가나다", "count": 2}],
                },
            },
        },
        generated_at="2026.12.01 10:00",
        data_as_of="2026.12.01",
        font_path=SYSTEM_FONT,
        disclaimer="고지 <문구> & 안내",
    )

    assert pdf_bytes.startswith(b"%PDF-")
    assert b"%%EOF" in pdf_bytes[-1024:]


def test_render_rejects_missing_font() -> None:
    """글꼴 경로가 비면 렌더 함수가 거부한다(라우트 404 의 근거)."""
    from src.app.services.copilot.pdf_report import (
        PdfFontUnavailable,
        render_strategy_pdf,
    )

    with pytest.raises(PdfFontUnavailable):
        render_strategy_pdf(
            notice={"bid_ntce_no": NOTICE_NO, "bid_ntce_ord": "000"},
            summary=[],
            cards={},
            generated_at="2026.12.01 10:00",
            data_as_of="2026.12.01",
            font_path="",
        )
