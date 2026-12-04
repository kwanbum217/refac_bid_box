"""코파일럿 인쇄·PDF 표시 일치와 02 카드 준비 뒤 요약 갱신 시험.

2026-12-04 화면 실기 확인에서 찾은 두 가지를 고정합니다.

1. 인쇄(PDF 포함) 카드의 상태 라벨과 항목 문구가 웹 API 카드와 같아야 한다.
   특히 01 카드 실적 항목과 unknown 라벨이 인쇄에서만 '준비 중'으로 남지 않는다.
2. 02 카드가 준비 완료로 바뀌면 3줄 요약의 리스크 줄도 카드 판정과 발견 건수로
   바뀌어야 하며, 웹 탭은 카드가 바뀔 때 요약을 다시 불러와야 한다.

SQLite 인메모리 DB 만 쓰고 운영 DB·Redis·Docker 에 붙지 않습니다.
"""

from __future__ import annotations

import importlib
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.attachments import (
    ATTACHMENT_STATUS_STORED,
    BidAttachmentFile,
    BidAttachmentText,
)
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
NOTICE_NO = "R26BK00000071"
INSTITUTION = "서울특별시교육청"
CATEGORY = "Servc"
LWLT_RATE = Decimal("87.745")
UNILATERAL_TEXT = "발주기관이 필요하다고 인정하는 경우 과업을 변경할 수 있다."
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _quantile_values() -> dict[str, Decimal]:
    start = Decimal("90")
    return {
        column: start + Decimal(int(column[1:])) / Decimal("10")
        for column in WIN_INTERVAL_QUANTILE_COLUMNS
    }


@pytest.fixture
def copilot_client(isolated_db):
    user = CustomUser(
        username="copilot-n5b",
        password=make_password("pw-n5b-1234"),
        email="copilot-n5b@example.com",
        nickname="인쇄 일치",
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


def _seed_attachment(db: Any, *, text: str) -> BidAttachmentFile:
    stored = BidAttachmentFile(
        bid_ntce_no=NOTICE_NO,
        bid_ntce_ord="000",
        seq=1,
        file_name="공고문.pdf",
        ext="pdf",
        size=1024,
        sha256="b" * 64,
        status=ATTACHMENT_STATUS_STORED,
        stored_path=f"data/attachments/{NOTICE_NO}/000/1.pdf",
        fetched_at=utcnow(),
    )
    db.add(stored)
    db.flush()
    db.add(
        BidAttachmentText(
            file_id=stored.id,
            page_or_para=3,
            text=text,
            extractor="pdfplumber",
            extracted_at=utcnow(),
        )
    )
    db.commit()
    return stored


def _analyze(db: Any) -> list[Any]:
    module = importlib.import_module("src.app.services.copilot.risk_findings")
    findings = module.analyze_notice(
        db,
        bid_ntce_no=NOTICE_NO,
        bid_ntce_ord="000",
        contract_kind="service",
        contract_scope="local",
        now=datetime(2026, 12, 4, 10, 0, 0),
    )
    db.commit()
    return findings


# --------------------------------------------------------------------------- #
# 1. 인쇄·PDF 상태 라벨과 01 카드 항목이 웹과 같다
# --------------------------------------------------------------------------- #


def test_print_items_match_web_cards(copilot_client, isolated_db, monkeypatch) -> None:
    from src.app.services.copilot import cards as cards_module

    monkeypatch.setattr(
        cards_module,
        "request_collection",
        lambda *args, **kwargs: "queued",
        raising=False,
    )
    bid = _seed_notice(isolated_db)
    _seed_interval(isolated_db)

    web_cards = copilot_client.get(f"/api/v1/copilot/notices/{NOTICE_NO}/cards?ord=000").json()
    qualification = next(card for card in web_cards["cards"] if card["card"] == "qualification")

    body = copilot_client.get(f"/bids/{bid.id}/strategy/print").text
    labels = {
        "ok": "충족",
        "warn": "주의",
        "fail": "불충족",
        "unknown": "확인 필요",
        "pending": "준비 중",
    }

    assert any(item["key"] == "performance" for item in qualification["items"])
    for item in qualification["items"]:
        label = labels.get(str(item["status"]), str(item["status"]))
        assert f"[{label}]" in body
        assert str(item["text"]) in body
    assert "신고 실적 0건(최근 3년)" in body


def test_pdf_status_labels_match_web_labels() -> None:
    from src.app.services.copilot import pdf_report

    assert pdf_report.STATUS_LABELS.get("unknown") == "확인 필요"
    assert pdf_report.STATUS_LABELS.get("pending") == "준비 중"
    assert pdf_report.STATUS_LABELS.get("warn") == "주의"
    assert pdf_report.STATUS_LABELS.get("fail") == "불충족"
    assert pdf_report.STATUS_LABELS.get("collecting") == "원문 수집 중"
    assert pdf_report.STATUS_LABELS.get("unavailable") == "원문 없음"


# --------------------------------------------------------------------------- #
# 2. 02 카드 ready 뒤 요약 리스크 줄과 웹 요약 재요청
# --------------------------------------------------------------------------- #


def test_summary_risk_line_follows_ready_risk_card(copilot_client, isolated_db) -> None:
    _seed_notice(isolated_db)
    _seed_attachment(isolated_db, text=UNILATERAL_TEXT)
    _analyze(isolated_db)

    cards = copilot_client.get(f"/api/v1/copilot/notices/{NOTICE_NO}/cards?ord=000").json()
    risk = next(card for card in cards["cards"] if card["card"] == "risk")
    assert risk["status"] == "ready"
    assert risk["verdict"]["label"] == "통상 기준 이내"

    summary = copilot_client.get(f"/api/v1/copilot/notices/{NOTICE_NO}/summary?ord=000").json()

    assert summary["lines"][1]["text"] == "통상 기준 이내 · 발견 1건"
    assert "준비 중" not in summary["lines"][1]["text"]


def test_strategy_script_refreshes_summary_after_polling() -> None:
    script = (PROJECT_ROOT / "src/app/static/js/copilot-strategy.js").read_text(encoding="utf-8")

    assert "function refreshSummary" in script
    assert script.count("noticePath('summary')") >= 2
