from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))


def _schedule(autopilot) -> Path:
    return autopilot.paths["state"].parent / "schedule.json"


def _setup(tmp_path: Path, *, ready: bool = True, status: str = "done"):
    from tests.test_judge_autopilot_20261205 import _autopilot

    autopilot = _autopilot(tmp_path)
    autopilot.paths["state"].parent.mkdir(parents=True, exist_ok=True)
    autopilot.readiness_problems = lambda: [] if ready else ["Docker", "앱"]
    calls: list[str] = []

    def run():
        calls.append("run")
        return {"status": status}

    autopilot.run = run
    return autopilot, calls


def test_latest_slot_is_most_recent_wednesday_five() -> None:
    from scripts.judge_autopilot import latest_slot

    # 2026-12-06 은 일요일이다. 직전 수요일은 12-02 05:00 이다.
    sunday = datetime(2026, 12, 6, 14, 0, tzinfo=KST)
    assert latest_slot(sunday).replace(tzinfo=None) == datetime(2026, 12, 2, 5, 0)
    # 수요일 04:59 는 아직 이번 주 시각 전이라 지난주 수요일이다.
    early = datetime(2026, 12, 9, 4, 59, tzinfo=KST)
    assert latest_slot(early).replace(tzinfo=None) == datetime(2026, 12, 2, 5, 0)
    on_time = datetime(2026, 12, 9, 5, 0, tzinfo=KST)
    assert latest_slot(on_time).replace(tzinfo=None) == datetime(2026, 12, 9, 5, 0)


def test_waits_without_consuming_slot_when_not_ready(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot, calls = _setup(tmp_path, ready=False)

    code = run_if_due(autopilot, datetime(2026, 12, 9, 6, 0, tzinfo=KST))

    assert code == 0
    assert calls == []
    assert not _schedule(autopilot).exists()


def test_runs_once_when_ready_after_missed_slot(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot, calls = _setup(tmp_path)

    # 수요일 05:00 에는 꺼져 있다가 목요일 저녁에 준비되면 그때 한 번 돈다.
    first = run_if_due(autopilot, datetime(2026, 12, 10, 19, 30, tzinfo=KST))
    second = run_if_due(autopilot, datetime(2026, 12, 10, 20, 0, tzinfo=KST))

    assert (first, second) == (0, 0)
    assert calls == ["run"]
    record = json.loads(_schedule(autopilot).read_text(encoding="utf-8"))
    assert record["slot"].startswith("2026-12-09T05:00:00")
    assert record["result"] == "done"


def test_failed_slot_is_not_retried_until_next_week(tmp_path: Path) -> None:
    from scripts.judge_autopilot import run_if_due

    autopilot, calls = _setup(tmp_path, status="failed")

    assert run_if_due(autopilot, datetime(2026, 12, 9, 6, 0, tzinfo=KST)) == 1
    assert run_if_due(autopilot, datetime(2026, 12, 9, 6, 30, tzinfo=KST)) == 0
    assert calls == ["run"]
    # 다음 주 수요일이 지나면 다시 시도한다.
    assert run_if_due(autopilot, datetime(2026, 12, 16, 5, 30, tzinfo=KST)) == 1
    assert calls == ["run", "run"]


def test_lock_held_does_not_consume_slot(tmp_path: Path) -> None:
    from scripts.judge_autopilot import LockError, run_if_due

    autopilot, _calls = _setup(tmp_path)

    def locked():
        raise LockError("다른 judge autopilot 실행기가 잠금을 보유하고 있습니다.")

    autopilot.run = locked

    assert run_if_due(autopilot, datetime(2026, 12, 9, 6, 0, tzinfo=KST)) == 0
    assert not _schedule(autopilot).exists()


def test_launchd_plist_polls_with_if_due() -> None:
    import plistlib

    plist = plistlib.loads(Path("ops/launchd/com.refacbidbox.judge-autopilot.plist").read_bytes())
    assert "--if-due" in plist["ProgramArguments"]
    assert plist["StartInterval"] == 1800
    assert plist["RunAtLoad"] is True
    assert "StartCalendarInterval" not in plist
    assert "/Applications/Orca.app/Contents/Resources/bin" in plist["EnvironmentVariables"]["PATH"]


def test_latest_slot_ignores_host_timezone(monkeypatch) -> None:
    import time

    from scripts.judge_autopilot import latest_slot

    # CI 는 UTC 로 돈다. 기기 시간대가 달라도 한국 시간 수요일 05:00 을 정확히 잡아야 한다.
    monkeypatch.setenv("TZ", "UTC")
    if hasattr(time, "tzset"):
        time.tzset()
    try:
        on_time = datetime(2026, 12, 9, 5, 0, tzinfo=KST)
        slot = latest_slot(on_time)
        assert slot.utcoffset() == timedelta(hours=9)
        assert slot.replace(tzinfo=None) == datetime(2026, 12, 9, 5, 0)
    finally:
        monkeypatch.delenv("TZ", raising=False)
        if hasattr(time, "tzset"):
            time.tzset()
