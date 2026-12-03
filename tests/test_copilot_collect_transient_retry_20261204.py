"""02 카드 첨부 수집의 MySQL 일시 오류 재시도 시험.

동시 수집 중 MySQL 교착(1213)이나 잠금 대기 초과(1205)로 수집 작업이 한 번
실패하면 24시간 재시도 억제 표시가 남아, 첨부가 있는 공고가 하루 동안 수집
불가로 보였습니다. 일시 오류는 새 세션에서 짧게 다시 시도하고, 재시도까지
실패했을 때만 억제 표시를 짧게 두는지 고정합니다. 일시 오류가 아닌 예외와
저장 0건 종료는 지금처럼 24시간을 유지해야 합니다. 새 함수는 시험 함수 안에서
import 해서 기준 코드에서 수집 오류가 아니라 단언 실패로 드러나게 합니다.
SQLite 인메모리 DB 와 대역 Redis 만 씁니다.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from sqlalchemy.orm import sessionmaker

from src.app.core.timeutil import utcnow
from src.app.models.attachments import (
    ATTACHMENT_STATUS_STORED,
    BidAttachmentFile,
)
from src.app.models.bids import BidAnnouncement

INSTITUTION = "서울특별시교육청"
CATEGORY = "Servc"
NOTICE_NO = "R26BK00000042"
NOTICE_ORD = "000"

TRANSIENT_TTL_SECONDS = 15 * 60
DEFAULT_TTL_SECONDS = 24 * 60 * 60


class _AsyncRedis:
    """Arq 작업 쪽에서 쓰는 비동기 Redis 대역입니다."""

    def __init__(self) -> None:
        self.values: dict[str, tuple[Any, int | None]] = {}
        self.deleted: list[str] = []

    async def set(self, key: str, value: Any, ex: int | None = None) -> bool:
        self.values[key] = (value, ex)
        return True

    async def delete(self, *keys: str) -> int:
        self.deleted.extend(keys)
        removed = 0
        for key in keys:
            if self.values.pop(key, None) is not None:
                removed += 1
        return removed


def _collect_trigger() -> Any:
    from src.app.services.copilot import collect_trigger

    return collect_trigger


def _scheduled_tasks() -> Any:
    from src.tasks import scheduled_tasks

    return scheduled_tasks


def _mysql_operational_error(code: int) -> Exception:
    from sqlalchemy.exc import OperationalError

    return OperationalError("SELECT 1", {}, Exception(code, f"MySQL error {code}"))


def _seed_notice(db: Any) -> BidAnnouncement:
    now = utcnow()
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
        raw_data={"ntceSpecDocUrl1": "https://www.g2b.go.kr/att1.pdf"},
    )
    db.add(row)
    db.commit()
    return row


def _run_task(
    monkeypatch: Any,
    db: Any,
    outcomes: list[Any],
    *,
    partial_row: bool = False,
) -> tuple[dict[str, Any], int, list[float], _AsyncRedis]:

    from src.app.services.attachments import store as store_module
    from src.app.services.copilot import risk_findings as findings_module

    tasks = _scheduled_tasks()
    attempts: list[int] = []
    delays: list[float] = []
    session_factory = sessionmaker(bind=db.get_bind(), autocommit=False, autoflush=False)

    def fake_collect_notice(session: Any, **kwargs: Any) -> Any:
        attempts.append(1)
        outcome = outcomes[min(len(attempts) - 1, len(outcomes) - 1)]
        if isinstance(outcome, BaseException):
            if partial_row and len(attempts) == 1:
                session.add(
                    BidAttachmentFile(
                        bid_ntce_no=NOTICE_NO,
                        bid_ntce_ord=NOTICE_ORD,
                        seq=1,
                        file_name="공고문.pdf",
                        ext="pdf",
                        size=0,
                        sha256="",
                        status=ATTACHMENT_STATUS_STORED,
                        stored_path=None,
                        fetched_at=utcnow(),
                        error=None,
                    )
                )
                session.flush()
            raise outcome
        return outcome

    monkeypatch.setattr(store_module, "collect_notice", fake_collect_notice)
    monkeypatch.setattr(findings_module, "analyze_notice", lambda session, **kwargs: [])
    monkeypatch.setattr(tasks, "SessionLocal", session_factory)
    # 일시 오류 재시도 대기는 시험에서 0 으로 만듭니다. 기준 코드에는 이 함수가
    # 없으므로 raising=False 로 두어 수집 오류가 아니라 단언 실패로 드러납니다.
    monkeypatch.setattr(
        tasks,
        "_wait_before_collect_retry",
        lambda seconds: delays.append(seconds),
        raising=False,
    )

    task = getattr(tasks, "collect_and_analyze_notice", None)
    assert task is not None, "collect_and_analyze_notice 작업이 없습니다."
    redis = _AsyncRedis()
    outcome = asyncio.run(task({"redis": redis}, NOTICE_NO, NOTICE_ORD))
    return outcome, len(attempts), delays, redis


def test_first_deadlock_is_retried_then_succeeds(isolated_db, monkeypatch) -> None:
    """첫 시도 교착 1213 뒤 재시도가 성공하면 성공 결과만 남고 억제 표시가 없습니다."""
    from types import SimpleNamespace

    _seed_notice(isolated_db)
    outcome, attempts, delays, redis = _run_task(
        monkeypatch,
        isolated_db,
        [
            _mysql_operational_error(1213),
            SimpleNamespace(stored=(1,), failed=(), skipped=()),
        ],
        partial_row=True,
    )

    trigger = _collect_trigger()
    failed = trigger.failed_key(NOTICE_NO, NOTICE_ORD)
    lock = trigger.lock_key(NOTICE_NO, NOTICE_ORD)

    assert outcome["status"] == "success"
    assert outcome["stored"] == 1
    assert attempts == 2
    assert delays == [0.5]
    assert failed not in redis.values
    assert lock not in redis.values
    # 첫 시도가 남긴 부분 저장 행은 rollback 되어 남지 않아야 합니다.
    assert isolated_db.query(BidAttachmentFile).count() == 0


def test_persistent_deadlock_uses_short_suppression(isolated_db, monkeypatch) -> None:
    """교착 1213 이 재시도 뒤에도 남으면 24시간이 아니라 짧은 억제 표시를 둡니다."""
    _seed_notice(isolated_db)
    outcome, attempts, delays, redis = _run_task(
        monkeypatch,
        isolated_db,
        [_mysql_operational_error(1213)],
    )

    trigger = _collect_trigger()
    failed = trigger.failed_key(NOTICE_NO, NOTICE_ORD)
    lock = trigger.lock_key(NOTICE_NO, NOTICE_ORD)

    assert outcome["status"] == "failed"
    assert attempts == 3
    assert delays == [0.5, 1.0]
    assert redis.values[failed][0] == "1"
    assert redis.values[failed][1] == TRANSIENT_TTL_SECONDS
    assert lock not in redis.values


def test_persistent_lock_wait_timeout_uses_short_suppression(isolated_db, monkeypatch) -> None:
    """잠금 대기 초과 1205 도 같은 짧은 재시도와 짧은 억제 표시를 받습니다."""
    _seed_notice(isolated_db)
    outcome, attempts, _, redis = _run_task(
        monkeypatch,
        isolated_db,
        [_mysql_operational_error(1205)],
    )

    trigger = _collect_trigger()
    failed = trigger.failed_key(NOTICE_NO, NOTICE_ORD)

    assert outcome["status"] == "failed"
    assert attempts == 3
    assert redis.values[failed][1] == TRANSIENT_TTL_SECONDS


def test_non_transient_operational_error_is_not_retried(isolated_db, monkeypatch) -> None:
    """1054 처럼 일시 오류가 아닌 OperationalError 는 재시도 없이 24시간 억제입니다."""
    _seed_notice(isolated_db)
    outcome, attempts, delays, redis = _run_task(
        monkeypatch,
        isolated_db,
        [_mysql_operational_error(1054)],
    )

    trigger = _collect_trigger()
    failed = trigger.failed_key(NOTICE_NO, NOTICE_ORD)

    assert outcome["status"] == "failed"
    assert attempts == 1
    assert delays == []
    assert redis.values[failed][1] == DEFAULT_TTL_SECONDS


def test_generic_error_is_not_retried(isolated_db, monkeypatch) -> None:
    """일반 예외는 재시도하지 않고 24시간 억제 표시를 남깁니다."""
    _seed_notice(isolated_db)
    outcome, attempts, delays, redis = _run_task(
        monkeypatch,
        isolated_db,
        [RuntimeError("첨부 분석 실패")],
    )

    trigger = _collect_trigger()
    failed = trigger.failed_key(NOTICE_NO, NOTICE_ORD)

    assert outcome["status"] == "failed"
    assert attempts == 1
    assert delays == []
    assert redis.values[failed][1] == DEFAULT_TTL_SECONDS


def test_empty_collection_keeps_default_suppression(isolated_db, monkeypatch) -> None:
    """저장 0건 종료는 일시 오류가 아니므로 지금처럼 24시간 억제입니다."""
    from types import SimpleNamespace

    _seed_notice(isolated_db)
    outcome, attempts, _, redis = _run_task(
        monkeypatch,
        isolated_db,
        [SimpleNamespace(stored=(), failed=(), skipped=())],
    )

    trigger = _collect_trigger()
    failed = trigger.failed_key(NOTICE_NO, NOTICE_ORD)

    assert outcome["status"] == "success"
    assert attempts == 1
    assert redis.values[failed][1] == DEFAULT_TTL_SECONDS
