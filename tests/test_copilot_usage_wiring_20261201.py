"""AI 입찰 코파일럿 2단계 이용량 화면 연결 시험.

설계 정본: `docs/design/ai_bid_copilot_stages_design_20261130.md` 6.2·6.4·9.3.

인쇄용 리포트가 `deep_report` 이용량을 차감하고 한도 초과 시 안내로 대체하는지,
마이페이지가 이번 달 사용량 막대를 보여 주는지, `monthly_usage` 가 KST 달력 월
경계를 따르는지 고정합니다. SQLite 인메모리 DB 만 쓰고 운영 DB·Redis·Docker 에
붙지 않습니다. 새 심볼(`monthly_usage`)은 시험 함수 안에서 import 합니다.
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
from src.app.models.copilot import CopilotPlan, CopilotUsageLedger
from src.app.services.bid_preferences import save_bid_preferences
from src.app.services.copilot import features
from tests.test_copilot_print_20261201 import (
    USER_LICENSE,
    USER_REGION,
    _print_path,
    _seed_interval,
    _seed_notice,
)

# 2026-12-01 03:00 UTC = KST 2026-12-01 12:00
NOW = datetime(2026, 12, 1, 3, 0, 0)
# 2026-11-30 15:00 UTC = KST 2026-12-01 00:00 (12월 시작)
DEC_PERIOD_START = datetime(2026, 11, 30, 15, 0, 0)
# 2026-10-31 15:00 UTC = KST 2026-11-01 00:00 (11월 시작)
NOV_PERIOD_START = datetime(2026, 10, 31, 15, 0, 0)

QUOTA_TEXT = "이번 달 심층 리포트 사용량을 모두 사용했습니다"


@pytest.fixture(autouse=True)
def _freeze_copilot_usage_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """운영 기본 시계를 NOW 로 고정해 달력 월 경계에 시험이 좌우되지 않게 합니다."""
    from src.app.services.copilot import entitlements

    monkeypatch.setattr(entitlements, "utcnow", lambda: NOW)


@pytest.fixture
def usage_client(isolated_db):
    """인쇄 리포트 픽스처와 같은 조건(관심 업종·지역 등록)의 로그인 클라이언트."""
    user = CustomUser(
        username="copilot-g1-usage",
        password=make_password("pw-g1-1234"),
        email="copilot-g1@example.com",
        nickname="이용량 검증",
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


def _seed_ledger(
    db: Any,
    *,
    user_id: int,
    period_start: datetime,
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


def _ledger_count(db: Any) -> int:
    return int(db.scalar(select(func.count()).select_from(CopilotUsageLedger)) or 0)


def test_print_report_free_feature_writes_no_ledger(usage_client, isolated_db) -> None:
    """2단계 무료 기간에는 인쇄 리포트를 열어도 원장에 쓰지 않는다."""
    bid = _seed_notice(isolated_db)
    _seed_interval(isolated_db)

    response = usage_client.get(_print_path(bid.id))

    assert response.status_code == 200
    assert "3줄 요약" in response.text
    assert QUOTA_TEXT not in response.text
    assert _ledger_count(isolated_db) == 0


def test_print_report_charges_paid_feature_once(usage_client, isolated_db, monkeypatch) -> None:
    """유료 전환 뒤 첫 열람은 1건 차감하고, 같은 공고 재열람은 차감하지 않는다."""
    _set_deep_report_paid(monkeypatch)
    _seed_free_plan(isolated_db, quota=3)
    bid = _seed_notice(isolated_db)
    _seed_interval(isolated_db)

    first = usage_client.get(_print_path(bid.id))
    second = usage_client.get(_print_path(bid.id))

    assert first.status_code == 200
    assert second.status_code == 200
    assert "3줄 요약" in second.text
    assert QUOTA_TEXT not in second.text
    assert _ledger_count(isolated_db) == 1


def test_print_report_replaces_body_when_quota_exceeded(
    usage_client, isolated_db, monkeypatch
) -> None:
    """한도를 다 쓴 회원은 보고서 본문 대신 403 과 이용량 안내를 받는다."""
    _set_deep_report_paid(monkeypatch)
    _seed_free_plan(isolated_db, quota=1)
    bid = _seed_notice(isolated_db)
    _seed_interval(isolated_db)
    _seed_ledger(isolated_db, user_id=1, period_start=DEC_PERIOD_START, units=1)

    response = usage_client.get(_print_path(bid.id))
    body = response.text

    assert response.status_code == 403
    assert "text/html" in response.headers["content-type"]
    assert QUOTA_TEXT in body
    assert "1 / 1" in body
    assert "3줄 요약" not in body
    assert _ledger_count(isolated_db) == 1


def test_mypage_shows_monthly_usage_bar(usage_client, isolated_db, monkeypatch) -> None:
    """마이페이지는 이번 달 심층 리포트 사용량 N / M 과 막대를 보여 준다."""
    _set_deep_report_paid(monkeypatch)
    _seed_free_plan(isolated_db, quota=5)
    _seed_ledger(isolated_db, user_id=1, period_start=DEC_PERIOD_START, units=2)

    response = usage_client.get("/accounts/mypage/")
    body = response.text

    assert response.status_code == 200
    assert "이번 달 심층 리포트 사용량 2 / 5" in body
    assert "width: 40%" in body


def test_print_blocked_shows_credit_balance_when_enabled(
    usage_client, isolated_db, monkeypatch
) -> None:
    """크레딧이 켜진 상태에서 둘 다 부족하면 안내에 보유·필요 수량을 함께 보여 준다."""
    monkeypatch.setattr(settings, "COPILOT_CREDITS_ENABLED", True)
    _set_deep_report_paid(monkeypatch)
    _seed_free_plan(isolated_db, quota=1)
    bid = _seed_notice(isolated_db)
    _seed_interval(isolated_db)
    _seed_ledger(isolated_db, user_id=1, period_start=DEC_PERIOD_START, units=1)

    response = usage_client.get(_print_path(bid.id))
    body = response.text

    assert response.status_code == 403
    assert "text/html" in response.headers["content-type"]
    assert QUOTA_TEXT in body
    assert "보유 크레딧은 0개" in body
    assert "1개가 필요합니다" in body


def test_monthly_usage_follows_kst_calendar_month(isolated_db) -> None:
    """monthly_usage 는 KST 달력 월의 원장 합과 현재 이용권 한도를 돌려준다."""
    from src.app.services.copilot.entitlements import monthly_usage

    _seed_free_plan(isolated_db, quota=5)
    _seed_ledger(
        isolated_db,
        user_id=1,
        period_start=NOV_PERIOD_START,
        bid_ntce_no="R26BK08888888",
        units=2,
    )
    _seed_ledger(
        isolated_db,
        user_id=1,
        period_start=DEC_PERIOD_START,
        bid_ntce_no="R26BK07777777",
        units=1,
    )

    assert monthly_usage(isolated_db, 1, now=NOW) == (1, 5)
    assert monthly_usage(isolated_db, 1, now=datetime(2026, 11, 15, 3, 0, 0)) == (2, 5)
