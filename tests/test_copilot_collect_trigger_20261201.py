"""AI 입찰 코파일럿 3단계 첨부 수집 트리거 시험.

설계서 7.1(첨부 수집)·7.7(완료 기준), 결정 D3-2(요청 시점 수집)를 고정합니다.
02 카드 첫 요청이 수집 작업을 한 번만 큐에 넣고, 카드는 `collecting` 또는
`unavailable` 을 돌려주며, 화면 스크립트가 잠시 뒤 다시 조회하는지 확인합니다.
첨부 원본 90일 보존 정리가 주 1회 크론으로 등록되는지도 함께 봅니다.
새 모듈은 시험 함수 안에서 import 해서 기준 코드에서 수집 오류가 아니라 단언
실패로 드러나게 합니다. SQLite 인메모리 DB 와 대역 Redis 만 씁니다.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.attachments import (
    ATTACHMENT_STATUS_FAILED,
    ATTACHMENT_STATUS_STORED,
    BidAttachmentFile,
)
from src.app.models.bids import BidAnnouncement
from src.app.services.bid_preferences import save_bid_preferences
from tests.fake_redis import FakeRedisConnection

USER_LICENSE = "1164"
USER_REGION = "seoul"
INSTITUTION = "서울특별시교육청"
CATEGORY = "Servc"
NOTICE_NO = "R26BK00000031"
NOTICE_ORD = "000"

COLLECTING_TEXT = "원문을 가져오는 중입니다. 잠시 뒤 다시 확인합니다."
UNAVAILABLE_TEXT = "원문을 가져오지 못했습니다."


def _collect_trigger() -> Any:
    from src.app.services.copilot import collect_trigger

    return collect_trigger


def _cards_module() -> Any:
    from src.app.services.copilot import cards

    return cards


@pytest.fixture
def api_client(isolated_db):
    user = CustomUser(
        username="copilot-f1",
        password=make_password("pw-f1-1234"),
        email="copilot-f1@example.com",
        nickname="코파일럿",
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


@pytest.fixture
def collect_env(monkeypatch):
    """02 카드 수집 요청을 대역으로 바꾸고 호출 기록을 돌려줍니다.

    기준 코드에는 `request_collection` 이 없으므로 raising=False 로 두어,
    대역이 아니라 카드 상태 단언에서 차이가 드러나게 합니다.
    """
    calls: list[tuple[str, str]] = []
    result = {"value": "queued"}

    def _fake_request_collection(
        session: Any, redis: Any, *, bid_ntce_no: str, bid_ntce_ord: str = "000", now: Any = None
    ) -> str:
        calls.append((bid_ntce_no, bid_ntce_ord))
        return str(result["value"])

    monkeypatch.setattr(
        _cards_module(), "request_collection", _fake_request_collection, raising=False
    )
    return calls, result


class _AsyncRedis:
    """Arq 작업 쪽에서 쓰는 비동기 Redis 대역입니다."""

    def __init__(self) -> None:
        self.deleted: list[str] = []
        self.values: dict[str, tuple[Any, int | None]] = {}

    async def delete(self, *keys: str) -> int:
        self.deleted.extend(keys)
        removed = 0
        for key in keys:
            if self.values.pop(key, None) is not None:
                removed += 1
        return removed

    async def set(self, key: str, value: Any, ex: int | None = None) -> bool:
        self.values[key] = (value, ex)
        return True


class _SyncRedisView:
    """비동기 대역의 저장소를 카드 경로용 동기 클라이언트로 보여 줍니다."""

    def __init__(self, async_redis: _AsyncRedis) -> None:
        self._async_redis = async_redis

    def get(self, key: str) -> Any:
        entry = self._async_redis.values.get(key)
        return None if entry is None else entry[0]

    def set(self, key: str, value: Any, ex: int | None = None, nx: bool = False) -> bool | None:
        if nx and key in self._async_redis.values:
            return None
        self._async_redis.values[key] = (value, ex)
        return True

    def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if self._async_redis.values.pop(key, None) is not None:
                removed += 1
        return removed


def _seed_notice(
    db: Any,
    no: str = NOTICE_NO,
    ord_: str = NOTICE_ORD,
    *,
    attachments: int = 1,
) -> BidAnnouncement:
    now = utcnow()
    raw_data: dict[str, Any] = {}
    for number in range(1, attachments + 1):
        raw_data[f"ntceSpecDocUrl{number}"] = f"https://www.g2b.go.kr/att{number}.pdf"
    row = BidAnnouncement(
        bid_ntce_no=no,
        bid_ntce_ord=ord_,
        bid_ntce_nm="경비 용역",
        dminstt_nm=INSTITUTION,
        category=CATEGORY,
        presmpt_prce=100_000_000,
        base_amount=100_000_000,
        bid_ntce_dt=now,
        bid_clse_dt=now + timedelta(days=7),
        collected_at=now,
        raw_data=raw_data,
    )
    db.add(row)
    db.commit()
    return row


def _seed_attachment(
    db: Any,
    no: str = NOTICE_NO,
    ord_: str = NOTICE_ORD,
    *,
    seq: int = 1,
    status: str = ATTACHMENT_STATUS_FAILED,
) -> BidAttachmentFile:
    row = BidAttachmentFile(
        bid_ntce_no=no,
        bid_ntce_ord=ord_,
        seq=seq,
        file_name="공고문.pdf",
        ext="pdf",
        size=0,
        sha256="",
        status=status,
        stored_path=None,
        fetched_at=utcnow() if status == ATTACHMENT_STATUS_STORED else None,
        error="내려받기 실패" if status == ATTACHMENT_STATUS_FAILED else None,
    )
    db.add(row)
    db.commit()
    return row


def _risk_card(payload: dict[str, Any]) -> dict[str, Any]:
    return next(card for card in payload["cards"] if card["card"] == "risk")


# --------------------------------------------------------------------------- #
# 수집 요청 중복 방지
# --------------------------------------------------------------------------- #


def test_request_collection_queues_once_and_reports_in_progress(isolated_db, monkeypatch) -> None:
    trigger = _collect_trigger()
    queued: list[tuple[str, str]] = []
    monkeypatch.setattr(
        trigger,
        "_enqueue_collect_job",
        lambda no, ord_: queued.append((no, ord_)) or True,
    )
    conn = FakeRedisConnection()

    first = trigger.request_collection(isolated_db, conn, bid_ntce_no=NOTICE_NO)
    second = trigger.request_collection(isolated_db, conn, bid_ntce_no=NOTICE_NO)

    assert first == "queued"
    assert second == "in_progress"
    assert queued == [(NOTICE_NO, NOTICE_ORD)]
    assert conn.client().get(trigger.lock_key(NOTICE_NO, NOTICE_ORD)) is not None


def test_request_collection_skips_stored_attachment(isolated_db, monkeypatch) -> None:
    trigger = _collect_trigger()
    queued: list[tuple[str, str]] = []
    monkeypatch.setattr(
        trigger,
        "_enqueue_collect_job",
        lambda no, ord_: queued.append((no, ord_)) or True,
    )
    _seed_attachment(isolated_db, status=ATTACHMENT_STATUS_STORED)

    result = trigger.request_collection(isolated_db, FakeRedisConnection(), bid_ntce_no=NOTICE_NO)

    assert result == "stored"
    assert queued == []


def test_request_collection_suppresses_failed_notice_for_24_hours(isolated_db, monkeypatch) -> None:
    """실패 표시만 있어도(첨부 행이 없어도) 24시간 동안 다시 큐에 넣지 않습니다."""
    trigger = _collect_trigger()
    queued: list[tuple[str, str]] = []
    monkeypatch.setattr(
        trigger,
        "_enqueue_collect_job",
        lambda no, ord_: queued.append((no, ord_)) or True,
    )
    conn = FakeRedisConnection()
    conn.client().set(trigger.failed_key(NOTICE_NO, NOTICE_ORD), "1", ex=86400)

    recent = trigger.request_collection(isolated_db, conn, bid_ntce_no=NOTICE_NO)
    conn.client().delete(trigger.failed_key(NOTICE_NO, NOTICE_ORD))
    after_window = trigger.request_collection(isolated_db, conn, bid_ntce_no=NOTICE_NO)

    assert recent == "failed_recent"
    assert after_window == "queued"
    assert queued == [(NOTICE_NO, NOTICE_ORD)]


def test_request_collection_suppresses_notice_with_all_failed_rows(
    isolated_db, monkeypatch
) -> None:
    """표시가 없어도 첨부가 모두 실패로 남아 있으면 다시 큐에 넣지 않습니다."""
    trigger = _collect_trigger()
    queued: list[tuple[str, str]] = []
    monkeypatch.setattr(
        trigger,
        "_enqueue_collect_job",
        lambda no, ord_: queued.append((no, ord_)) or True,
    )
    _seed_attachment(isolated_db, status=ATTACHMENT_STATUS_FAILED)

    result = trigger.request_collection(isolated_db, FakeRedisConnection(), bid_ntce_no=NOTICE_NO)

    assert result == "failed_recent"
    assert queued == []


def test_request_collection_degrades_when_redis_missing(isolated_db, monkeypatch) -> None:
    trigger = _collect_trigger()
    queued: list[tuple[str, str]] = []
    monkeypatch.setattr(
        trigger,
        "_enqueue_collect_job",
        lambda no, ord_: queued.append((no, ord_)) or True,
    )

    class _NoClient:
        def client(self) -> None:
            return None

    result = trigger.request_collection(isolated_db, _NoClient(), bid_ntce_no=NOTICE_NO)

    assert result == "failed_recent"
    assert queued == []


def test_request_collection_degrades_when_enqueue_fails(isolated_db, monkeypatch) -> None:
    trigger = _collect_trigger()
    monkeypatch.setattr(trigger, "_enqueue_collect_job", lambda no, ord_: False)
    conn = FakeRedisConnection()

    result = trigger.request_collection(isolated_db, conn, bid_ntce_no=NOTICE_NO)

    assert result == "failed_recent"
    assert conn.client().get(trigger.lock_key(NOTICE_NO, NOTICE_ORD)) is None


# --------------------------------------------------------------------------- #
# 02 카드 collecting / unavailable
# --------------------------------------------------------------------------- #


def test_cards_endpoint_returns_collecting_on_first_request(
    api_client, isolated_db, collect_env
) -> None:
    _seed_notice(isolated_db, attachments=2)
    calls, _ = collect_env

    response = api_client.get(f"/api/v1/copilot/notices/{NOTICE_NO}/cards?ord={NOTICE_ORD}")

    assert response.status_code == 200
    risk = _risk_card(response.json())
    assert risk["status"] == "collecting"
    assert risk["items"][0]["status"] == "collecting"
    assert risk["items"][0]["text"] == COLLECTING_TEXT
    assert calls == [(NOTICE_NO, NOTICE_ORD)]


def test_cards_endpoint_returns_unavailable_after_recent_failure(
    api_client, isolated_db, collect_env
) -> None:
    _seed_notice(isolated_db)
    _, result = collect_env
    result["value"] = "failed_recent"

    response = api_client.get(f"/api/v1/copilot/notices/{NOTICE_NO}/cards?ord={NOTICE_ORD}")

    assert response.status_code == 200
    risk = _risk_card(response.json())
    assert risk["status"] == "unavailable"
    assert risk["items"][0]["text"] == UNAVAILABLE_TEXT


def test_cards_endpoint_keeps_response_when_collection_raises(
    api_client, isolated_db, monkeypatch
) -> None:
    _seed_notice(isolated_db)

    def _boom(*args: Any, **kwargs: Any) -> str:
        raise RuntimeError("redis down")

    monkeypatch.setattr(_cards_module(), "request_collection", _boom, raising=False)

    response = api_client.get(f"/api/v1/copilot/notices/{NOTICE_NO}/cards?ord={NOTICE_ORD}")

    assert response.status_code == 200
    assert _risk_card(response.json())["status"] == "unavailable"


def test_cards_endpoint_does_not_request_when_stored(api_client, isolated_db, collect_env) -> None:
    _seed_notice(isolated_db)
    _seed_attachment(isolated_db, status=ATTACHMENT_STATUS_STORED)
    calls, _ = collect_env

    response = api_client.get(f"/api/v1/copilot/notices/{NOTICE_NO}/cards?ord={NOTICE_ORD}")

    assert response.status_code == 200
    assert _risk_card(response.json())["status"] == "ready"
    assert calls == []


def test_cards_endpoint_queues_real_trigger_once(api_client, isolated_db, monkeypatch) -> None:
    trigger = _collect_trigger()
    _seed_notice(isolated_db, attachments=1)
    conn = FakeRedisConnection()
    queued: list[tuple[str, str]] = []
    monkeypatch.setattr(
        trigger,
        "_enqueue_collect_job",
        lambda no, ord_: queued.append((no, ord_)) or True,
    )
    app.dependency_overrides[trigger.get_collect_redis] = lambda: conn
    try:
        first = api_client.get(f"/api/v1/copilot/notices/{NOTICE_NO}/cards?ord={NOTICE_ORD}")
        second = api_client.get(f"/api/v1/copilot/notices/{NOTICE_NO}/cards?ord={NOTICE_ORD}")
    finally:
        app.dependency_overrides.pop(trigger.get_collect_redis, None)

    assert _risk_card(first.json())["status"] == "collecting"
    assert _risk_card(second.json())["status"] == "collecting"
    assert queued == [(NOTICE_NO, NOTICE_ORD)]


def test_chips_bulk_path_does_not_request_collection(api_client, isolated_db, collect_env) -> None:
    _seed_notice(isolated_db)
    calls, _ = collect_env

    response = api_client.post(
        "/api/v1/copilot/chips",
        json={"notices": [{"no": NOTICE_NO, "ord": NOTICE_ORD}]},
    )

    assert response.status_code == 200
    assert response.json()["notices"][0]["found"] is True
    assert calls == []


# --------------------------------------------------------------------------- #
# Arq 작업과 크론
# --------------------------------------------------------------------------- #


def test_task_collects_then_analyzes_and_releases_lock(isolated_db, monkeypatch) -> None:
    from types import SimpleNamespace

    from src.app.services.attachments import store as store_module
    from src.app.services.copilot import risk_findings as findings_module
    from src.tasks import scheduled_tasks

    task = getattr(scheduled_tasks, "collect_and_analyze_notice", None)
    assert task is not None, "collect_and_analyze_notice 작업이 없습니다."
    _seed_notice(isolated_db)

    order: list[str] = []

    def _fake_collect(session: Any, **kwargs: Any) -> Any:
        order.append("collect")
        return SimpleNamespace(stored=(1,), failed=(), skipped=())

    def _fake_analyze(session: Any, **kwargs: Any) -> list[Any]:
        order.append("analyze")
        return []

    monkeypatch.setattr(store_module, "collect_notice", _fake_collect)
    monkeypatch.setattr(findings_module, "analyze_notice", _fake_analyze)
    monkeypatch.setattr(scheduled_tasks, "SessionLocal", lambda: isolated_db)
    redis = _AsyncRedis()

    outcome = asyncio.run(task({"redis": redis}, NOTICE_NO, NOTICE_ORD))

    assert order == ["collect", "analyze"]
    assert outcome["status"] == "success"
    assert outcome["stored"] == 1
    trigger = _collect_trigger()
    assert redis.deleted == [
        trigger.lock_key(NOTICE_NO, NOTICE_ORD),
        trigger.failed_key(NOTICE_NO, NOTICE_ORD),
    ]
    assert redis.values == {}


def test_task_marks_failed_when_nothing_stored(isolated_db, monkeypatch) -> None:
    from types import SimpleNamespace

    from src.app.services.attachments import store as store_module
    from src.app.services.copilot import risk_findings as findings_module
    from src.tasks import scheduled_tasks

    task = getattr(scheduled_tasks, "collect_and_analyze_notice", None)
    assert task is not None, "collect_and_analyze_notice 작업이 없습니다."
    _seed_notice(isolated_db)
    monkeypatch.setattr(
        store_module,
        "collect_notice",
        lambda session, **kwargs: SimpleNamespace(stored=(), failed=(1,), skipped=()),
    )
    monkeypatch.setattr(findings_module, "analyze_notice", lambda session, **kwargs: [])
    monkeypatch.setattr(scheduled_tasks, "SessionLocal", lambda: isolated_db)
    redis = _AsyncRedis()

    outcome = asyncio.run(task({"redis": redis}, NOTICE_NO, NOTICE_ORD))

    trigger = _collect_trigger()
    assert outcome["failed"] == 1
    assert redis.deleted == [trigger.lock_key(NOTICE_NO, NOTICE_ORD)]
    assert redis.values == {
        trigger.failed_key(NOTICE_NO, NOTICE_ORD): ("1", trigger.COLLECT_SHORT_FAILED_TTL_SECONDS)
    }


def test_task_suppresses_retry_when_nothing_stored_and_nothing_failed(
    isolated_db, monkeypatch
) -> None:
    """저장 0·실패 0(첨부 링크 없음)으로 끝나도 표시를 남겨 재등록을 막습니다."""
    from types import SimpleNamespace

    from src.app.services.attachments import store as store_module
    from src.app.services.copilot import risk_findings as findings_module
    from src.tasks import scheduled_tasks

    task = getattr(scheduled_tasks, "collect_and_analyze_notice", None)
    assert task is not None, "collect_and_analyze_notice 작업이 없습니다."
    _seed_notice(isolated_db, attachments=0)
    monkeypatch.setattr(
        store_module,
        "collect_notice",
        lambda session, **kwargs: SimpleNamespace(stored=(), failed=(), skipped=(1, 2)),
    )
    monkeypatch.setattr(findings_module, "analyze_notice", lambda session, **kwargs: [])
    monkeypatch.setattr(scheduled_tasks, "SessionLocal", lambda: isolated_db)
    redis = _AsyncRedis()

    outcome = asyncio.run(task({"redis": redis}, NOTICE_NO, NOTICE_ORD))

    trigger = _collect_trigger()
    failed = trigger.failed_key(NOTICE_NO, NOTICE_ORD)
    assert outcome["status"] == "success"
    assert outcome["stored"] == 0
    assert outcome["failed"] == 0
    assert redis.values == {failed: ("1", 86400)}
    assert trigger.lock_key(NOTICE_NO, NOTICE_ORD) not in redis.values


def test_task_marks_failed_then_request_does_not_reenqueue(isolated_db, monkeypatch) -> None:
    """작업이 예외로 끝나면 실패 표시를 남기고 잠금을 지우며, 다음 요청은 큐에 넣지 않습니다."""
    from src.app.services.attachments import store as store_module
    from src.app.services.copilot import risk_findings as findings_module
    from src.tasks import scheduled_tasks

    task = getattr(scheduled_tasks, "collect_and_analyze_notice", None)
    assert task is not None, "collect_and_analyze_notice 작업이 없습니다."
    _seed_notice(isolated_db)
    trigger = _collect_trigger()

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("download failed")

    analyzed: list[str] = []
    monkeypatch.setattr(store_module, "collect_notice", _boom)
    monkeypatch.setattr(
        findings_module,
        "analyze_notice",
        lambda session, **kwargs: analyzed.append("analyze") or [],
    )
    monkeypatch.setattr(scheduled_tasks, "SessionLocal", lambda: isolated_db)
    redis = _AsyncRedis()
    lock = trigger.lock_key(NOTICE_NO, NOTICE_ORD)
    redis.values[lock] = ("1", 900)

    outcome = asyncio.run(task({"redis": redis}, NOTICE_NO, NOTICE_ORD))

    failed = trigger.failed_key(NOTICE_NO, NOTICE_ORD)
    assert outcome["status"] == "failed"
    assert analyzed == []
    assert redis.values == {failed: ("1", 86400)}
    assert lock in redis.deleted
    assert lock not in redis.values

    queued: list[tuple[str, str]] = []
    monkeypatch.setattr(
        trigger,
        "_enqueue_collect_job",
        lambda no, ord_: queued.append((no, ord_)) or True,
    )
    result = trigger.request_collection(isolated_db, _SyncRedisView(redis), bid_ntce_no=NOTICE_NO)

    assert result == "failed_recent"
    assert queued == []


def test_task_success_clears_failed_marker(isolated_db, monkeypatch) -> None:
    """작업이 성공하면 이전 실패 표시를 지워 다시 수집할 수 있게 합니다."""
    from types import SimpleNamespace

    from src.app.services.attachments import store as store_module
    from src.app.services.copilot import risk_findings as findings_module
    from src.tasks import scheduled_tasks

    task = getattr(scheduled_tasks, "collect_and_analyze_notice", None)
    assert task is not None, "collect_and_analyze_notice 작업이 없습니다."
    _seed_notice(isolated_db)
    monkeypatch.setattr(
        store_module,
        "collect_notice",
        lambda session, **kwargs: SimpleNamespace(stored=(1,), failed=(), skipped=()),
    )
    monkeypatch.setattr(findings_module, "analyze_notice", lambda session, **kwargs: [])
    monkeypatch.setattr(scheduled_tasks, "SessionLocal", lambda: isolated_db)
    trigger = _collect_trigger()
    redis = _AsyncRedis()
    failed = trigger.failed_key(NOTICE_NO, NOTICE_ORD)
    redis.values[failed] = ("1", 86400)

    outcome = asyncio.run(task({"redis": redis}, NOTICE_NO, NOTICE_ORD))

    assert outcome["status"] == "success"
    assert failed not in redis.values
    assert failed in redis.deleted


def test_purge_task_uses_90_day_retention(isolated_db, monkeypatch) -> None:
    from src.app.services.attachments import store as store_module
    from src.tasks import scheduled_tasks

    task = getattr(scheduled_tasks, "attachment_purge_task", None)
    assert task is not None, "attachment_purge_task 작업이 없습니다."
    captured: dict[str, Any] = {}

    def _fake_purge(session: Any, **kwargs: Any) -> int:
        captured.update(kwargs)
        return 3

    monkeypatch.setattr(store_module, "purge_expired_files", _fake_purge)
    monkeypatch.setattr(scheduled_tasks, "SessionLocal", lambda: isolated_db)

    outcome = asyncio.run(task({}))

    assert captured["retention_days"] == 90
    assert outcome == {"status": "success", "purged": 3, "retention_days": 90}


def test_worker_registers_collection_task_and_weekly_purge_cron() -> None:
    from src.tasks import worker

    task = getattr(worker, "collect_and_analyze_notice", None)
    assert task is not None, "worker 가 수집 작업을 등록하지 않았습니다."

    purge_crons = [
        job
        for job in worker.WorkerSettings.cron_jobs
        if getattr(job, "coroutine", None) is getattr(worker, "attachment_purge_task", None)
    ]
    assert len(purge_crons) == 1, "첨부 정리 크론이 한 번 등록되어야 합니다."
    purge = purge_crons[0]
    assert purge.weekday == "sun"
    assert purge.hour == 4
    assert purge.minute == 40
    assert purge.run_at_startup is False


# --------------------------------------------------------------------------- #
# 화면 재조회
# --------------------------------------------------------------------------- #


def test_strategy_script_polls_collecting_card_limited_times() -> None:
    script = (
        Path(__file__).resolve().parents[1] / "src/app/static/js/copilot-strategy.js"
    ).read_text(encoding="utf-8")

    assert "COLLECT_POLL_DELAY_MS = 15000" in script
    assert "COLLECT_POLL_LIMIT = 8" in script
    assert "collecting" in script
    assert "잠시 뒤 새로고침하면 결과를 볼 수 있습니다" in script
    assert "innerHTML =" not in script
    assert "textContent" in script
    assert "'collecting'" in script
