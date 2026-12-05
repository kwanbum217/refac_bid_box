"""마이페이지 'AI 입찰 코파일럿 이용량' 카드의 무료 tier 표시 시험.

정본: .orca/capsules/task_18e8c63a25bb/capsule.yaml.
 - deep_report 가 무료 tier 이면 열람 횟수와 무료 안내만 보이고 '0 / 0' 과
   퍼센트·막대는 숨긴다.
 - deep_report 가 유료 tier 로 바뀌면 기존 used / quota 표기와 막대를 그대로
   보인다.
"""

from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.copilot import CopilotPlan, CopilotUsageLedger
from src.app.services.copilot import features

MYPAGE_URL = "/accounts/mypage/"


def _create_user(db) -> CustomUser:
    user = CustomUser(
        username="mypage_usage_free",
        password=make_password("pw-test-1234"),
        email="mypage_usage_free@example.com",
        nickname="이용량 검증",
        is_active=True,
        is_staff=False,
        is_superuser=False,
        date_joined=utcnow(),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _auth_client(user: CustomUser) -> TestClient:
    token = create_session(user.id, user.username)
    return TestClient(app, cookies={SESSION_COOKIE_NAME: token})


def _set_deep_report_paid(monkeypatch: pytest.MonkeyPatch) -> None:
    """시험 중에만 등록표의 deep_report 를 paid 로 바꿉니다."""
    monkeypatch.setitem(
        features.FEATURES,
        "deep_report",
        dataclasses.replace(features.FEATURES["deep_report"], tier_now=features.TIER_PAID),
    )


def _seed_usage(db, *, user_id: int, units: int) -> None:
    from src.app.services.copilot.entitlements import usage_period_start

    db.add(CopilotPlan(code="free", monthly_quota=5, features={}, active=True))
    db.add(
        CopilotUsageLedger(
            user_id=user_id,
            period_start=usage_period_start(utcnow()),
            bid_ntce_no="R26BK09999999",
            bid_ntce_ord="000",
            feature="deep_report",
            units=units,
        )
    )
    db.commit()


def test_free_tier_shows_view_count_without_quota(client, isolated_db):
    """무료 tier 는 열람 횟수와 무료 안내만 보이고 0 / 0 막대를 숨긴다."""
    user = _create_user(isolated_db)

    body = _auth_client(user).get(MYPAGE_URL).text

    assert "이번 달 심층 리포트 열람 0회" in body
    assert "지금은 무료로 제공되어 이용 한도가 없습니다" in body
    assert "이번 달 심층 리포트 사용량" not in body
    assert "0 / 0" not in body
    assert 'style="width:' not in body


def test_paid_tier_restores_used_and_quota_meter(client, isolated_db, monkeypatch):
    """유료 tier 로 바뀌면 기존 used / quota 표기와 막대가 다시 보인다."""
    _set_deep_report_paid(monkeypatch)
    user = _create_user(isolated_db)
    _seed_usage(isolated_db, user_id=user.id, units=2)

    body = _auth_client(user).get(MYPAGE_URL).text

    assert "이번 달 심층 리포트 사용량" in body
    assert "2 / 5" in body
    assert "40%" in body
    assert 'style="width: 40%"' in body
    assert "지금은 무료로 제공되어 이용 한도가 없습니다" not in body
