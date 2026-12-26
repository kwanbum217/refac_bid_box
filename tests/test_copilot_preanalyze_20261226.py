"""입찰 중 공고의 독소조항 사전 분석 시험 (2026-12-26).

SQLite 인메모리 DB 와 가짜 Redis 만 씁니다. 새 심볼은 시험 함수 안에서 import
하므로 기준 코드에서는 수집 오류가 아니라 단언 실패로 떨어집니다.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.orm import sessionmaker

from src.app.models.attachments import BidAttachmentFile, BidRiskFinding
from src.app.models.bids import BidAnnouncement
from src.app.services.copilot import collect_trigger as trigger
from src.app.services.copilot.qualification import SEOUL_TZ

NOW = datetime(2026, 12, 26, 9, 0, tzinfo=SEOUL_TZ)


class FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    def ping(self) -> bool:
        return True

    def get(self, key: str) -> str | None:
        return self.data.get(key)

    def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        if nx and key in self.data:
            return False
        self.data[key] = value
        return True

    def delete(self, key: str) -> None:
        self.data.pop(key, None)


def _seed(db: Any, number: str, *, closes_in_hours: int) -> None:
    db.add(
        BidAnnouncement(
            bid_ntce_no=number,
            bid_ntce_ord="000",
            bid_ntce_nm="청사 경비 용역",
            category="Servc",
            bid_ntce_dt=datetime(2026, 12, 20, 9, 0),
            bid_clse_dt=NOW.replace(tzinfo=None) + timedelta(hours=closes_in_hours),
            raw_data={"sucsfbidMthdCd": "낙030001"},
        )
    )
    db.commit()


def _attach(db: Any, number: str, *, status: str = "stored") -> None:
    db.add(
        BidAttachmentFile(
            bid_ntce_no=number,
            bid_ntce_ord="000",
            seq=1,
            file_name="a.hwp",
            ext="hwp",
            size=1,
            sha256="0" * 64,
            status=status,
        )
    )
    db.commit()


def _finding(db: Any, number: str, *, rule_version: str) -> None:
    db.add(
        BidRiskFinding(
            bid_ntce_no=number,
            bid_ntce_ord="000",
            clause="delay_penalty",
            value="1",
            level="info",
            method="rule",
            rule_version=rule_version,
        )
    )
    db.commit()


def _run(db: Any, redis: FakeRedis, results: dict[str, Any], **kwargs: Any) -> Any:
    from src.app.services.copilot.preanalyze import run_preanalyze

    called: list[str] = []

    async def _fake(ctx: dict[str, Any], bid_ntce_no: str, bid_ntce_ord: str) -> dict[str, Any]:
        called.append(bid_ntce_no)
        outcome = results.get(bid_ntce_no, {"status": "success", "stored": 1, "failed": 0})
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    kwargs.setdefault("limit", 10)
    summary = asyncio.run(
        run_preanalyze(
            {},
            now=NOW,
            session_factory=sessionmaker(bind=db.get_bind()),
            redis_client=redis,
            interval_seconds=0,
            collect=_fake,
            reanalyze=_fake,
            **kwargs,
        )
    )
    return summary, called


def test_open_unanalyzed_notices_run_in_deadline_order_up_to_limit(isolated_db) -> None:
    _seed(isolated_db, "R26BK00000003", closes_in_hours=72)
    _seed(isolated_db, "R26BK00000001", closes_in_hours=5)
    _seed(isolated_db, "R26BK00000002", closes_in_hours=24)

    summary, called = _run(isolated_db, FakeRedis(), {}, limit=2)

    assert called == ["R26BK00000001", "R26BK00000002"]
    assert summary["targets"] == 3
    assert summary["analyzed"] == 2
    assert summary["remaining"] == 1


def test_closed_analyzed_suppressed_and_failed_notices_are_skipped(isolated_db) -> None:
    for number in ("CLOSED", "STORED", "SUPPRESSED", "ALLFAIL", "LOCKED", "OPEN"):
        _seed(isolated_db, number, closes_in_hours=-1 if number == "CLOSED" else 10)
    from src.app.services.copilot.risk_scan import RULE_VERSION

    _attach(isolated_db, "STORED")
    _attach(isolated_db, "ALLFAIL", status="failed")
    _finding(isolated_db, "STORED", rule_version=RULE_VERSION)
    redis = FakeRedis()
    redis.data[trigger.failed_key("SUPPRESSED", "000")] = "1"
    redis.data[trigger.lock_key("LOCKED", "000")] = "1"

    summary, called = _run(isolated_db, redis, {})

    assert called == ["OPEN"]
    assert summary["targets"] == 1


def test_stored_notice_without_findings_is_reanalyzed_once_then_suppressed(
    isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.app.services.copilot.preanalyze import run_preanalyze
    from src.tasks import scheduled_tasks

    class AsyncRedis:
        def __init__(self, sync: FakeRedis) -> None:
            self.sync = sync

        async def set(self, key: str, value: str, ex: int | None = None) -> None:
            self.sync.set(key, value, ex=ex)

        async def delete(self, key: str) -> None:
            self.sync.delete(key)

    _seed(isolated_db, "NOFINDING", closes_in_hours=10)
    _attach(isolated_db, "NOFINDING")
    factory = sessionmaker(bind=isolated_db.get_bind())
    monkeypatch.setattr(scheduled_tasks, "SessionLocal", factory)
    redis = FakeRedis()
    downloads: list[str] = []

    async def _collect(ctx: dict[str, Any], number: str, order: str) -> dict[str, Any]:
        downloads.append(number)
        return {"status": "success", "stored": 1}

    def _once() -> Any:
        return asyncio.run(
            run_preanalyze(
                {"redis": AsyncRedis(redis)},
                now=NOW,
                limit=10,
                session_factory=factory,
                redis_client=redis,
                interval_seconds=0,
                collect=_collect,
                reanalyze=scheduled_tasks.analyze_stored_notice,
            )
        )

    first, second = _once(), _once()

    assert downloads == []
    assert first["targets"] == 1
    assert trigger.failed_key("NOFINDING", "000") in redis.data
    assert second["targets"] == 0


def test_one_failure_does_not_stop_the_rest_and_counts_are_recorded(isolated_db) -> None:
    for index, number in enumerate(("BOOM", "BAD", "EMPTY", "GOOD"), start=1):
        _seed(isolated_db, number, closes_in_hours=index)
    redis = FakeRedis()

    summary, called = _run(
        isolated_db,
        redis,
        {
            "BOOM": RuntimeError("x"),
            "BAD": {"status": "failed"},
            "EMPTY": {"status": "success", "stored": 0, "failed": 0, "skipped": 0},
        },
    )

    assert called == ["BOOM", "BAD", "EMPTY", "GOOD"]
    assert (summary["analyzed"], summary["no_attachment"], summary["failed"]) == (1, 1, 2)
    assert summary["status"] == "success"
    assert "실패 2" in summary["note"]
    assert trigger.lock_key("BOOM", "000") not in redis.data


def test_low_disk_and_disabled_redis_skip_without_running(isolated_db, monkeypatch) -> None:
    from src.app.services.copilot import preanalyze

    _seed(isolated_db, "OPEN", closes_in_hours=3)
    monkeypatch.setattr(preanalyze, "free_disk_bytes", lambda: 1024)

    summary, called = _run(isolated_db, FakeRedis(), {})

    assert called == []
    assert (summary["status"], summary["reason"]) == ("skipped", "low_disk")


def test_cron_registers_preanalyze_twice_a_day() -> None:
    from src.tasks.worker import WorkerSettings

    jobs = [
        job for job in WorkerSettings.cron_jobs if job.name == "cron:copilot_risk_preanalyze_task"
    ]

    assert len(jobs) == 2
    assert {(job.hour, job.minute) for job in jobs} == {(8, 40), (13, 40)}


def test_disabled_setting_skips_cron_task(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.app.core.config import settings
    from src.tasks import scheduled_tasks

    monkeypatch.setattr(settings, "COPILOT_RISK_PREANALYZE_ENABLED", False, raising=False)
    task = getattr(scheduled_tasks, "copilot_risk_preanalyze_task", None)
    assert task is not None

    result = asyncio.run(task.__wrapped__.__wrapped__({}))

    assert result == {"status": "skipped", "reason": "disabled"}
