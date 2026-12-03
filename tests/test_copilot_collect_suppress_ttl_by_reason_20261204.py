"""02 카드 첨부 수집 실패 사유별 재시도 억제 TTL 시험.

저장 0건 종료면 원인과 무관하게 24시간 재시도를 막아, 내려받기·추출이 일시적으로
실패한 공고도 하루 동안 02 카드가 unavailable 로 남았습니다. 첫 실패 사유별로
억제 기간을 나누는지 고정합니다.

| 결과 | 억제 TTL |
| --- | --- |
| status 가 not_found | 24시간 |
| 첨부 링크가 0개(stored=failed=skipped=0) | 24시간 |
| stored=0, failed>0 (내려받기·추출 실패) | 1시간 |
| stored=0, failed=0, skipped>0 (전부 건너뜀) | 24시간 |
| 그 밖에 status 가 success 가 아닌 값 | 1시간 |
| stored>0 | 억제하지 않음 |

새 함수는 시험 함수 안에서 꺼내 기준 코드에서 수집 오류가 아니라 단언 실패로
드러나게 합니다. SQLite 인메모리 DB 와 대역 Redis 만 씁니다.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from sqlalchemy.orm import sessionmaker

from src.app.core.timeutil import utcnow
from src.app.models.bids import BidAnnouncement

INSTITUTION = "서울특별시교육청"
CATEGORY = "Servc"
NOTICE_NO = "R26BK00000043"
NOTICE_ORD = "000"

SHORT_TTL_SECONDS = 60 * 60
LONG_TTL_SECONDS = 24 * 60 * 60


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


def _suppress_ttl() -> Any:
    trigger = _collect_trigger()
    function = getattr(trigger, "suppress_ttl_seconds", None)
    assert function is not None, "suppress_ttl_seconds 함수가 없습니다."
    return function


def _short_ttl_constant() -> int:
    trigger = _collect_trigger()
    value = getattr(trigger, "COLLECT_SHORT_FAILED_TTL_SECONDS", None)
    assert value is not None, "COLLECT_SHORT_FAILED_TTL_SECONDS 상수가 없습니다."
    return int(value)


def _scheduled_tasks() -> Any:
    from src.tasks import scheduled_tasks

    return scheduled_tasks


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
    *,
    stored: int = 0,
    failed: int = 0,
    skipped: int = 0,
) -> tuple[dict[str, Any], _AsyncRedis]:
    from types import SimpleNamespace

    from src.app.services.attachments import store as store_module
    from src.app.services.copilot import risk_findings as findings_module

    tasks = _scheduled_tasks()
    task = getattr(tasks, "collect_and_analyze_notice", None)
    assert task is not None, "collect_and_analyze_notice 작업이 없습니다."
    session_factory = sessionmaker(bind=db.get_bind(), autocommit=False, autoflush=False)
    collected = SimpleNamespace(
        stored=tuple(range(stored)),
        failed=tuple(range(failed)),
        skipped=tuple(range(skipped)),
    )
    monkeypatch.setattr(store_module, "collect_notice", lambda session, **kwargs: collected)
    monkeypatch.setattr(findings_module, "analyze_notice", lambda session, **kwargs: [])
    monkeypatch.setattr(tasks, "SessionLocal", session_factory)
    monkeypatch.setattr(tasks, "_wait_before_collect_retry", lambda seconds: None, raising=False)

    redis = _AsyncRedis()
    outcome = asyncio.run(task({"redis": redis}, NOTICE_NO, NOTICE_ORD))
    return outcome, redis


def test_short_ttl_constant_is_one_hour() -> None:
    """단기 억제 기간 상수는 1시간(3600초)입니다."""
    assert _short_ttl_constant() == SHORT_TTL_SECONDS


def test_not_found_keeps_long_suppression() -> None:
    """공고를 찾지 못한 결과는 24시간 억제합니다."""
    ttl = _suppress_ttl()({"status": "not_found", "stored": 0, "failed": 0, "skipped": 0})
    assert ttl == LONG_TTL_SECONDS


def test_no_attachment_links_keeps_long_suppression() -> None:
    """첨부 링크가 0개라 아무 시도도 없었으면 24시간 억제합니다."""
    ttl = _suppress_ttl()({"status": "success", "stored": 0, "failed": 0, "skipped": 0})
    assert ttl == LONG_TTL_SECONDS


def test_download_or_extract_failure_uses_short_suppression() -> None:
    """저장 0건에 실패가 있으면 1시간만 억제하고 곧 다시 시도합니다."""
    ttl = _suppress_ttl()({"status": "success", "stored": 0, "failed": 2, "skipped": 1})
    assert ttl == SHORT_TTL_SECONDS


def test_all_skipped_keeps_long_suppression() -> None:
    """전부 건너뜀(형식 미지원·크기 초과)이면 24시간 억제합니다."""
    ttl = _suppress_ttl()({"status": "success", "stored": 0, "failed": 0, "skipped": 3})
    assert ttl == LONG_TTL_SECONDS


def test_other_failure_status_uses_short_suppression() -> None:
    """success 가 아닌 그 밖의 상태는 1시간만 억제합니다."""
    ttl = _suppress_ttl()({"status": "failed", "stored": 0, "failed": 0, "skipped": 2})
    assert ttl == SHORT_TTL_SECONDS


def test_stored_attachments_are_not_suppressed() -> None:
    """저장된 첨부가 1건이라도 있으면 억제하지 않습니다."""
    assert _suppress_ttl()({"status": "success", "stored": 1, "failed": 2, "skipped": 0}) is None


def test_should_suppress_retry_matches_ttl_policy() -> None:
    """억제 여부 판단은 TTL 정책과 일관됩니다(저장 0건은 모두 억제)."""
    trigger = _collect_trigger()
    policy = _suppress_ttl()
    cases = [
        {"status": "success", "stored": 0, "failed": 1, "skipped": 0},
        {"status": "success", "stored": 0, "failed": 0, "skipped": 1},
        {"status": "success", "stored": 0, "failed": 0, "skipped": 0},
        {"status": "not_found", "stored": 0, "failed": 0, "skipped": 0},
        {"status": "failed", "stored": 0, "failed": 0, "skipped": 0},
    ]
    for case in cases:
        assert policy(case) is not None
        assert trigger.should_suppress_retry(case) is True


def test_task_records_short_ttl_when_downloads_fail(isolated_db, monkeypatch) -> None:
    """작업 함수가 내려받기·추출 실패 결과에 1시간 TTL 을 넘깁니다."""
    _seed_notice(isolated_db)
    outcome, redis = _run_task(monkeypatch, isolated_db, failed=2)

    trigger = _collect_trigger()
    failed = trigger.failed_key(NOTICE_NO, NOTICE_ORD)

    assert outcome["status"] == "success"
    assert outcome["stored"] == 0
    assert redis.values[failed][0] == "1"
    assert redis.values[failed][1] == _short_ttl_constant()


def test_task_keeps_long_ttl_when_all_items_skipped(isolated_db, monkeypatch) -> None:
    """작업 함수가 전부 건너뛴 결과에는 24시간 TTL 을 넘깁니다."""
    _seed_notice(isolated_db)
    outcome, redis = _run_task(monkeypatch, isolated_db, skipped=3)

    trigger = _collect_trigger()
    failed = trigger.failed_key(NOTICE_NO, NOTICE_ORD)

    assert outcome["status"] == "success"
    assert redis.values[failed][1] == LONG_TTL_SECONDS


def test_task_keeps_long_ttl_when_there_are_no_attachments(isolated_db, monkeypatch) -> None:
    """첨부 링크가 0개인 결과에는 24시간 TTL 을 넘깁니다."""
    _seed_notice(isolated_db)
    outcome, redis = _run_task(monkeypatch, isolated_db)

    trigger = _collect_trigger()
    failed = trigger.failed_key(NOTICE_NO, NOTICE_ORD)

    assert outcome["status"] == "success"
    assert redis.values[failed][1] == LONG_TTL_SECONDS
