"""02 카드 첨부 수집 재등록 순환 시험.

첨부를 하나도 저장하지 못하고 실패도 없이 끝난 수집 작업(저장 0, 실패 0)이
실패 표시를 남기지 않으면, 카드를 열 때마다 수집 작업이 다시 큐에 들어가 카드가
영원히 `collecting` 에 머뭅니다. 저장 0건 종료가 재시도 억제 표시를 남기고,
다음 카드 요청이 다시 큐에 넣지 않으며, 저장 1건 이상이면 억제하지 않는지
고정합니다. 새 함수는 시험 함수 안에서 import 해서 기준 코드에서 수집 오류가
아니라 단언 실패로 드러나게 합니다. SQLite 인메모리 DB 와 대역 Redis 만 씁니다.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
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

USER_LICENSE = "1164"
USER_REGION = "seoul"
INSTITUTION = "서울특별시교육청"
CATEGORY = "Servc"
NOTICE_NO = "R26BK00000041"
NOTICE_ORD = "000"


def _collect_trigger() -> Any:
    from src.app.services.copilot import collect_trigger

    return collect_trigger


def _scheduled_tasks() -> Any:
    from src.tasks import scheduled_tasks

    return scheduled_tasks


@pytest.fixture
def api_client(isolated_db):
    user = CustomUser(
        username="copilot-requeue",
        password=make_password("pw-requeue-1234"),
        email="copilot-requeue@example.com",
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

    def client(self) -> Any:
        return _SyncRedisView(self)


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


def _seed_notice(db: Any, *, attachments: int = 1) -> BidAnnouncement:
    now = utcnow()
    raw_data: dict[str, Any] = {}
    for number in range(1, attachments + 1):
        raw_data[f"ntceSpecDocUrl{number}"] = f"https://www.g2b.go.kr/att{number}.pdf"
    row = BidAnnouncement(
        bid_ntce_no=NOTICE_NO,
        bid_ntce_ord=NOTICE_ORD,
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


def _seed_stored_attachment(db: Any, *, seq: int = 1) -> BidAttachmentFile:
    row = BidAttachmentFile(
        bid_ntce_no=NOTICE_NO,
        bid_ntce_ord=NOTICE_ORD,
        seq=seq,
        file_name="공고문.pdf",
        ext="pdf",
        size=0,
        sha256="",
        status=ATTACHMENT_STATUS_STORED,
        stored_path=None,
        fetched_at=utcnow(),
        error=None,
    )
    db.add(row)
    db.commit()
    return row


def _run_task(monkeypatch: Any, db: Any, collected: Any, redis: _AsyncRedis) -> dict[str, Any]:
    from src.app.services.attachments import store as store_module
    from src.app.services.copilot import risk_findings as findings_module

    tasks = _scheduled_tasks()
    task = getattr(tasks, "collect_and_analyze_notice", None)
    assert task is not None, "collect_and_analyze_notice 작업이 없습니다."
    monkeypatch.setattr(store_module, "collect_notice", lambda session, **kwargs: collected)
    monkeypatch.setattr(findings_module, "analyze_notice", lambda session, **kwargs: [])
    monkeypatch.setattr(tasks, "SessionLocal", lambda: db)
    # 일시 DB 오류 재시도 대기가 시험 시간을 끌지 않게 0 으로 만듭니다.
    monkeypatch.setattr(tasks, "_wait_before_collect_retry", lambda seconds: None, raising=False)
    return asyncio.run(task({"redis": redis}, NOTICE_NO, NOTICE_ORD))


def _assert_not_requeued(db: Any, monkeypatch: Any, redis: _AsyncRedis) -> None:
    trigger = _collect_trigger()
    queued: list[tuple[str, str]] = []
    monkeypatch.setattr(
        trigger,
        "_enqueue_collect_job",
        lambda no, ord_: queued.append((no, ord_)) or True,
    )

    result = trigger.request_collection(db, redis, bid_ntce_no=NOTICE_NO, bid_ntce_ord=NOTICE_ORD)

    assert result == "failed_recent"
    assert queued == []


def test_task_suppresses_retry_when_items_are_only_skipped(isolated_db, monkeypatch) -> None:
    """저장 0·실패 0·건너뜀 N 으로 끝나도 다음 카드 요청은 다시 큐에 넣지 않습니다."""
    from types import SimpleNamespace

    _seed_notice(isolated_db)
    redis = _AsyncRedis()
    outcome = _run_task(
        monkeypatch,
        isolated_db,
        SimpleNamespace(stored=(), failed=(), skipped=(1, 2, 3)),
        redis,
    )

    trigger = _collect_trigger()
    failed = trigger.failed_key(NOTICE_NO, NOTICE_ORD)
    lock = trigger.lock_key(NOTICE_NO, NOTICE_ORD)

    assert outcome["status"] == "success"
    assert outcome["stored"] == 0
    assert outcome["failed"] == 0
    assert redis.values.get(failed, (None, None))[0] == "1"
    assert redis.values[failed][1] == trigger.COLLECT_FAILED_TTL_SECONDS
    assert redis.values[failed][1] == 24 * 60 * 60
    assert lock not in redis.values
    _assert_not_requeued(isolated_db, monkeypatch, redis)


def test_task_suppresses_retry_when_notice_has_no_attachment_links(
    isolated_db, monkeypatch
) -> None:
    """첨부 링크가 아예 없어 저장 0·실패 0·건너뜀 0 이어도 억제 표시를 남깁니다."""
    from types import SimpleNamespace

    _seed_notice(isolated_db, attachments=0)
    redis = _AsyncRedis()
    outcome = _run_task(
        monkeypatch,
        isolated_db,
        SimpleNamespace(stored=(), failed=(), skipped=()),
        redis,
    )

    trigger = _collect_trigger()
    failed = trigger.failed_key(NOTICE_NO, NOTICE_ORD)

    assert outcome["status"] == "success"
    assert outcome["stored"] == 0
    assert outcome["failed"] == 0
    assert failed in redis.values
    _assert_not_requeued(isolated_db, monkeypatch, redis)


def test_task_suppresses_retry_when_notice_is_missing(isolated_db, monkeypatch) -> None:
    """공고를 찾지 못한 작업도 표시를 남겨 다음 요청이 다시 큐에 넣지 않습니다."""
    from types import SimpleNamespace

    redis = _AsyncRedis()
    outcome = _run_task(
        monkeypatch,
        isolated_db,
        SimpleNamespace(stored=(), failed=(), skipped=()),
        redis,
    )

    trigger = _collect_trigger()
    failed = trigger.failed_key(NOTICE_NO, NOTICE_ORD)

    assert outcome["status"] == "not_found"
    assert failed in redis.values
    _assert_not_requeued(isolated_db, monkeypatch, redis)


def test_task_does_not_suppress_after_successful_store(isolated_db, monkeypatch) -> None:
    """저장 1건 이상이면 억제 표시를 남기지 않고 기존 표시도 지웁니다."""
    from types import SimpleNamespace

    _seed_notice(isolated_db)
    trigger = _collect_trigger()
    redis = _AsyncRedis()
    failed = trigger.failed_key(NOTICE_NO, NOTICE_ORD)
    lock = trigger.lock_key(NOTICE_NO, NOTICE_ORD)
    redis.values[failed] = ("1", trigger.COLLECT_FAILED_TTL_SECONDS)
    redis.values[lock] = ("1", trigger.COLLECT_LOCK_TTL_SECONDS)

    outcome = _run_task(
        monkeypatch,
        isolated_db,
        SimpleNamespace(stored=(1,), failed=(), skipped=(2,)),
        redis,
    )

    assert outcome["stored"] == 1
    assert failed not in redis.values
    assert lock not in redis.values


def test_cards_endpoint_reports_unavailable_after_empty_collection(
    api_client, isolated_db, monkeypatch
) -> None:
    """저장 0건으로 끝난 공고를 다시 열면 카드는 unavailable 로 끝납니다."""
    from types import SimpleNamespace

    _seed_notice(isolated_db)
    redis = _AsyncRedis()
    _run_task(
        monkeypatch,
        isolated_db,
        SimpleNamespace(stored=(), failed=(), skipped=(1,)),
        redis,
    )

    trigger = _collect_trigger()
    app.dependency_overrides[trigger.get_collect_redis] = lambda: redis
    try:
        response = api_client.get(f"/api/v1/copilot/notices/{NOTICE_NO}/cards?ord={NOTICE_ORD}")
    finally:
        app.dependency_overrides.pop(trigger.get_collect_redis, None)

    assert response.status_code == 200
    risk = next(card for card in response.json()["cards"] if card["card"] == "risk")
    assert risk["status"] == "unavailable"
    assert risk["items"][0]["text"] == "원문을 가져오지 못했습니다."


def test_stored_attachment_still_reports_ready(api_client, isolated_db) -> None:
    """저장된 첨부가 있는 공고는 억제 표시와 무관하게 ready 입니다."""
    _seed_notice(isolated_db)
    _seed_stored_attachment(isolated_db)

    response = api_client.get(f"/api/v1/copilot/notices/{NOTICE_NO}/cards?ord={NOTICE_ORD}")

    assert response.status_code == 200
    risk = next(card for card in response.json()["cards"] if card["card"] == "risk")
    assert risk["status"] == "ready"
    assert risk["status"] != "unavailable"


def test_failed_attachment_rows_still_suppress_retry(isolated_db, monkeypatch) -> None:
    """첨부 행이 모두 실패로 남으면 표시가 없어도 다시 큐에 넣지 않습니다."""
    from types import SimpleNamespace

    _seed_notice(isolated_db)
    row = BidAttachmentFile(
        bid_ntce_no=NOTICE_NO,
        bid_ntce_ord=NOTICE_ORD,
        seq=1,
        file_name="공고문.pdf",
        ext="pdf",
        size=0,
        sha256="",
        status=ATTACHMENT_STATUS_FAILED,
        stored_path=None,
        fetched_at=None,
        error="내려받기 실패",
    )
    isolated_db.add(row)
    isolated_db.commit()
    redis = _AsyncRedis()
    _run_task(
        monkeypatch,
        isolated_db,
        SimpleNamespace(stored=(), failed=(1,), skipped=()),
        redis,
    )

    _assert_not_requeued(isolated_db, monkeypatch, redis)
