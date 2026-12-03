"""02 독소조항 카드의 재시도 억제 안내 시험.

24시간 재시도 억제 중인 공고(첨부를 하나도 저장하지 못한 공고)와 Redis·큐
일시 장애를 구분하는지 고정합니다. 억제 중이면 재시도 예정 시각(KST)과 첨부
부재 가능성을 안내하고 `retry_after` 를 덧붙이며, 억제 표시가 없거나 TTL 을 읽을
수 없으면 기존 문구를 그대로 둡니다. 공개 진입점 `load_cards` 로만 확인하고
SQLite 인메모리 DB 와 대역 Redis 만 씁니다.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from src.app.core.security import make_password
from src.app.core.timeutil import utcnow
from src.app.models.accounts import CustomUser
from src.app.models.attachments import ATTACHMENT_STATUS_STORED, BidAttachmentFile
from src.app.models.bids import BidAnnouncement
from src.app.services.bid_preferences import save_bid_preferences
from tests.fake_redis import FakeRedisConnection

USER_LICENSE = "1164"
USER_REGION = "seoul"
INSTITUTION = "서울특별시교육청"
CATEGORY = "Servc"
NOTICE_NO = "R26BK00000041"
NOTICE_ORD = "000"
KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 4, 0, 7, 0, tzinfo=KST)

UNAVAILABLE_TEXT = "원문을 가져오지 못했습니다."
UNAVAILABLE_NOTICE = "최근 수집 시도가 실패했습니다. 잠시 뒤 다시 확인해 주세요."
SUPPRESSED_NOTICE_TEMPLATE = (
    "첨부 원문을 가져오지 못해 분석하지 못했습니다. {retry} 이후 다시 시도합니다. "
    "공고에 첨부가 없으면 분석할 원문이 없습니다."
)


class SuppressionRedisClient:
    """SET NX·GET·DELETE·TTL 만 재현하는 대역입니다."""

    def __init__(self) -> None:
        self._store: dict[str, tuple[Any, int | None]] = {}
        self.ttl_calls: list[str] = []

    def set(
        self,
        key: str,
        value: Any,
        ex: int | None = None,
        nx: bool = False,
        xx: bool = False,
    ) -> bool | None:
        exists = key in self._store
        if nx and exists:
            return None
        if xx and not exists:
            return None
        self._store[key] = (value, ex)
        return True

    def get(self, key: str) -> Any:
        item = self._store.get(key)
        return None if item is None else item[0]

    def delete(self, *keys: str) -> int:
        return sum(1 for key in keys if self._store.pop(key, None) is not None)

    def ttl(self, key: str) -> int:
        self.ttl_calls.append(key)
        item = self._store.get(key)
        if item is None:
            return -2
        ex = item[1]
        return -1 if ex is None else int(ex)


class BrokenRedisClient:
    """Redis 일시 장애를 흉내 내 모든 호출이 예외로 끝납니다."""

    def set(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("redis down")

    def get(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("redis down")

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("redis down")

    def ttl(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("redis down")


def _collect_trigger() -> Any:
    from src.app.services.copilot import collect_trigger

    return collect_trigger


def _load_cards(db: Any, redis: Any, user_id: int) -> dict[str, Any]:
    from src.app.services.copilot.cards import load_cards

    return load_cards(
        db,
        NOTICE_NO,
        NOTICE_ORD,
        user_id=user_id,
        now=NOW,
        redis=redis,
        bizno_lookup=lambda session, user_id: None,
    )


def _risk_card(payload: dict[str, Any]) -> dict[str, Any]:
    return next(card for card in payload["cards"] if card["card"] == "risk")


def _seed_notice(db: Any, *, attachments: int = 1) -> None:
    now = utcnow()
    raw_data: dict[str, Any] = {}
    for number in range(1, attachments + 1):
        raw_data[f"ntceSpecDocUrl{number}"] = f"https://www.g2b.go.kr/att{number}.pdf"
    db.add(
        BidAnnouncement(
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
    )
    db.commit()


def _seed_stored_attachment(db: Any) -> None:
    db.add(
        BidAttachmentFile(
            bid_ntce_no=NOTICE_NO,
            bid_ntce_ord=NOTICE_ORD,
            seq=1,
            file_name="공고문.pdf",
            ext="pdf",
            size=0,
            sha256="",
            status=ATTACHMENT_STATUS_STORED,
        )
    )
    db.commit()


@pytest.fixture
def user_id(isolated_db):
    user = CustomUser(
        username="copilot-suppressed",
        password=make_password("pw-suppressed-1234"),
        email="copilot-suppressed@example.com",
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
    return user.id


def test_suppressed_notice_reports_retry_time_and_missing_attachment(
    isolated_db, user_id, monkeypatch
) -> None:
    """억제 표시와 남은 TTL 이 있으면 예정 시각과 첨부 부재 가능성을 안내합니다."""
    trigger = _collect_trigger()
    monkeypatch.setattr(trigger, "_enqueue_collect_job", lambda no, ord_: True)
    _seed_notice(isolated_db)
    conn = FakeRedisConnection(SuppressionRedisClient())
    conn.client().set(trigger.failed_key(NOTICE_NO, NOTICE_ORD), "1", ex=3600)

    payload = _load_cards(isolated_db, conn, user_id)

    risk = _risk_card(payload)
    expected = NOW + timedelta(seconds=3600)
    assert risk["status"] == "unavailable"
    assert risk["items"][0]["text"] == UNAVAILABLE_TEXT
    assert risk["notices"] == [
        SUPPRESSED_NOTICE_TEMPLATE.format(retry=expected.strftime("%Y-%m-%d %H:%M(KST)"))
    ]
    assert risk["retry_after"] == expected.isoformat(timespec="seconds")
    assert risk["retry_after"].endswith("+09:00")


def test_no_suppression_marker_keeps_existing_notice(isolated_db, user_id, monkeypatch) -> None:
    """억제 표시 없이 큐 등록이 실패하면 기존 문구를 유지하고 retry_after 를 넣지 않습니다."""
    trigger = _collect_trigger()
    monkeypatch.setattr(trigger, "_enqueue_collect_job", lambda no, ord_: False)
    _seed_notice(isolated_db)
    client = SuppressionRedisClient()
    conn = FakeRedisConnection(client)

    payload = _load_cards(isolated_db, conn, user_id)

    risk = _risk_card(payload)
    assert risk["status"] == "unavailable"
    assert risk["notices"] == [UNAVAILABLE_NOTICE]
    assert "retry_after" not in risk
    assert client.ttl_calls == [trigger.failed_key(NOTICE_NO, NOTICE_ORD)]


def test_redis_failure_keeps_card_response(isolated_db, user_id) -> None:
    """Redis 예외는 카드 응답을 깨뜨리지 않고 기존 문구로 물러납니다(fail-open)."""
    _seed_notice(isolated_db)
    conn = FakeRedisConnection(BrokenRedisClient())

    payload = _load_cards(isolated_db, conn, user_id)

    risk = _risk_card(payload)
    assert len(payload["cards"]) == 3
    assert risk["status"] == "unavailable"
    assert risk["notices"] == [UNAVAILABLE_NOTICE]
    assert "retry_after" not in risk


def test_collecting_and_ready_cards_are_unchanged(isolated_db, user_id, monkeypatch) -> None:
    """수집 중·분석 완료 카드는 새 안내와 retry_after 의 영향을 받지 않습니다."""
    trigger = _collect_trigger()
    monkeypatch.setattr(trigger, "_enqueue_collect_job", lambda no, ord_: True)
    _seed_notice(isolated_db)
    collecting_client = SuppressionRedisClient()
    collecting = _risk_card(
        _load_cards(isolated_db, FakeRedisConnection(collecting_client), user_id)
    )
    assert collecting["status"] == "collecting"
    assert "retry_after" not in collecting

    _seed_stored_attachment(isolated_db)
    ready = _risk_card(
        _load_cards(isolated_db, FakeRedisConnection(SuppressionRedisClient()), user_id)
    )
    assert ready["status"] == "ready"
    assert "retry_after" not in ready
