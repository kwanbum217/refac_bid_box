"""AI 입찰 코파일럿 9.3 기능 등록표와 6.2 이용권·사용량 원장 시험.

설계 정본: `docs/design/ai_bid_copilot_stages_design_20261130.md` 6.2·9.3.

새 모듈은 각 시험 안에서 `find_spec` 으로 찾고, 없으면 단언 실패로 끝냅니다.
그래야 기준 코드에서 수집 오류가 아니라 시험 실패로 드러납니다.

SQLite 임시 DB 만 씁니다. 운영 DB·Redis·Docker 에 붙지 않습니다.
"""

from __future__ import annotations

import dataclasses
import importlib
import importlib.util
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import create_engine, event, func, insert, select
from sqlalchemy.orm import Session, sessionmaker

from src.app.core.db import Base

# 2026-12-01 03:00 UTC = KST 2026-12-01 12:00
NOW = datetime(2026, 12, 1, 3, 0, 0)

NOTICE_A = "R26BK01000001"
NOTICE_B = "R26BK01000002"


def _load_module(dotted: str) -> Any:
    try:
        spec = importlib.util.find_spec(dotted)
    except ModuleNotFoundError:
        spec = None
    assert spec is not None, f"{dotted} 모듈이 없습니다."
    return importlib.import_module(dotted)


def _load_features() -> Any:
    return _load_module("src.app.services.copilot.features")


def _load_entitlements() -> Any:
    return _load_module("src.app.services.copilot.entitlements")


def _load_grant_script() -> Any:
    return _load_module("scripts.copilot_grant_entitlement")


def _seed_plan(session: Any, *, code: str, quota: int, active: bool = True) -> Any:
    from src.app.models.copilot import CopilotPlan

    row = CopilotPlan(code=code, monthly_quota=quota, features={}, active=active)
    session.add(row)
    session.commit()
    return row


def _count(session: Any, model: Any) -> int:
    return int(session.scalar(select(func.count()).select_from(model)) or 0)


def _enable_paid_deep_report(monkeypatch: pytest.MonkeyPatch) -> Any:
    """시험 중에만 9.3 등록표의 deep_report 를 paid 로 바꿉니다."""
    features = _load_features()
    monkeypatch.setitem(
        features.FEATURES,
        "deep_report",
        dataclasses.replace(features.FEATURES["deep_report"], tier_now=features.TIER_PAID),
    )
    return features


# ----------------------------------------------------------------------
# 9.3 기능 등록표
# ----------------------------------------------------------------------


def test_feature_table_matches_design_9_3() -> None:
    features = _load_features()

    actual = [
        (spec.key, spec.stage, spec.tier_now, spec.tier_stage4, spec.units)
        for spec in features.FEATURES.values()
    ]
    assert actual == [
        ("summary", 1, "free", "free", 1),
        ("chips", 1, "free", "free", 1),
        ("card_qualification", 1, "free", "free", 1),
        ("card_market", 1, "free", "summary_free_detail_paid", 1),
        ("card_risk", 3, "free", "paid", 1),
        ("deep_report", 2, "free", "paid", 1),
    ]
    assert features.get_feature("deep_report") is features.FEATURES["deep_report"]
    with pytest.raises(KeyError):
        features.get_feature("unknown_feature")


# ----------------------------------------------------------------------
# 6.2 무료 기능·유료 기능 차감
# ----------------------------------------------------------------------


def test_free_feature_never_writes_ledger(isolated_db: Any) -> None:
    entitlements = _load_entitlements()
    from src.app.models.copilot import CopilotUsageLedger

    result = entitlements.consume(
        isolated_db,
        user_id=1,
        feature="card_qualification",
        bid_ntce_no=NOTICE_A,
        bid_ntce_ord="000",
        now=NOW,
    )

    assert result.allowed is True
    assert result.charged is False
    assert result.reason == "free"
    assert result.used == 0
    assert result.quota == 0
    assert _count(isolated_db, CopilotUsageLedger) == 0


def test_paid_feature_charges_first_view_only(
    isolated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    entitlements = _load_entitlements()
    _enable_paid_deep_report(monkeypatch)
    from src.app.models.copilot import CopilotUsageLedger

    _seed_plan(isolated_db, code="free", quota=10)

    first = entitlements.consume(
        isolated_db,
        user_id=1,
        feature="deep_report",
        bid_ntce_no=NOTICE_A,
        bid_ntce_ord="000",
        now=NOW,
    )
    assert first.allowed is True
    assert first.charged is True
    assert first.used == 1
    assert first.quota == 10
    assert first.reason == "charged"

    again = entitlements.consume(
        isolated_db,
        user_id=1,
        feature="deep_report",
        bid_ntce_no=NOTICE_A,
        bid_ntce_ord="000",
        now=NOW,
    )
    assert again.allowed is True
    assert again.charged is False
    assert again.used == 1
    assert again.reason == "already_charged"

    other_notice = entitlements.consume(
        isolated_db,
        user_id=1,
        feature="deep_report",
        bid_ntce_no=NOTICE_B,
        bid_ntce_ord="000",
        now=NOW,
    )
    assert other_notice.allowed is True
    assert other_notice.charged is True
    assert other_notice.used == 2
    assert other_notice.reason == "charged"

    rows = isolated_db.scalars(select(CopilotUsageLedger).order_by(CopilotUsageLedger.id)).all()
    assert [(row.bid_ntce_no, row.feature, row.units) for row in rows] == [
        (NOTICE_A, "deep_report", 1),
        (NOTICE_B, "deep_report", 1),
    ]


def test_usage_period_start_follows_kst_calendar_month() -> None:
    entitlements = _load_entitlements()

    # KST 2026-12-31 23:59 -> 2026-12 월
    assert entitlements.usage_period_start(datetime(2026, 12, 31, 14, 59, 59)) == datetime(
        2026, 11, 30, 15, 0, 0
    )
    # KST 2027-01-01 00:00 -> 2027-01 월
    assert entitlements.usage_period_start(datetime(2026, 12, 31, 15, 0, 0)) == datetime(
        2026, 12, 31, 15, 0, 0
    )
    # KST 2025-12-31 23:59 -> 2025-12 월
    assert entitlements.usage_period_start(datetime(2025, 12, 31, 14, 59, 59)) == datetime(
        2025, 11, 30, 15, 0, 0
    )
    # KST 2026-01-01 00:00 -> 2026-01 월
    assert entitlements.usage_period_start(datetime(2025, 12, 31, 15, 0, 0)) == datetime(
        2025, 12, 31, 15, 0, 0
    )


def test_quota_exceeded_rejects_without_ledger_row(
    isolated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    entitlements = _load_entitlements()
    _enable_paid_deep_report(monkeypatch)
    from src.app.models.copilot import CopilotUsageLedger

    _seed_plan(isolated_db, code="free", quota=1)

    first = entitlements.consume(
        isolated_db,
        user_id=1,
        feature="deep_report",
        bid_ntce_no=NOTICE_A,
        bid_ntce_ord="000",
        now=NOW,
    )
    assert first.charged is True

    blocked = entitlements.consume(
        isolated_db,
        user_id=1,
        feature="deep_report",
        bid_ntce_no=NOTICE_B,
        bid_ntce_ord="000",
        now=NOW,
    )
    assert blocked.allowed is False
    assert blocked.charged is False
    assert blocked.used == 1
    assert blocked.quota == 1
    assert blocked.reason == "quota_exceeded"
    assert _count(isolated_db, CopilotUsageLedger) == 1

    # 한도를 모두 써도 무료 기능은 계속 동작합니다.
    free = entitlements.consume(
        isolated_db,
        user_id=1,
        feature="summary",
        bid_ntce_no=NOTICE_B,
        bid_ntce_ord="000",
        now=NOW,
    )
    assert free.allowed is True
    assert free.charged is False
    assert free.reason == "free"
    assert free.used == 1


# ----------------------------------------------------------------------
# 6.2 이용권 기간·요금제
# ----------------------------------------------------------------------


def test_current_entitlement_period_boundaries(isolated_db: Any) -> None:
    entitlements = _load_entitlements()

    _seed_plan(isolated_db, code="free", quota=0)
    _seed_plan(isolated_db, code="light", quota=5)
    _seed_plan(isolated_db, code="pro", quota=20)

    light_start = NOW - timedelta(days=10)
    light_end = NOW + timedelta(days=10)
    pro_start = NOW - timedelta(days=1)
    pro_end = NOW + timedelta(days=1)
    entitlements.grant_entitlement(
        isolated_db,
        user_id=7,
        plan_code="light",
        period_start=light_start,
        period_end=light_end,
        note="시범 고객",
    )
    entitlements.grant_entitlement(
        isolated_db,
        user_id=7,
        plan_code="pro",
        period_start=pro_start,
        period_end=pro_end,
    )

    current = entitlements.current_entitlement(isolated_db, 7, now=NOW)
    assert current.plan_code == "pro"
    assert current.monthly_quota == 20
    assert current.granted_by == "admin"
    assert current.period_start == pro_start
    assert current.period_end == pro_end
    assert current.is_default is False

    # period_start 는 포함, period_end 는 제외합니다.
    assert entitlements.current_entitlement(isolated_db, 7, now=pro_start).plan_code == "pro"
    assert entitlements.current_entitlement(isolated_db, 7, now=pro_end).plan_code == "light"

    default = entitlements.current_entitlement(isolated_db, 7, now=light_end)
    assert default.plan_code == "free"
    assert default.monthly_quota == 0
    assert default.is_default is True

    # 다른 회원은 이용권이 없으므로 무료 기본값입니다.
    other_user = entitlements.current_entitlement(isolated_db, 8, now=NOW)
    assert other_user.plan_code == "free"
    assert other_user.is_default is True


def test_grant_rejects_unknown_or_inactive_plan_and_empty_period(isolated_db: Any) -> None:
    entitlements = _load_entitlements()
    from src.app.models.copilot import AccountCopilotEntitlement

    _seed_plan(isolated_db, code="light", quota=5)
    _seed_plan(isolated_db, code="pro", quota=20, active=False)

    with pytest.raises(ValueError):
        entitlements.grant_entitlement(
            isolated_db,
            user_id=7,
            plan_code="missing",
            period_start=NOW,
            period_end=NOW + timedelta(days=1),
        )
    with pytest.raises(ValueError):
        entitlements.grant_entitlement(
            isolated_db,
            user_id=7,
            plan_code="pro",
            period_start=NOW,
            period_end=NOW + timedelta(days=1),
        )
    with pytest.raises(ValueError):
        entitlements.grant_entitlement(
            isolated_db,
            user_id=7,
            plan_code="light",
            period_start=NOW,
            period_end=NOW,
        )
    with pytest.raises(ValueError):
        entitlements.grant_entitlement(
            isolated_db,
            user_id=7,
            plan_code="light",
            period_start=NOW,
            period_end=NOW - timedelta(days=1),
        )

    assert _count(isolated_db, AccountCopilotEntitlement) == 0


# ----------------------------------------------------------------------
# 6.2 동시 차감
# ----------------------------------------------------------------------


def test_concurrent_consumption_keeps_single_ledger_row(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """경쟁 세션이 먼저 INSERT 해도 원장은 1건이고 재차감하지 않습니다.

    SQLite 임시 파일에 연결 두 개(세션과 경쟁 INSERT)를 둡니다. 세션이
    존재 확인을 마친 뒤 flush 직전에 경쟁 세션이 같은 키를 커밋하면 유일
    제약 위반(IntegrityError)이 나고, 서비스는 롤백 후 이미 차감된 것으로
    봅니다.
    """
    entitlements = _load_entitlements()
    _enable_paid_deep_report(monkeypatch)
    from src.app.models.copilot import CopilotPlan, CopilotUsageLedger

    engine = create_engine(f"sqlite:///{tmp_path / 'copilot_ledger.db'}")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    seed = session_factory()
    seed.add(CopilotPlan(code="free", monthly_quota=10, features={}, active=True))
    seed.commit()
    seed.close()

    session = session_factory()
    fired = {"done": False}
    period_start = entitlements.usage_period_start(NOW)

    def rival_inserts_first(target_session: Session, flush_context: Any, instances: Any) -> None:
        if target_session is not session or fired["done"]:
            return
        fired["done"] = True
        with engine.begin() as connection:
            connection.execute(
                insert(CopilotUsageLedger).values(
                    user_id=1,
                    period_start=period_start,
                    bid_ntce_no=NOTICE_A,
                    bid_ntce_ord="000",
                    feature="deep_report",
                    units=1,
                    created_at=NOW,
                )
            )

    event.listen(Session, "before_flush", rival_inserts_first)
    try:
        result = entitlements.consume(
            session,
            user_id=1,
            feature="deep_report",
            bid_ntce_no=NOTICE_A,
            bid_ntce_ord="000",
            now=NOW,
        )
        ledger_count = int(
            session.scalar(select(func.count()).select_from(CopilotUsageLedger)) or 0
        )
    finally:
        event.remove(Session, "before_flush", rival_inserts_first)
        session.close()
        engine.dispose()

    assert fired["done"] is True
    assert result.allowed is True
    assert result.charged is False
    assert result.reason == "already_charged"
    assert result.used == 1
    assert ledger_count == 1


# ----------------------------------------------------------------------
# 관리자 수동 부여 스크립트
# ----------------------------------------------------------------------


def test_grant_script_dry_run_does_not_write_db(isolated_db: Any, capsys: Any) -> None:
    script = _load_grant_script()
    from src.app.models.copilot import AccountCopilotEntitlement

    rc = script.main(
        [
            "--user-id",
            "7",
            "--plan",
            "light",
            "--start",
            "2026-12-01",
            "--end",
            "2026-12-31",
            "--note",
            "시범 고객",
        ]
    )

    captured = capsys.readouterr()
    assert rc == 0
    assert "[dry-run]" in captured.out
    assert "user_id=7" in captured.out
    assert "plan=light" in captured.out
    assert "period_start=2026-11-30T15:00:00" in captured.out
    assert "period_end=2026-12-31T15:00:00" in captured.out
    assert "note=시범 고객" in captured.out
    assert _count(isolated_db, AccountCopilotEntitlement) == 0


def test_grant_script_execute_writes_entitlement(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    script = _load_grant_script()
    from src.app.models.copilot import AccountCopilotEntitlement, CopilotPlan

    engine = create_engine(f"sqlite:///{tmp_path / 'grant.db'}")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    seed = session_factory()
    seed.add(CopilotPlan(code="light", monthly_quota=5, features={}, active=True))
    seed.commit()
    seed.close()

    monkeypatch.setattr(script, "SessionLocal", session_factory)
    try:
        rc = script.main(
            [
                "--user-id",
                "7",
                "--plan",
                "light",
                "--start",
                "2026-12-01",
                "--end",
                "2026-12-31",
                "--note",
                "시범 고객",
                "--execute",
            ]
        )
        out = capsys.readouterr().out
        assert rc == 0
        assert "부여 완료" in out

        with session_factory() as check:
            row = check.scalars(select(AccountCopilotEntitlement)).one()
            assert row.user_id == 7
            assert row.plan_code == "light"
            assert row.granted_by == "admin"
            assert row.note == "시범 고객"
            assert row.period_start == datetime(2026, 11, 30, 15, 0, 0)
            assert row.period_end == datetime(2026, 12, 31, 15, 0, 0)
    finally:
        engine.dispose()
