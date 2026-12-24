"""코파일럿 크레딧 차감 연결·화면 시험.

설계 정본: `docs/design/copilot_credit_plan_20261203.md` 3.3~3.7, 7.2, 8.2.

인쇄·PDF 리포트가 이용권 한도를 먼저 쓰고, 한도가 없으면 크레딧 1행만 차감하는지,
둘 다 부족할 때 보유·필요 크레딧을 안내하는지, 마이페이지가 잔액과 최근 10건을
보여 주는지 고정합니다. SQLite 인메모리 DB 만 쓰고 운영 DB·MySQL·Redis·Docker
에 붙지 않습니다. 새 심볼(`preview`)은 시험 함수 안에서 getattr 로 확인합니다.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from src.app.core.config import settings
from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.copilot import BillingCreditLedger, CopilotPlan, CopilotUsageLedger
from src.app.services.bid_preferences import save_bid_preferences
from src.app.services.copilot import credits, features
from tests.test_copilot_print_20261201 import (
    USER_LICENSE,
    USER_REGION,
    _print_path,
    _seed_interval,
    _seed_notice,
)

# 2026-12-03 03:00 UTC = KST 2026-12-03 12:00
NOW = datetime(2026, 12, 3, 3, 0, 0)
# 2026-11-30 15:00 UTC = KST 2026-12-01 00:00 (12월 시작)
DEC_PERIOD_START = datetime(2026, 11, 30, 15, 0, 0)

NOTICE_NO = "R26BK00000001"
QUOTA_TEXT = "이번 달 심층 리포트 사용량을 모두 사용했습니다"


@pytest.fixture(autouse=True)
def _freeze_copilot_credit_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """운영 기본 시계를 NOW 로 고정해 달력 월 경계에 시험이 좌우되지 않게 합니다."""
    from src.app.services.copilot import credits, entitlements

    monkeypatch.setattr(entitlements, "utcnow", lambda: NOW)
    monkeypatch.setattr(credits, "utcnow", lambda: NOW)


def _pdf_path(pk: int) -> str:
    return f"/bids/{pk}/report.pdf"


@pytest.fixture
def credit_client(isolated_db):
    """인쇄·PDF 픽스처와 같은 조건(관심 업종·지역 등록)의 로그인 클라이언트."""
    user = CustomUser(
        username="copilot-c2-credit",
        password=make_password("pw-c2-1234"),
        email="copilot-c2@example.com",
        nickname="크레딧 검증",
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


def _enable_credits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "COPILOT_CREDITS_ENABLED", True)


def _set_deep_report_paid(monkeypatch: pytest.MonkeyPatch) -> None:
    """시험 중에만 9.3 등록표의 deep_report 를 paid 로 바꿉니다."""
    monkeypatch.setitem(
        features.FEATURES,
        "deep_report",
        dataclasses.replace(features.FEATURES["deep_report"], tier_now=features.TIER_PAID),
    )


def _seed_free_plan(db: Any, *, quota: int) -> None:
    db.add(CopilotPlan(code="free", monthly_quota=quota, features={}, active=True))
    db.commit()


def _seed_usage(
    db: Any,
    *,
    user_id: int = 1,
    period_start: datetime = DEC_PERIOD_START,
    bid_ntce_no: str = "R26BK09999999",
    units: int = 1,
) -> None:
    db.add(
        CopilotUsageLedger(
            user_id=user_id,
            period_start=period_start,
            bid_ntce_no=bid_ntce_no,
            bid_ntce_ord="000",
            feature="deep_report",
            units=units,
        )
    )
    db.commit()


def _grant(db: Any, *, amount: int, key: str, memo: str, now: datetime = NOW) -> None:
    result = credits.grant(
        db,
        user_id=1,
        amount=amount,
        idempotency_key=key,
        memo=memo,
        now=now,
    )
    assert result.ok


def _credit_rows(db: Any, kind: str | None = None) -> list[BillingCreditLedger]:
    stmt = select(BillingCreditLedger).order_by(BillingCreditLedger.id)
    if kind is not None:
        stmt = stmt.where(BillingCreditLedger.kind == kind)
    return list(db.scalars(stmt))


def _usage_count(db: Any) -> int:
    return int(db.scalar(select(func.count()).select_from(CopilotUsageLedger)) or 0)


def _patch_pdf(monkeypatch: pytest.MonkeyPatch) -> None:
    """실제 글꼴·PDF 생성 없이 라우트 분기만 확인합니다."""
    monkeypatch.setattr("src.app.api.ui.resolve_font_path", lambda _path: "/tmp/test-font.ttf")
    monkeypatch.setattr(
        "src.app.api.ui.render_notice_report_pdf",
        lambda *_args, **_kwargs: b"%PDF-1.4 credit-wiring-test",
        raising=False,
    )


def test_quota_still_first(credit_client, isolated_db, monkeypatch) -> None:
    """이용권 한도가 남아 있으면 크레딧 행이 생기지 않는다."""
    from src.app.services.copilot import entitlements

    _enable_credits(monkeypatch)
    _set_deep_report_paid(monkeypatch)
    _seed_free_plan(isolated_db, quota=2)
    bid = _seed_notice(isolated_db)
    _seed_interval(isolated_db)

    preview = getattr(entitlements, "preview", None)
    assert preview is not None
    decision = preview(
        isolated_db,
        user_id=1,
        feature="deep_report",
        bid_ntce_no=bid.bid_ntce_no,
        bid_ntce_ord=bid.bid_ntce_ord,
    )
    assert decision.allowed is True
    assert decision.source == "quota"

    response = credit_client.get(_print_path(bid.id))

    assert response.status_code == 200
    assert "3줄 요약" in response.text
    assert _usage_count(isolated_db) == 1
    assert _credit_rows(isolated_db) == []


def test_credit_used_after_quota(credit_client, isolated_db, monkeypatch) -> None:
    """이용권이 0/1 이고 크레딧이 2개면 성공하고 크레딧 1행만 생긴다."""
    _enable_credits(monkeypatch)
    _set_deep_report_paid(monkeypatch)
    _seed_free_plan(isolated_db, quota=1)
    _seed_usage(isolated_db, units=1)
    _grant(isolated_db, amount=2, key="grant:c2-quota", memo="시험 지급")
    bid = _seed_notice(isolated_db)
    _seed_interval(isolated_db)

    response = credit_client.get(_print_path(bid.id))

    assert response.status_code == 200
    assert "3줄 요약" in response.text
    spend_rows = _credit_rows(isolated_db, kind="spend")
    assert len(spend_rows) == 1
    assert spend_rows[0].delta == -1
    assert spend_rows[0].feature == "deep_report"
    assert spend_rows[0].bid_ntce_no == bid.bid_ntce_no
    assert credits.balance(isolated_db, 1) == 1
    assert _usage_count(isolated_db) == 1


def test_print_blocked_shows_credit_balance(credit_client, isolated_db, monkeypatch) -> None:
    """이용권과 크레딧이 모두 부족하면 보유·필요 수량과 마이페이지 링크를 보여 준다."""
    _enable_credits(monkeypatch)
    _set_deep_report_paid(monkeypatch)
    _seed_free_plan(isolated_db, quota=1)
    _seed_usage(isolated_db, units=1)
    bid = _seed_notice(isolated_db)
    _seed_interval(isolated_db)

    response = credit_client.get(_print_path(bid.id))
    body = response.text

    assert response.status_code == 403
    assert "text/html" in response.headers["content-type"]
    assert QUOTA_TEXT in body
    assert "1 / 1" in body
    assert "보유 크레딧은 0개" in body
    assert "1개가 필요합니다" in body
    assert "관리자에게 지급을 요청" in body
    assert _credit_rows(isolated_db) == []
    assert _usage_count(isolated_db) == 1


def test_pdf_blocked_returns_403_with_credit(credit_client, isolated_db, monkeypatch) -> None:
    """PDF 403 문구에 보유·필요 크레딧과 관리자 지급 요청 안내를 넣는다."""
    _enable_credits(monkeypatch)
    _set_deep_report_paid(monkeypatch)
    _seed_free_plan(isolated_db, quota=1)
    _seed_usage(isolated_db, units=1)
    _patch_pdf(monkeypatch)
    bid = _seed_notice(isolated_db)
    _seed_interval(isolated_db)

    response = credit_client.get(_pdf_path(bid.id))
    detail = response.json()["detail"]

    assert response.status_code == 403
    assert "이번 달 심층 리포트 사용량을 모두 사용했습니다" in detail
    assert "보유 크레딧은 0개" in detail
    assert "1개가 필요합니다" in detail
    assert "관리자에게 지급을 요청" in detail
    assert _credit_rows(isolated_db) == []


def test_print_and_pdf_charge_once(credit_client, isolated_db, monkeypatch) -> None:
    """같은 공고의 인쇄와 PDF 는 크레딧 차감 1행을 공유한다."""
    _enable_credits(monkeypatch)
    _set_deep_report_paid(monkeypatch)
    _seed_free_plan(isolated_db, quota=0)
    _grant(isolated_db, amount=3, key="grant:c2-shared", memo="시험 지급")
    _patch_pdf(monkeypatch)
    bid = _seed_notice(isolated_db)
    _seed_interval(isolated_db)

    printed = credit_client.get(_print_path(bid.id))
    downloaded = credit_client.get(_pdf_path(bid.id))

    assert printed.status_code == 200
    assert "3줄 요약" in printed.text
    assert downloaded.status_code == 200
    assert downloaded.content.startswith(b"%PDF-")
    spend_rows = _credit_rows(isolated_db, kind="spend")
    assert len(spend_rows) == 1
    assert credits.balance(isolated_db, 1) == 2
    assert _usage_count(isolated_db) == 0


def test_generation_failure_leaves_no_charge(credit_client, isolated_db, monkeypatch) -> None:
    """보고서 렌더가 예외로 끝나면 크레딧 차감 행이 0건이다."""
    _enable_credits(monkeypatch)
    _set_deep_report_paid(monkeypatch)
    _seed_free_plan(isolated_db, quota=0)
    _grant(isolated_db, amount=3, key="grant:c2-failure", memo="시험 지급")
    bid = _seed_notice(isolated_db)
    _seed_interval(isolated_db)

    def _explode(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("카드 조립 실패")

    monkeypatch.setattr("src.app.api.ui.build_notice_report_facts", _explode, raising=False)

    with pytest.raises(RuntimeError):
        credit_client.get(_print_path(bid.id))

    assert _credit_rows(isolated_db, kind="spend") == []
    assert credits.balance(isolated_db, 1) == 3


def test_mypage_shows_credit_history(credit_client, isolated_db, monkeypatch) -> None:
    """마이페이지는 보유 크레딧과 최근 10건 내역을 보여 준다."""
    _enable_credits(monkeypatch)
    _seed_free_plan(isolated_db, quota=5)
    for index in range(11):
        _grant(
            isolated_db,
            amount=1,
            key=f"grant:c2-history-{index}",
            memo=f"지급 사유 {index}",
            now=datetime(2026, 12, 3, 3, index, 0),
        )
    isolated_db.add(
        CopilotUsageLedger(
            user_id=1,
            period_start=DEC_PERIOD_START,
            bid_ntce_no=NOTICE_NO,
            bid_ntce_ord="000",
            feature="deep_report",
            units=1,
        )
    )
    isolated_db.commit()
    credits.spend(
        isolated_db,
        user_id=1,
        feature="deep_report",
        bid_ntce_no=NOTICE_NO,
        bid_ntce_ord="000",
        now=datetime(2026, 12, 3, 4, 0, 0),
    )

    response = credit_client.get("/accounts/mypage/")
    body = response.text

    assert response.status_code == 200
    assert "보유 크레딧 10개" in body
    assert "지급 사유 10" in body
    assert "지급 사유 1" in body
    assert "지급 사유 0" not in body
    assert f"{NOTICE_NO}-000" in body
    assert "-1" in body
