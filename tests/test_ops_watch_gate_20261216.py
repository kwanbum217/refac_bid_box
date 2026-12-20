"""
tests/test_ops_watch_gate_20261216.py

반복 운영 장애를 사람 기억이 아니라 게이트와 알림으로 닫는 회귀 시험.

(a) 나라장터 7일 상한이 새 수집 경로에도 기계적으로 걸리는지 검증합니다.
    공고·낙찰·개찰결과·면허제한·참가가능지역 진입점이 모두 split_date_range 만 쓰고,
    개별 구간 요청이 7일을 넘으면 HTTP 요청 전에 실패합니다.
(b) schedule_catchup 실패·취소가 notifier 로 알려지고, 연속 실패 횟수 기준으로
    반복 알림을 억제하며, schedule_run_log.error_message 에 원인이 남는지 검증합니다.
(c) 낙찰결과 적재 정체 감시가 경고하고 실패 상태를 남기는지 회귀 고정합니다.

외부 API 와 웹훅은 호출하지 않습니다.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest

import src.app.services.api_collector as ac
import src.tasks.notifier as notifier
import src.tasks.scheduled_tasks as scheduled_tasks
from src.app.models.bids import BidResult
from src.app.models.schedule_run_log import ScheduleRunLog
from src.tasks import worker
from tests.fake_redis import FakeRedisClient, FakeRedisConnection

_EMPTY_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    "<response><header><resultCode>00</resultCode><resultMsg>OK</resultMsg></header>"
    "<body><items></items><totalCount>0</totalCount></body></response>"
)


class _FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text


def _inclusive_days(start: str, end: str) -> int:
    return (datetime.strptime(end, "%Y%m%d") - datetime.strptime(start, "%Y%m%d")).days + 1


def _install_fake_http(monkeypatch):
    requested: list[tuple[str, str]] = []

    async def fake_request(client, url, params, max_retries=5):
        requested.append((str(params["inqryBgnDt"])[:8], str(params["inqryEndDt"])[:8]))
        return _FakeResponse(_EMPTY_XML)

    monkeypatch.setattr(ac, "_make_request_with_retry", fake_request)
    return requested


@pytest.mark.asyncio
async def test_all_collection_entrypoints_use_only_split_date_range(monkeypatch):
    """다섯 수집 진입점이 모두 공용 분할만 쓰고 7일을 넘는 구간을 요청하지 않는다."""
    requested = _install_fake_http(monkeypatch)
    original_split = ac.split_date_range
    split_calls: list[tuple[str, str]] = []

    def spy_split(start_date: str, end_date: str):
        split_calls.append((start_date, end_date))
        return original_split(start_date, end_date)

    monkeypatch.setattr(ac, "split_date_range", spy_split)

    start, end = "20261101", "20261115"
    expected_ranges = original_split(start, end)
    sink = lambda rows: 0  # noqa: E731
    entrypoints = [
        ("공고 stream", lambda: ac.stream_bid_announcements(start, end, sink)),
        ("공고 fetch", lambda: ac.fetch_bid_announcements(start, end)),
        ("낙찰 stream", lambda: ac.stream_bid_data(start, end, sink)),
        ("낙찰 fetch", lambda: ac.fetch_bid_data(start, end)),
        ("개찰결과 stream", lambda: ac.stream_openg_results(start, end, sink)),
        ("개찰결과 fetch", lambda: ac.fetch_openg_results(start, end)),
        ("면허제한 stream", lambda: ac.stream_bid_license_limits(start, end, sink)),
        ("참가가능지역 stream", lambda: ac.stream_bid_participation_regions(start, end, sink)),
    ]

    for label, call in entrypoints:
        requested.clear()
        split_calls.clear()
        await call()

        assert split_calls == [(start, end)], (label, split_calls)
        assert requested, label
        for range_start, range_end in requested:
            assert _inclusive_days(range_start, range_end) <= ac.RANGE_DAYS, (
                label,
                range_start,
                range_end,
            )
        assert sorted(requested) == expected_ranges, label


@pytest.mark.asyncio
async def test_oversized_single_range_is_rejected_before_http_request(monkeypatch):
    """split 을 우회한 새 수집 경로가 8일 폭을 요청하면 HTTP 전에 실패한다."""
    requested = _install_fake_http(monkeypatch)

    with pytest.raises(ValueError, match="상한"):
        await ac._fetch_paged(
            object(),
            "https://example.invalid/api",
            "20261101",
            "20261108",
            10,
            lambda item, raw: {},
            "시험수집",
            asyncio.Semaphore(1),
        )

    assert requested == []

    await ac._fetch_paged(
        object(),
        "https://example.invalid/api",
        "20261101",
        "20261107",
        10,
        lambda item, raw: {},
        "시험수집",
        asyncio.Semaphore(1),
    )
    assert requested == [("20261101", "20261107")]


@pytest.mark.asyncio
async def test_schedule_catchup_failure_notifies_and_suppresses_repeats(monkeypatch):
    """실패는 첫 회와 3회마다 알리고, 성공하면 연속 실패 횟수를 초기화한다."""
    fake_conn = FakeRedisConnection(FakeRedisClient())
    scheduled_tasks.set_schedule_redis_conn(fake_conn)
    try:
        monkeypatch.setattr(
            scheduled_tasks,
            "check_schedule_catchup_needed",
            lambda db=None: (
                True,
                "missed_schedule",
                {
                    "target_task": "development_data_refresh",
                    "elapsed_hours": 1.0,
                    "latest_collected_at": "2026-12-15T00:00:00+00:00",
                },
            ),
        )

        async def _failed_outcome():
            return {
                "status": "failed",
                "reason": "collection_failed",
                "error": "G2B 07 반복 실패",
            }

        async def _failed_task(ctx):
            return await _failed_outcome()

        async def _success_task(ctx):
            return {"status": "success", "completed_steps": ["collect"]}

        monkeypatch.setattr(scheduled_tasks, "development_data_refresh_task", _failed_task)

        sent: list[tuple[str, list[str], str]] = []

        async def fake_notify(title, lines, *, level="info"):
            sent.append((title, lines, level))

        monkeypatch.setattr(notifier, "notify", fake_notify)

        for expected_consecutive in (1, 2, 3):
            outcome = await scheduled_tasks._run_schedule_catchup({})
            assert outcome["status"] == "failed"
            ledger = scheduled_tasks.load_catchup_ledger(conn=fake_conn)
            assert ledger is not None
            assert ledger["consecutive_failures"] == expected_consecutive
            fake_conn.client().delete(scheduled_tasks.SCHEDULE_CATCHUP_COOLDOWN_KEY)

        assert len(sent) == 2, sent
        assert sent[0][0] == "스케줄 따라잡기 실패"
        assert sent[0][2] == "warning"
        assert "G2B 07 반복 실패" in "\n".join(sent[0][1])
        assert "연속 실패 1회" in "\n".join(sent[0][1])
        assert "연속 실패 3회" in "\n".join(sent[1][1])

        monkeypatch.setattr(scheduled_tasks, "development_data_refresh_task", _success_task)
        outcome = await scheduled_tasks._run_schedule_catchup({})
        assert outcome["status"] == "success"
        ledger = scheduled_tasks.load_catchup_ledger(conn=fake_conn)
        assert ledger is not None
        assert ledger["consecutive_failures"] == 0
        fake_conn.client().delete(scheduled_tasks.SCHEDULE_CATCHUP_COOLDOWN_KEY)

        monkeypatch.setattr(scheduled_tasks, "development_data_refresh_task", _failed_task)
        await scheduled_tasks._run_schedule_catchup({})
        assert len(sent) == 3
        assert "연속 실패 1회" in "\n".join(sent[2][1])
    finally:
        scheduled_tasks.set_schedule_redis_conn(None)


@pytest.mark.asyncio
async def test_schedule_catchup_cancellation_notifies(monkeypatch):
    """따라잡기 취소도 원장에만 남기지 않고 경고 알림으로 보낸다."""
    fake_conn = FakeRedisConnection(FakeRedisClient())
    scheduled_tasks.set_schedule_redis_conn(fake_conn)
    try:
        monkeypatch.setattr(
            scheduled_tasks,
            "check_schedule_catchup_needed",
            lambda db=None: (
                True,
                "missed_schedule",
                {
                    "target_task": "development_data_refresh",
                    "elapsed_hours": 1.0,
                    "latest_collected_at": "2026-12-15T00:00:00+00:00",
                },
            ),
        )
        started = asyncio.Event()

        async def blocking_refresh(ctx):
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(scheduled_tasks, "development_data_refresh_task", blocking_refresh)
        sent: list[tuple[str, list[str], str]] = []

        async def fake_notify(title, lines, *, level="info"):
            sent.append((title, lines, level))

        monkeypatch.setattr(notifier, "notify", fake_notify)

        task = asyncio.create_task(scheduled_tasks._run_schedule_catchup({}))
        await started.wait()
        task.cancel("nightly_shutdown")
        with pytest.raises(asyncio.CancelledError):
            await task

        assert len(sent) == 1, sent
        text = "\n".join(sent[0][1])
        assert sent[0][0] == "스케줄 따라잡기 실패"
        assert sent[0][2] == "warning"
        assert "cancelled" in text
        assert "nightly_shutdown" in text
        ledger = scheduled_tasks.load_catchup_ledger(conn=fake_conn)
        assert ledger is not None
        assert ledger["status"] == "cancelled"
        assert ledger["consecutive_failures"] == 1
    finally:
        scheduled_tasks.set_schedule_redis_conn(None)


@pytest.mark.asyncio
async def test_schedule_catchup_failure_ledger_persists_when_notifier_raises(monkeypatch):
    """알림 발신이 예외를 던져도 실패 원장과 연속 실패 횟수는 Redis 에 저장된다."""
    fake_conn = FakeRedisConnection(FakeRedisClient())
    scheduled_tasks.set_schedule_redis_conn(fake_conn)
    try:
        monkeypatch.setattr(
            scheduled_tasks,
            "check_schedule_catchup_needed",
            lambda db=None: (
                True,
                "missed_schedule",
                {
                    "target_task": "development_data_refresh",
                    "elapsed_hours": 1.0,
                    "latest_collected_at": "2026-12-15T00:00:00+00:00",
                },
            ),
        )

        async def _failed_task(ctx):
            return {
                "status": "failed",
                "reason": "collection_failed",
                "error": "G2B 07 반복 실패",
            }

        monkeypatch.setattr(scheduled_tasks, "development_data_refresh_task", _failed_task)

        notify_calls: list[tuple[str, list[str], str]] = []

        async def raising_notify(title, lines, *, level="info"):
            notify_calls.append((title, lines, level))
            raise RuntimeError("notifier down")

        monkeypatch.setattr(notifier, "notify", raising_notify)

        for expected_consecutive in (1, 2, 3):
            outcome = await scheduled_tasks._run_schedule_catchup({})
            assert outcome["status"] == "failed"
            ledger = scheduled_tasks.load_catchup_ledger(conn=fake_conn)
            assert ledger is not None
            assert ledger["status"] == "failed"
            assert ledger["consecutive_failures"] == expected_consecutive
            fake_conn.client().delete(scheduled_tasks.SCHEDULE_CATCHUP_COOLDOWN_KEY)

        assert len(notify_calls) == 2
    finally:
        scheduled_tasks.set_schedule_redis_conn(None)


@pytest.mark.asyncio
@pytest.mark.usefixtures("_isolate_schedule_run_log_db")
async def test_schedule_catchup_failure_and_cancellation_record_error_message(monkeypatch):
    """실패와 취소 모두 schedule_run_log.error_message 에 원인을 남긴다."""
    fake_conn = FakeRedisConnection(FakeRedisClient())
    scheduled_tasks.set_schedule_redis_conn(fake_conn)

    async def _noop_notify(title, lines, *, level="info"):
        return None

    monkeypatch.setattr(notifier, "notify", _noop_notify)
    monkeypatch.setattr(
        scheduled_tasks,
        "check_schedule_catchup_needed",
        lambda db=None: (
            True,
            "missed_schedule",
            {
                "target_task": "development_data_refresh",
                "elapsed_hours": 1.0,
                "latest_collected_at": "2026-12-15T00:00:00+00:00",
            },
        ),
    )

    async def noop_enqueue(ctx):
        return None

    monkeypatch.setattr(scheduled_tasks, "_enqueue_monitor_catchups", noop_enqueue)

    async def failing_refresh(ctx):
        raise RuntimeError("G2B 403 서비스 키 오류")

    monkeypatch.setattr(scheduled_tasks, "development_data_refresh_task", failing_refresh)
    try:
        outcome = await scheduled_tasks.run_schedule_catchup_task({})
        assert outcome["status"] == "failed"

        started = asyncio.Event()

        async def blocking_refresh(ctx):
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(scheduled_tasks, "development_data_refresh_task", blocking_refresh)
        fake_conn.client().delete(scheduled_tasks.SCHEDULE_CATCHUP_COOLDOWN_KEY)
        task = asyncio.create_task(scheduled_tasks.run_schedule_catchup_task({}))
        await started.wait()
        task.cancel("nightly_shutdown")
        with pytest.raises(asyncio.CancelledError):
            await task

        session = worker.SessionLocal()
        try:
            rows = (
                session.query(ScheduleRunLog)
                .filter(ScheduleRunLog.schedule_name == "schedule_catchup")
                .order_by(ScheduleRunLog.id)
                .all()
            )
        finally:
            session.close()
        assert len(rows) >= 2, rows
        failed_row, cancelled_row = rows[-2], rows[-1]
        assert failed_row.success is False
        assert failed_row.status == "failed"
        assert failed_row.error_message is not None
        assert "G2B 403 서비스 키 오류" in failed_row.error_message
        assert cancelled_row.success is False
        assert cancelled_row.error_type == "CancelledError"
        assert cancelled_row.error_message == "nightly_shutdown"
    finally:
        scheduled_tasks.set_schedule_redis_conn(None)


@pytest.mark.asyncio
async def test_result_collection_staleness_monitor_warns_as_failure(isolated_db, monkeypatch):
    """낙찰결과 적재 정체 감시가 노란 경고를 보내고 실패 상태를 남긴다."""
    from src.tasks import coverage_tasks

    now = datetime(2026, 12, 16, 3, 0, 0)
    isolated_db.add(
        BidResult(
            bid_ntce_no="2026121601",
            bid_ntce_ord="000",
            category="Servc",
            rl_openg_dt=now - timedelta(days=30),
            collected_at=now - timedelta(days=4),
        )
    )
    isolated_db.commit()

    sent: list[tuple[str, list[str], str]] = []

    async def fake_notify(title, lines, *, level="info"):
        sent.append((title, lines, level))

    monkeypatch.setattr(coverage_tasks, "SessionLocal", lambda: isolated_db)
    monkeypatch.setattr(coverage_tasks, "utcnow", lambda: now)
    monkeypatch.setattr(coverage_tasks, "notify", fake_notify)

    result = await coverage_tasks.result_coverage_monitor_task({})

    assert result["status"] != "ok"
    assert result["result_collection"]["stale"] is True
    assert len(sent) == 1, sent
    title, lines, level = sent[0]
    assert title == "낙찰결과 적재 정체 경고"
    assert level == "warning"
    assert "4.0일" in "\n".join(lines)
