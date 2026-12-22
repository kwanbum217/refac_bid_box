from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))


def _autopilot(tmp_path: Path):
    from tests.test_judge_autopilot_20261205 import _autopilot as build_autopilot

    return build_autopilot(tmp_path)


def _clear_notification_env(monkeypatch) -> None:
    for name in (
        "JUDGE_AUTOPILOT_WEBHOOK_URL",
        "MLOPS_WEBHOOK_URL",
        "JUDGE_AUTOPILOT_ORCA_NOTIFY",
        "ORCA_NOTIFY",
    ):
        monkeypatch.delenv(name, raising=False)


class _FakeResponse:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


def _stub_urlopen(monkeypatch) -> list[str]:
    from scripts import judge_autopilot

    requested: list[str] = []

    def fake_urlopen(request, **kwargs):
        requested.append(request.full_url)
        return _FakeResponse()

    monkeypatch.setattr(judge_autopilot.urllib.request, "urlopen", fake_urlopen)
    return requested


def test_dotenv_fallback_sends_webhook_when_environment_is_empty(
    tmp_path: Path, monkeypatch
) -> None:
    _clear_notification_env(monkeypatch)
    requested = _stub_urlopen(monkeypatch)
    (tmp_path / ".env").write_text(
        "# 주석\n"
        "SECRET_KEY=top-secret-value\n"
        "MLOPS_WEBHOOK_URL='https://hooks.example.invalid/judge-token-123'\n",
        encoding="utf-8",
    )
    autopilot = _autopilot(tmp_path)

    autopilot._notify(level="error", title="중단", lines=["단계: collect"])

    assert requested == ["https://hooks.example.invalid/judge-token-123"]
    assert autopilot.context["notification_status"] == "sent_webhook"
    serialized = json.dumps(autopilot.context, ensure_ascii=False)
    assert "judge-token-123" not in serialized
    assert "top-secret-value" not in serialized


def test_environment_webhook_overrides_dotenv(tmp_path: Path, monkeypatch) -> None:
    _clear_notification_env(monkeypatch)
    requested = _stub_urlopen(monkeypatch)
    monkeypatch.setenv("JUDGE_AUTOPILOT_WEBHOOK_URL", "https://env.example.invalid/hook")
    (tmp_path / ".env").write_text(
        "MLOPS_WEBHOOK_URL=https://dotenv.example.invalid/hook\n",
        encoding="utf-8",
    )
    autopilot = _autopilot(tmp_path)

    autopilot._notify(level="warning", title="경고", lines=["사유: 지연"])

    assert requested == ["https://env.example.invalid/hook"]
    assert autopilot.context["notification_status"] == "sent_webhook"


def test_invalid_dotenv_webhook_does_not_leak_value_in_errors(tmp_path: Path, monkeypatch) -> None:
    _clear_notification_env(monkeypatch)
    (tmp_path / ".env").write_text(
        "JUDGE_AUTOPILOT_WEBHOOK_URL=not-a-url-token-SECRET123\n",
        encoding="utf-8",
    )
    autopilot = _autopilot(tmp_path)

    autopilot._notify(level="error", title="중단", lines=["사유: 시간 초과"])

    assert autopilot.context["notification_status"] == "error"
    serialized = json.dumps(autopilot.context, ensure_ascii=False)
    assert "SECRET123" not in serialized
    assert autopilot.context["notification_errors"]


def test_removed_config_aliases_are_ignored(tmp_path: Path, monkeypatch) -> None:
    from scripts.judge_autopilot import _retry_settings

    _clear_notification_env(monkeypatch)
    autopilot = _autopilot(tmp_path)
    autopilot.config["retry"] = {"retries": 5, "attempts": 4, "delay_seconds": 1}
    autopilot.config["notification"]["orca_notify"] = "term_alias"
    autopilot.config["notification"]["orca_target"] = "term_alias"

    assert _retry_settings(autopilot) == (2, 600.0)
    assert autopilot._orca_notify_target() == ""


def test_drift_investigate_false_skips_pending_drift(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot = _autopilot(tmp_path)
    autopilot.config["drift"] = {"investigate": False}
    autopilot.readiness_problems = lambda: []
    calls: list[int] = []

    def run():
        calls.append(1)
        return {"status": "done"}

    autopilot.run = run
    now = datetime(2026, 12, 16, 6, 0, tzinfo=KST)
    schedule_path = autopilot.paths["state"].parent / "schedule.json"
    schedule_path.parent.mkdir(parents=True, exist_ok=True)
    schedule_path.write_text(
        json.dumps({"slot": "2026-12-16T05:00:00+09:00", "result": "done"}),
        encoding="utf-8",
    )
    drift_path = autopilot.paths["state"].parent.parent / "judge_drift" / "windows.json"
    drift_path.parent.mkdir(parents=True, exist_ok=True)
    drift_path.write_text(
        json.dumps(
            {
                "version": 1,
                "windows": {
                    "2026-12-15T00:00:00+00:00": {
                        "window_key": "2026-12-15T00:00:00+00:00",
                        "window_end": "2026-12-15T00:00:00+00:00",
                        "status": "DRIFT_DETECTED",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    assert run_if_due(autopilot, now) == 0
    assert calls == []


def test_pending_drift_windows_are_processed_oldest_first(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot = _autopilot(tmp_path)
    autopilot.readiness_problems = lambda: []
    calls: list[int] = []

    def run():
        calls.append(1)
        return {"status": "done"}

    autopilot.run = run
    now = datetime(2026, 12, 16, 6, 0, tzinfo=KST)
    schedule_path = autopilot.paths["state"].parent / "schedule.json"
    schedule_path.parent.mkdir(parents=True, exist_ok=True)
    schedule_path.write_text(
        json.dumps({"slot": "2026-12-16T05:00:00+09:00", "result": "done"}),
        encoding="utf-8",
    )
    older = "2026-12-08T00:00:00+00:00"
    newer = "2026-12-15T00:00:00+00:00"
    drift_path = autopilot.paths["state"].parent.parent / "judge_drift" / "windows.json"
    drift_path.parent.mkdir(parents=True, exist_ok=True)
    drift_path.write_text(
        json.dumps(
            {
                "version": 1,
                "windows": {
                    newer: {
                        "window_key": newer,
                        "window_end": newer,
                        "status": "DRIFT_DETECTED",
                    },
                    older: {
                        "window_key": older,
                        "window_end": older,
                        "status": "DRIFT_DETECTED",
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    assert run_if_due(autopilot, now) == 0
    record = json.loads(schedule_path.read_text(encoding="utf-8"))
    assert record["trigger"] == "drift"
    assert record["drift_window"] == older

    assert run_if_due(autopilot, now) == 0
    record = json.loads(schedule_path.read_text(encoding="utf-8"))
    assert record["drift_window"] == newer

    assert run_if_due(autopilot, now) == 0
    assert len(calls) == 2
