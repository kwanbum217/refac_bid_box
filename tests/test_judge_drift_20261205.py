"""판정 엔진 주간 드리프트 감시 시험."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

# Python 3.12+ 에서 기본 datetime adapter 가 deprecated 되었으므로
# ISO 8601 문자열로 변환하는 adapter 를 등록합니다.
sqlite3.register_adapter(datetime, lambda dt: dt.isoformat())

FIRST_WEEK_START = datetime(2026, 10, 6, 0, 0)
WEEK = timedelta(days=7)


def _make_session_factory(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'judge-drift.db'}")
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TABLE notice_method_reclassifications (
                    id INTEGER PRIMARY KEY,
                    rule_version VARCHAR(64) NOT NULL,
                    verdict VARCHAR(32) NOT NULL,
                    rule_key VARCHAR(128),
                    judged_at DATETIME NOT NULL
                )
                """
            )
        )
        connection.execute(
            text(
                """
                CREATE TABLE bid_risk_findings (
                    id INTEGER PRIMARY KEY,
                    rule_version VARCHAR(64) NOT NULL,
                    clause VARCHAR(255) NOT NULL,
                    level VARCHAR(32) NOT NULL,
                    created_at DATETIME NOT NULL
                )
                """
            )
        )
    return sessionmaker(bind=engine, expire_on_commit=False)


def _seed_week(
    session: Any,
    week_start: datetime,
    *,
    eligibility_shift: bool = False,
    risk_shift: bool = False,
    small_shift: bool = False,
    sample_size: int = 100,
) -> None:
    from src.app.services import method_reclass_rules
    from src.app.services.copilot import risk_scan

    judged_at = week_start + timedelta(days=3, hours=12)
    if small_shift:
        verdict_counts = {"qualification": 60, "not_qualification": 25, "undetermined": 15}
    elif eligibility_shift:
        verdict_counts = {"qualification": 10, "not_qualification": 30, "undetermined": 60}
    else:
        verdict_counts = {"qualification": 60, "not_qualification": 30, "undetermined": 10}
    rule_key = "shifted-rule" if eligibility_shift else "stable-rule"
    for verdict, count in verdict_counts.items():
        for _ in range(count):
            session.execute(
                text(
                    """
                    INSERT INTO notice_method_reclassifications
                        (rule_version, verdict, rule_key, judged_at)
                    VALUES (:rule_version, :verdict, :rule_key, :judged_at)
                    """
                ),
                {
                    "rule_version": method_reclass_rules.RULE_VERSION,
                    "verdict": verdict,
                    "rule_key": rule_key,
                    "judged_at": judged_at,
                },
            )

    created_at = week_start + timedelta(days=4)
    if small_shift:
        risk_counts = {"info": 89, "caution": 11}
    elif risk_shift:
        risk_counts = {"info": 60, "caution": 40}
    else:
        risk_counts = {"info": 90, "caution": 10}
    for level, count in risk_counts.items():
        for _ in range(count):
            session.execute(
                text(
                    """
                    INSERT INTO bid_risk_findings
                        (rule_version, clause, level, created_at)
                    VALUES (:rule_version, :clause, :level, :created_at)
                    """
                ),
                {
                    "rule_version": risk_scan.RULE_VERSION,
                    "clause": "Article 21",
                    "level": level,
                    "created_at": created_at,
                },
            )
    session.commit()


def _seed_eight_weeks(
    session: Any,
    *,
    shifted_weeks: set[int] | None = None,
    small_shift_weeks: set[int] | None = None,
) -> None:
    shifted_weeks = shifted_weeks or set()
    small_shift_weeks = small_shift_weeks or set()
    for index in range(8):
        _seed_week(
            session,
            FIRST_WEEK_START + WEEK * index,
            eligibility_shift=index in shifted_weeks,
            risk_shift=index in shifted_weeks,
            small_shift=index in small_shift_weeks,
        )


def _evaluation_end(evaluation_index: int) -> datetime:
    return FIRST_WEEK_START + WEEK * (evaluation_index + 5)


async def _run_scheduled(
    session_factory: Any,
    state_path: Path,
    evaluation_end: datetime,
    notifications: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    *,
    enabled: bool = True,
) -> dict[str, Any]:
    from src.tasks import scheduled_tasks

    claim = scheduled_tasks.ScheduleClaimResult(
        status=scheduled_tasks.ScheduleClaimStatus.ACQUIRED,
        key="bidbox:schedule:judge_drift_claim",
        owner="test",
        ttl=60,
        token="token",
        detail="test",
    )

    async def fake_notify(title: str, lines: list[str], level: str = "info") -> bool:
        notifications.append({"title": title, "lines": lines, "level": level})
        return True

    monkeypatch.setattr(scheduled_tasks, "SessionLocal", session_factory)
    monkeypatch.setattr(scheduled_tasks, "_acquire_judge_drift_claim", lambda: claim)
    monkeypatch.setattr(scheduled_tasks, "release_schedule_claim", lambda *args, **kwargs: True)
    monkeypatch.setattr(scheduled_tasks, "notify", fake_notify)
    monkeypatch.setattr(scheduled_tasks.settings, "JUDGE_DRIFT_MONITOR_ENABLED", enabled)
    monkeypatch.setattr(scheduled_tasks.settings, "JUDGE_DRIFT_STATE_PATH", state_path)
    monkeypatch.setattr(
        scheduled_tasks,
        "_judge_drift_window_end",
        lambda now: evaluation_end,
    )
    return await scheduled_tasks.judge_drift_monitor_task({})


def _state_windows(state_path: Path) -> dict[str, Any]:
    return json.loads(state_path.read_text(encoding="utf-8"))["windows"]


def test_stable_eight_week_distribution_never_notifies(tmp_path, monkeypatch):
    session_factory = _make_session_factory(tmp_path)
    with session_factory() as session:
        _seed_eight_weeks(session)

    notifications: list[dict[str, Any]] = []
    state_path = tmp_path / "state" / "windows.json"
    results = []
    for index in range(4):
        results.append(
            asyncio.run(
                _run_scheduled(
                    session_factory,
                    state_path,
                    _evaluation_end(index),
                    notifications,
                    monkeypatch,
                )
            )
        )

    assert [result["status"] for result in results] == [
        "DRIFT_PENDING",
        "STABLE",
        "STABLE",
        "STABLE",
    ]
    assert notifications == []
    assert len(_state_windows(state_path)) == 4


def test_null_rule_key_rows_are_excluded_from_eligibility_metrics(tmp_path):
    from src.app.services.judge.drift import run_judge_drift_monitor

    session_factory = _make_session_factory(tmp_path)
    with session_factory() as session:
        _seed_eight_weeks(session)
        session.execute(
            text(
                """
                INSERT INTO notice_method_reclassifications
                    (rule_version, verdict, rule_key, judged_at)
                VALUES ('r14-20261204', 'qualification', NULL, :judged_at)
                """
            ),
            {"judged_at": FIRST_WEEK_START + timedelta(days=3)},
        )
        session.commit()

        result = run_judge_drift_monitor(
            session,
            tmp_path / "state" / "windows.json",
            evaluation_end=_evaluation_end(0),
        )

    assert result["metrics"]["eligibility_verdict_psi"]["expected_count"] == 400
    assert result["metrics"]["eligibility_rule_key_psi"]["expected_count"] == 400


def test_two_consecutive_drift_windows_notify_only_on_second(tmp_path, monkeypatch):
    session_factory = _make_session_factory(tmp_path)
    with session_factory() as session:
        _seed_eight_weeks(session, shifted_weeks={6, 7})

    notifications: list[dict[str, Any]] = []
    state_path = tmp_path / "state" / "windows.json"
    first = asyncio.run(
        _run_scheduled(
            session_factory,
            state_path,
            _evaluation_end(2),
            notifications,
            monkeypatch,
        )
    )
    second = asyncio.run(
        _run_scheduled(
            session_factory,
            state_path,
            _evaluation_end(3),
            notifications,
            monkeypatch,
        )
    )

    assert first["status"] == "DRIFT_PENDING"
    assert second["status"] == "DRIFT_DETECTED"
    assert len(notifications) == 1
    assert notifications[0]["level"] == "warning"
    with session_factory() as session:
        assert session.scalar(text("SELECT COUNT(*) FROM notice_method_reclassifications")) == 800
        assert session.scalar(text("SELECT COUNT(*) FROM bid_risk_findings")) == 800


def test_one_drift_window_stays_pending_without_notification(tmp_path, monkeypatch):
    session_factory = _make_session_factory(tmp_path)
    with session_factory() as session:
        _seed_eight_weeks(session, small_shift_weeks={6})

    notifications: list[dict[str, Any]] = []
    state_path = tmp_path / "state" / "windows.json"
    first = asyncio.run(
        _run_scheduled(
            session_factory,
            state_path,
            _evaluation_end(2),
            notifications,
            monkeypatch,
        )
    )
    second = asyncio.run(
        _run_scheduled(
            session_factory,
            state_path,
            _evaluation_end(3),
            notifications,
            monkeypatch,
        )
    )

    assert first["status"] == "DRIFT_PENDING"
    assert second["status"] == "STABLE"
    assert notifications == []


def test_same_window_rerun_does_not_duplicate_record_or_notification(tmp_path, monkeypatch):
    session_factory = _make_session_factory(tmp_path)
    with session_factory() as session:
        _seed_eight_weeks(session, shifted_weeks={5, 6, 7})

    notifications: list[dict[str, Any]] = []
    state_path = tmp_path / "state" / "windows.json"
    asyncio.run(
        _run_scheduled(
            session_factory,
            state_path,
            _evaluation_end(2),
            notifications,
            monkeypatch,
        )
    )
    first = asyncio.run(
        _run_scheduled(
            session_factory,
            state_path,
            _evaluation_end(3),
            notifications,
            monkeypatch,
        )
    )
    window_count = len(_state_windows(state_path))
    second = asyncio.run(
        _run_scheduled(
            session_factory,
            state_path,
            _evaluation_end(3),
            notifications,
            monkeypatch,
        )
    )

    assert first["status"] == "DRIFT_DETECTED"
    assert second["status"] == "DRIFT_DETECTED"
    assert len(notifications) == 1
    assert len(_state_windows(state_path)) == window_count


def test_old_rule_version_and_insufficient_samples_are_excluded(tmp_path, monkeypatch):
    from src.app.services import method_reclass_rules
    from src.app.services.judge.drift import run_judge_drift_monitor

    session_factory = _make_session_factory(tmp_path)
    with session_factory() as session:
        for index in range(8):
            week_start = FIRST_WEEK_START + WEEK * index
            session.execute(
                text(
                    """
                    INSERT INTO notice_method_reclassifications
                        (rule_version, verdict, rule_key, judged_at)
                    VALUES ('old-rule', 'qualification', 'old-rule', :judged_at)
                    """
                ),
                {"judged_at": week_start + timedelta(days=3)},
            )
        session.commit()

        state_path = tmp_path / "state" / "windows.json"
        result = run_judge_drift_monitor(
            session,
            state_path,
            evaluation_end=_evaluation_end(0),
        )

    assert result["status"] == "INSUFFICIENT_DATA"
    assert result["metrics"]["eligibility_verdict_psi"]["status"] == "INSUFFICIENT_DATA"
    assert method_reclass_rules.RULE_VERSION != "old-rule"


def test_disabled_monitor_returns_skipped(tmp_path, monkeypatch):
    session_factory = _make_session_factory(tmp_path)
    notifications: list[dict[str, Any]] = []
    result = asyncio.run(
        _run_scheduled(
            session_factory,
            tmp_path / "state" / "windows.json",
            _evaluation_end(0),
            notifications,
            monkeypatch,
            enabled=False,
        )
    )

    assert result == {"status": "skipped", "reason": "disabled"}
    assert notifications == []
