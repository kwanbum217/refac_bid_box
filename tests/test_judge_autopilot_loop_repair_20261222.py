from __future__ import annotations

import json
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

sqlite3.register_adapter(datetime, lambda value: value.isoformat())

KST = timezone(timedelta(hours=9))


def _make_drift_session(tmp_path: Path):
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(f"sqlite:///{tmp_path / 'drift.db'}")
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TABLE notice_method_reclassifications (
                    id INTEGER PRIMARY KEY,
                    bid_ntce_no VARCHAR(50) NOT NULL,
                    bid_ntce_ord VARCHAR(10) NOT NULL,
                    category VARCHAR(20) NOT NULL,
                    verdict VARCHAR(32) NOT NULL,
                    rule_key VARCHAR(128),
                    rule_version VARCHAR(32) NOT NULL,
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
                    bid_ntce_no VARCHAR(50) NOT NULL,
                    bid_ntce_ord VARCHAR(10) NOT NULL,
                    clause VARCHAR(128) NOT NULL,
                    level VARCHAR(32) NOT NULL,
                    rule_version VARCHAR(32) NOT NULL,
                    created_at DATETIME NOT NULL
                )
                """
            )
        )
        connection.execute(
            text(
                """
                CREATE TABLE bid_announcements (
                    id INTEGER PRIMARY KEY,
                    bid_ntce_no VARCHAR(50) NOT NULL,
                    bid_ntce_ord VARCHAR(10) NOT NULL,
                    category VARCHAR(20) NOT NULL,
                    bid_ntce_dt DATETIME
                )
                """
            )
        )
    return sessionmaker(bind=engine, expire_on_commit=False)


def _seed_drift_week(
    session,
    *,
    prefix: str,
    announcement_dt: datetime,
    verdict_counts: dict[str, int],
    risk_counts: dict[str, int],
    judged_at: datetime,
    rule_version: str,
    risk_rule_version: str,
) -> None:
    from sqlalchemy import text

    index = 0
    for verdict, count in verdict_counts.items():
        for _ in range(count):
            index += 1
            notice_no = f"{prefix}-{index}"
            session.execute(
                text(
                    """
                    INSERT INTO bid_announcements
                        (bid_ntce_no, bid_ntce_ord, category, bid_ntce_dt)
                    VALUES (:bid_ntce_no, '000', 'Servc', :bid_ntce_dt)
                    """
                ),
                {"bid_ntce_no": notice_no, "bid_ntce_dt": announcement_dt},
            )
            session.execute(
                text(
                    """
                    INSERT INTO notice_method_reclassifications
                        (bid_ntce_no, bid_ntce_ord, category, verdict, rule_key,
                         rule_version, judged_at)
                    VALUES (:bid_ntce_no, '000', 'Servc', :verdict, 'rule-a',
                            :rule_version, :judged_at)
                    """
                ),
                {
                    "bid_ntce_no": notice_no,
                    "verdict": verdict,
                    "rule_version": rule_version,
                    "judged_at": judged_at,
                },
            )
    risk_index = 0
    for level, count in risk_counts.items():
        for _ in range(count):
            risk_index += 1
            notice_no = f"{prefix}-risk-{risk_index}"
            session.execute(
                text(
                    """
                    INSERT INTO bid_announcements
                        (bid_ntce_no, bid_ntce_ord, category, bid_ntce_dt)
                    VALUES (:bid_ntce_no, '000', 'Servc', :bid_ntce_dt)
                    """
                ),
                {"bid_ntce_no": notice_no, "bid_ntce_dt": announcement_dt},
            )
            session.execute(
                text(
                    """
                    INSERT INTO bid_risk_findings
                        (bid_ntce_no, bid_ntce_ord, clause, level,
                         rule_version, created_at)
                    VALUES (:bid_ntce_no, '000', 'Article 21', :level,
                            :rule_version, :created_at)
                    """
                ),
                {
                    "bid_ntce_no": notice_no,
                    "level": level,
                    "rule_version": risk_rule_version,
                    "created_at": judged_at,
                },
            )
    session.commit()


def test_drift_windows_use_announcement_time_and_same_rule_version(tmp_path: Path) -> None:
    from src.app.services import method_reclass_rules
    from src.app.services.copilot import risk_scan
    from src.app.services.judge.drift import run_judge_drift_monitor

    session_factory = _make_drift_session(tmp_path)
    evaluation_end = datetime(2026, 12, 15, 0, 0)
    baseline_dt = evaluation_end - timedelta(days=21)
    current_dt = evaluation_end - timedelta(days=3)
    judged_at = evaluation_end - timedelta(hours=1)
    verdict_counts = {"qualification": 70, "not_qualification": 30, "undetermined": 10}
    risk_counts = {"normal": 90, "high": 10}
    with session_factory() as session:
        for prefix, announcement_dt in (("base", baseline_dt), ("current", current_dt)):
            _seed_drift_week(
                session,
                prefix=prefix,
                announcement_dt=announcement_dt,
                verdict_counts=verdict_counts,
                risk_counts=risk_counts,
                judged_at=judged_at,
                rule_version=method_reclass_rules.RULE_VERSION,
                risk_rule_version=risk_scan.RULE_VERSION,
            )
            _seed_drift_week(
                session,
                prefix=f"{prefix}-old",
                announcement_dt=announcement_dt,
                verdict_counts={"qualification": 0, "not_qualification": 100, "undetermined": 0},
                risk_counts={"normal": 10, "high": 90},
                judged_at=judged_at,
                rule_version="r-old",
                risk_rule_version="r-old",
            )
    state_path = tmp_path / "drift_state.json"
    with session_factory() as session:
        record = run_judge_drift_monitor(
            session,
            state_path,
            evaluation_end=evaluation_end,
        )
    eligibility = record["metrics"]["eligibility_verdict_psi"]
    assert eligibility["expected_count"] == 110
    assert eligibility["actual_count"] == 110
    assert eligibility["status"] == "STABLE"
    risk = record["metrics"]["risk_clause_Article 21_high_caution_ratio"]
    assert risk["expected_count"] == 100
    assert risk["actual_count"] == 100
    assert risk["status"] == "STABLE"


def _autopilot(tmp_path: Path):
    from tests.test_judge_autopilot_20261205 import _autopilot as build_autopilot

    return build_autopilot(tmp_path)


def _schedule(autopilot) -> Path:
    return autopilot.paths["state"].parent / "schedule.json"


def _clear_notification_env(monkeypatch) -> None:
    for name in (
        "JUDGE_AUTOPILOT_WEBHOOK_URL",
        "MLOPS_WEBHOOK_URL",
        "JUDGE_AUTOPILOT_ORCA_NOTIFY",
        "ORCA_NOTIFY",
    ):
        monkeypatch.delenv(name, raising=False)


def test_transient_failure_retries_with_interval_and_continues(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot = _autopilot(tmp_path)
    autopilot.config["retry"] = {"max_retries": 2, "interval_seconds": 15}
    sleeps: list[float] = []
    autopilot._sleeper = sleeps.append
    autopilot.readiness_problems = lambda: []
    calls: list[int] = []

    def run():
        calls.append(1)
        if len(calls) == 1:
            return {
                "status": "failed",
                "current_stage": "collect",
                "stages": {
                    "collect": {
                        "status": "failed",
                        "reason": "명령이 5초 안에 끝나지 않았습니다",
                        "error_type": "TimeoutError",
                    }
                },
            }
        return {"status": "done"}

    autopilot.run = run
    code = run_if_due(autopilot, datetime(2026, 12, 9, 6, 0, tzinfo=KST))
    assert code == 0
    assert len(calls) == 2
    assert sleeps == [15.0]
    record = json.loads(_schedule(autopilot).read_text(encoding="utf-8"))
    assert record["result"] == "done"
    assert "failed_stage" not in record


def test_gate_rejection_is_not_retried_and_failure_is_logged(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from scripts.judge_autopilot import run_if_due

    _clear_notification_env(monkeypatch)
    autopilot = _autopilot(tmp_path)
    autopilot.config["retry"] = {"max_retries": 2, "interval_seconds": 15}
    autopilot._sleeper = lambda _: None
    autopilot.readiness_problems = lambda: []
    calls: list[int] = []

    def run():
        calls.append(1)
        return {
            "status": "failed",
            "current_stage": "gate",
            "stages": {
                "gate": {
                    "status": "failed",
                    "reason": "게이트 탈락: 정답 회귀",
                    "error_type": "AutopilotError",
                }
            },
        }

    autopilot.run = run
    code = run_if_due(autopilot, datetime(2026, 12, 9, 6, 0, tzinfo=KST))
    assert code == 1
    assert len(calls) == 1
    record = json.loads(_schedule(autopilot).read_text(encoding="utf-8"))
    assert record["result"] == "failed"
    assert record["failed_stage"] == "gate"
    assert "정답 회귀" in record["reason"]
    output = capsys.readouterr().out
    assert "gate" in output
    assert "정답 회귀" in output
    assert autopilot.context["notification_status"] == "missing_config"
    assert autopilot.context["notification_missing"] is True
    assert autopilot.context["notification_errors"]


def test_transient_failure_stops_after_configured_retries(tmp_path: Path, monkeypatch) -> None:
    from scripts.judge_autopilot import run_if_due

    _clear_notification_env(monkeypatch)
    autopilot = _autopilot(tmp_path)
    autopilot.config["retry"] = {"max_retries": 2, "interval_seconds": 5}
    sleeps: list[float] = []
    autopilot._sleeper = sleeps.append
    autopilot.readiness_problems = lambda: []
    calls: list[int] = []

    def run():
        calls.append(1)
        return {
            "status": "failed",
            "current_stage": "deploy",
            "stages": {
                "deploy": {
                    "status": "failed",
                    "reason": "헬스체크 연결 거부: connection refused",
                    "error_type": "URLError",
                }
            },
        }

    autopilot.run = run
    code = run_if_due(autopilot, datetime(2026, 12, 9, 6, 0, tzinfo=KST))
    assert code == 1
    assert len(calls) == 3
    assert sleeps == [5.0, 5.0]
    record = json.loads(_schedule(autopilot).read_text(encoding="utf-8"))
    assert record["result"] == "failed"
    assert record["failed_stage"] == "deploy"
    assert record["attempts"] == 3


def test_orca_notification_fallback_is_configurable(tmp_path: Path, monkeypatch) -> None:
    _clear_notification_env(monkeypatch)
    autopilot = _autopilot(tmp_path)
    monkeypatch.setenv("JUDGE_AUTOPILOT_ORCA_NOTIFY", "term_test")
    commands: list[list[str]] = []

    def runner(argv, **kwargs):
        commands.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "", "")

    autopilot._runner = runner
    autopilot.context = {}
    autopilot._notify(level="error", title="중단", lines=["단계: collect", "사유: 시간 초과"])
    assert commands
    assert commands[0][:4] == ["orca", "orchestration", "send", "--to"]
    assert "term_test" in commands[0]
    assert autopilot.context["notification_status"] == "sent_orca"


def test_drift_signal_starts_one_investigation_per_window(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot = _autopilot(tmp_path)
    autopilot.readiness_problems = lambda: []
    calls: list[int] = []

    def run():
        calls.append(1)
        return {"status": "done"}

    autopilot.run = run
    now = datetime(2026, 12, 16, 6, 0, tzinfo=KST)
    schedule_path = _schedule(autopilot)
    schedule_path.parent.mkdir(parents=True, exist_ok=True)
    schedule_path.write_text(
        json.dumps(
            {
                "slot": "2026-12-16T05:00:00+09:00",
                "result": "done",
            }
        ),
        encoding="utf-8",
    )
    drift_path = autopilot.paths["state"].parent.parent / "judge_drift" / "windows.json"
    drift_path.parent.mkdir(parents=True, exist_ok=True)
    first_window = "2026-12-15T00:00:00+00:00"
    drift_path.write_text(
        json.dumps(
            {
                "version": 1,
                "windows": {
                    first_window: {
                        "window_key": first_window,
                        "window_end": first_window,
                        "status": "DRIFT_DETECTED",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    assert run_if_due(autopilot, now) == 0
    assert len(calls) == 1
    record = json.loads(schedule_path.read_text(encoding="utf-8"))
    assert record["trigger"] == "drift"
    assert record["drift_window"] == first_window
    assert record["result"] == "done"

    assert run_if_due(autopilot, now) == 0
    assert len(calls) == 1

    second_window = "2026-12-22T00:00:00+00:00"
    drift_path.write_text(
        json.dumps(
            {
                "version": 1,
                "windows": {
                    first_window: {
                        "window_key": first_window,
                        "window_end": first_window,
                        "status": "DRIFT_DETECTED",
                    },
                    second_window: {
                        "window_key": second_window,
                        "window_end": second_window,
                        "status": "DRIFT_DETECTED",
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    assert run_if_due(autopilot, now) == 0
    assert len(calls) == 2

    pending_window = "2026-12-29T00:00:00+00:00"
    drift_path.write_text(
        json.dumps(
            {
                "version": 1,
                "windows": {
                    second_window: {
                        "window_key": second_window,
                        "window_end": second_window,
                        "status": "DRIFT_DETECTED",
                    },
                    pending_window: {
                        "window_key": pending_window,
                        "window_end": pending_window,
                        "status": "DRIFT_PENDING",
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    assert run_if_due(autopilot, now) == 0
    assert len(calls) == 2
