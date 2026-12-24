"""연도 전환(2026-12-31~2027-02-28)에서 달력 월 경계와 특징 시각을 고정합니다.

운영 코드의 월별 이용량 초기화, 크레딧 월 창, 공고일 없는 특징의 요청 시각
기준 월·레짐이 네 날짜에서 같은 규칙으로 동작하는지 운영 시계만 바꿔 확인합니다.
시스템 시각은 바꾸지 않습니다.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pandas as pd
import pytest

CASES = (
    (
        datetime(2026, 12, 31, 3, 0, 0),
        datetime(2026, 11, 30, 15, 0, 0),
        datetime(2026, 10, 31, 15, 0, 0),
        datetime(2026, 12, 31, 15, 0, 0),
    ),
    (
        datetime(2027, 1, 1, 3, 0, 0),
        datetime(2026, 12, 31, 15, 0, 0),
        datetime(2026, 11, 30, 15, 0, 0),
        datetime(2027, 1, 31, 15, 0, 0),
    ),
    (
        datetime(2027, 1, 23, 3, 0, 0),
        datetime(2026, 12, 31, 15, 0, 0),
        datetime(2026, 11, 30, 15, 0, 0),
        datetime(2027, 1, 31, 15, 0, 0),
    ),
    (
        datetime(2027, 2, 28, 3, 0, 0),
        datetime(2027, 1, 31, 15, 0, 0),
        datetime(2026, 12, 31, 15, 0, 0),
        datetime(2027, 2, 28, 15, 0, 0),
    ),
)


def _seed_user(db: Any, moment: datetime, *, username: str) -> int:
    from src.app.core.security import make_password
    from src.app.models.accounts import CustomUser

    user = CustomUser(
        username=username,
        password=make_password("pw-january-1234"),
        email=f"{username}@example.com",
        nickname="연도전환 검증",
        is_active=True,
        is_staff=False,
        is_superuser=False,
        date_joined=moment,
    )
    db.add(user)
    db.commit()
    return int(user.id)


@pytest.mark.parametrize(("moment", "period_start", "previous_start", "next_month"), CASES)
def test_monthly_usage_follows_kst_calendar_month_at_year_rollover(
    isolated_db: Any,
    monkeypatch: pytest.MonkeyPatch,
    moment: datetime,
    period_start: datetime,
    previous_start: datetime,
    next_month: datetime,
) -> None:
    from src.app.models.copilot import CopilotPlan, CopilotUsageLedger
    from src.app.services.copilot import entitlements

    user_id = _seed_user(isolated_db, moment, username="january-usage")
    isolated_db.add(CopilotPlan(code="free", monthly_quota=5, features={}, active=True))
    for start, bid_notice_no, units in (
        (previous_start, "R26BK09990001", 2),
        (period_start, "R26BK09990002", 1),
    ):
        isolated_db.add(
            CopilotUsageLedger(
                user_id=user_id,
                period_start=start,
                bid_ntce_no=bid_notice_no,
                bid_ntce_ord="000",
                feature="deep_report",
                units=units,
            )
        )
    isolated_db.commit()

    monkeypatch.setattr(entitlements, "utcnow", lambda: moment)
    assert entitlements.monthly_usage(isolated_db, user_id) == (1, 5)
    assert entitlements.usage_period_start(moment) == period_start
    assert entitlements._next_month_start(moment) == next_month


@pytest.mark.parametrize(("moment", "period_start", "previous_start", "next_month"), CASES)
def test_credit_active_spend_window_rolls_at_kst_month_boundary(
    isolated_db: Any,
    monkeypatch: pytest.MonkeyPatch,
    moment: datetime,
    period_start: datetime,
    previous_start: datetime,
    next_month: datetime,
) -> None:
    from src.app.models.copilot import FEATURE_DEEP_REPORT
    from src.app.services.copilot import credits

    user_id = _seed_user(isolated_db, moment, username="january-credit")
    assert credits.period_bounds(moment) == (period_start, next_month)
    grant = credits.grant(
        isolated_db,
        user_id=user_id,
        amount=3,
        idempotency_key=f"january-grant-{moment:%Y%m%d%H%M}",
        memo="연도 전환 검증",
        now=moment,
    )
    assert grant.ok

    monkeypatch.setattr(credits, "utcnow", lambda: moment)
    result = credits.spend(
        isolated_db,
        user_id=user_id,
        feature=FEATURE_DEEP_REPORT,
        bid_ntce_no="R26BK09990003",
        bid_ntce_ord="000",
    )
    assert result.ok
    assert not result.duplicated
    entry = credits.active_spend(
        isolated_db,
        user_id=user_id,
        feature=FEATURE_DEEP_REPORT,
        bid_ntce_no="R26BK09990003",
        bid_ntce_ord="000",
    )
    assert entry is not None
    assert entry.created_at >= period_start
    assert entry.created_at < next_month
    assert (
        credits.active_spend(
            isolated_db,
            user_id=user_id,
            feature=FEATURE_DEEP_REPORT,
            bid_ntce_no="R26BK09990003",
            bid_ntce_ord="000",
            now=next_month,
        )
        is None
    )


@pytest.mark.parametrize(("moment", "period_start", "previous_start", "next_month"), CASES)
def test_feature_request_time_month_and_regime_are_fixed_by_clock(
    monkeypatch: pytest.MonkeyPatch,
    moment: datetime,
    period_start: datetime,
    previous_start: datetime,
    next_month: datetime,
) -> None:
    from src.ml import features as ml_features

    fixed = pd.Timestamp(moment)

    class _FrozenTimestamp(pd.Timestamp):
        @classmethod
        def now(cls, tz: Any = None):
            return cls(fixed)

    class _PdProxy:
        Timestamp = _FrozenTimestamp

        def __getattr__(self, name: str) -> Any:
            return getattr(pd, name)

    monkeypatch.setattr(ml_features, "pd", _PdProxy())
    base = {
        "presumed_price": 100000000,
        "base_price": 110000000,
        "category_code": "Thng",
    }
    requested = ml_features.build_default_feature_map(dict(base))
    assert requested["month"] == float(fixed.month)
    assert requested["is_post_regime_shift"] == 1.0

    dated = ml_features.build_default_feature_map({**base, "bid_ntce_dt": "2024-01-02T10:00:00"})
    assert dated["month"] == 1.0
    assert dated["is_post_regime_shift"] == 0.0
