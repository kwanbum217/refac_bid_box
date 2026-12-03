"""부정당제재 백필·처분 유형·마감일 없음 판정 시험 (2026-12-03).

R-15 조사 5장의 F1(초기 30일 수집 누락), F2(문서명이 제재 구분으로 적재),
F3(마감일 없음이 오늘로 판정)을 고정한다. 외부 API 호출은 모두 대역으로
바꾸고, 새 모듈은 시험 함수 안에서 import 해 기준 코드에서 단언 실패로
드러나게 한다.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.app.core.db import Base
from src.app.core.timeutil import utcnow
from src.app.models.business import G2BSanction

USER_BIZNO = "1234567891"
OTHER_BIZNO = "1248100998"
NOTICE_NO = "R26BK00000001"
CLOSE_AT = datetime(2026, 12, 20, 18, 0, 0)
NOW = datetime(2026, 12, 1, 10, 0, 0)


def _load_backfill() -> Any:
    try:
        from scripts import backfill_sanctions
    except ImportError:
        return None
    return backfill_sanctions


def _new_session() -> sessionmaker:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine, tables=[G2BSanction.__table__])
    return sessionmaker(bind=engine, expire_on_commit=False)


def _sanction_item(
    *,
    bizno: str = USER_BIZNO,
    doc_name: str = "조달(계)-9513(2026. 11. 18.)",
    progress: str = "제재",
    start: str = "2026-01-01",
    end: str = "2027-01-01",
) -> dict[str, Any]:
    return {
        "bizno": bizno,
        "corpNm": "가상산업",
        "rsttBgnDate": start,
        "rsttEndDate": end,
        "unptRsttDocNm": doc_name,
        "rsttProgrsNm": progress,
        "lawordNm": "국가를 당사자로 하는 계약에 관한 법률",
        "lawordArtclClause": "제27조제1항",
        "ntfcnDt": "2026-11-12",
    }


def _fetch_items(items: list[dict[str, Any]]):
    from src.app.services.business.sanction_client import fetch_sanctions

    payload = {
        "response": {
            "header": {"resultCode": "00", "resultMsg": "정상"},
            "body": {
                "numOfRows": len(items),
                "pageNo": 1,
                "totalCount": len(items),
                "items": items,
            },
        }
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        return fetch_sanctions(
            client=client,
            service_key="unit-key",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
        )


def _fake_sanction():
    from src.app.services.business.sanction_client import Sanction

    return Sanction(
        bizno=USER_BIZNO,
        corp_name="가상산업",
        sanction_type="입찰참가자격 제한",
        start_date=date(2026, 1, 1),
        end_date=date(2027, 1, 1),
        reason="처분 문서: 조달(계)-9513",
        source_ref=f"{USER_BIZNO}:20260101:20261112",
    )


# --------------------------------------------------------------------------- #
# F1. 3년 초기 범위와 백필 명령
# --------------------------------------------------------------------------- #


def test_initial_lookback_covers_at_least_three_years() -> None:
    from src.tasks import scheduled_tasks

    assert scheduled_tasks.SANCTION_SYNC_INITIAL_LOOKBACK_DAYS >= 365 * 3


def test_default_backfill_start_is_three_years_back() -> None:
    backfill = _load_backfill()
    assert backfill is not None

    assert backfill.default_start_date(date(2026, 12, 3)) == date(2023, 12, 3)
    assert backfill.default_start_date(date(2024, 2, 29)) == date(2021, 2, 28)


def test_backfill_splits_period_into_windows() -> None:
    backfill = _load_backfill()
    assert backfill is not None

    windows = backfill.iter_windows(date(2026, 1, 1), date(2026, 7, 1), 90)

    assert windows == [
        (date(2026, 1, 1), date(2026, 3, 31)),
        (date(2026, 4, 1), date(2026, 6, 29)),
        (date(2026, 6, 30), date(2026, 7, 1)),
    ]


def test_backfill_dry_run_counts_without_db_and_throttles(monkeypatch) -> None:
    backfill = _load_backfill()
    assert backfill is not None
    calls: list[tuple[date, date]] = []
    sleeps: list[float] = []

    def fake_fetch(**kwargs):
        calls.append((kwargs["start_date"], kwargs["end_date"]))
        return [_fake_sanction()]

    def no_session():
        raise AssertionError("dry-run 은 세션을 만들면 안 됩니다")

    monkeypatch.setattr(backfill, "fetch_sanctions", fake_fetch)

    result = backfill.run_backfill(
        start_date=date(2026, 1, 1),
        end_date=date(2026, 7, 1),
        dry_run=True,
        window_days=90,
        service_key="unit-key",
        session_factory=no_session,
        sleep=sleeps.append,
    )

    assert result.windows == 3
    assert result.fetched == 3
    assert result.inserted == 0
    assert result.updated == 0
    assert len(calls) == 3
    assert sleeps == [1.0, 1.0]


def test_backfill_is_idempotent_and_records_coverage(monkeypatch) -> None:
    backfill = _load_backfill()
    assert backfill is not None
    from src.app.services.business import sanction_store

    factory = _new_session()
    monkeypatch.setattr(
        sanction_store,
        "fetch_sanctions",
        lambda **kwargs: [_fake_sanction()],
    )
    recorded: list[date] = []
    monkeypatch.setattr(backfill, "record_coverage_start", recorded.append)

    first = backfill.run_backfill(
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 31),
        service_key="unit-key",
        session_factory=factory,
        sleep=lambda seconds: None,
    )
    second = backfill.run_backfill(
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 31),
        service_key="unit-key",
        session_factory=factory,
        sleep=lambda seconds: None,
    )

    session = factory()
    try:
        rows = session.query(G2BSanction).all()
    finally:
        session.close()

    assert first.inserted == 1
    assert second.inserted == 0
    assert second.updated == 0
    assert len(rows) == 1
    assert rows[0].source_ref == f"{USER_BIZNO}:20260101:20261112"
    assert recorded == [date(2026, 1, 1), date(2026, 1, 1)]


def test_client_throttles_page_requests(monkeypatch) -> None:
    import inspect

    from src.app.services.business import sanction_client

    assert (
        "request_interval_seconds" in inspect.signature(sanction_client.fetch_sanctions).parameters
    )
    sleeps: list[float] = []
    monkeypatch.setattr(sanction_client, "_sleep", sleeps.append)
    pages = {
        1: [_sanction_item(bizno=USER_BIZNO)],
        2: [_sanction_item(bizno=OTHER_BIZNO)],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("pageNo", "1"))
        return httpx.Response(
            200,
            json={
                "response": {
                    "header": {"resultCode": "00"},
                    "body": {
                        "numOfRows": 1,
                        "pageNo": page,
                        "totalCount": 2,
                        "items": pages[page],
                    },
                }
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = sanction_client.fetch_sanctions(
            client=client,
            service_key="unit-key",
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
            page_size=1,
            request_interval_seconds=1.0,
        )

    assert len(result) == 2
    assert sleeps == [1.0]


def test_backfill_cli_accepts_dry_run(monkeypatch) -> None:
    import logging

    backfill = _load_backfill()
    assert backfill is not None
    captured: dict[str, Any] = {}

    def fake_run(**kwargs):
        captured.update(kwargs)
        return backfill.BackfillResult(windows=2, fetched=5, inserted=0, updated=0, dry_run=True)

    monkeypatch.setattr(backfill, "run_backfill", fake_run)

    code = backfill.main(["--start-date", "2024-01-01", "--end-date", "2024-06-30", "--dry-run"])

    assert code == 0
    assert captured["start_date"] == date(2024, 1, 1)
    assert captured["end_date"] == date(2024, 6, 30)
    assert captured["dry_run"] is True
    assert logging.getLogger("httpx").level == logging.WARNING


# --------------------------------------------------------------------------- #
# F2. 처분 유형 추출
# --------------------------------------------------------------------------- #


def test_sanction_type_extracts_disposition_from_real_document_names() -> None:
    items = _fetch_items(
        [
            _sanction_item(bizno="1234567891", doc_name="조달(계)-9513(2026. 11. 18.)"),
            _sanction_item(
                bizno="1234567892",
                doc_name="국방부 송무소청팀-8144(2026. 9. 7.) 입찰참가자격 제한처분 통보",
            ),
            _sanction_item(
                bizno="1234567893",
                doc_name=(
                    "국방부공고 제2026-373호(2026. 8. 25.) "
                    "공시송달서(부정당업자로서 입찰참가자격 제한처분)"
                ),
            ),
            _sanction_item(
                bizno="1234567894",
                doc_name=(
                    "서울특별시교육청 교육재정과-25684(2026.10.2.)"
                    "[부정당업자 입찰 참가자격 제한 처분 실시]"
                ),
            ),
            _sanction_item(bizno="1234567895", doc_name="20261029", progress=""),
        ]
    )

    assert [item.sanction_type for item in items] == [
        "제재",
        "입찰참가자격 제한",
        "입찰참가자격 제한",
        "입찰참가자격 제한",
        "부정당제재",
    ]
    assert items[0].reason is not None
    assert items[0].reason.startswith("처분 문서: 조달(계)-9513(2026. 11. 18.)")


def test_sanction_type_stays_within_column_limit() -> None:
    items = _fetch_items(
        [
            _sanction_item(bizno="1234567891", doc_name="문서-1", progress="가" * 60),
            _sanction_item(bizno="1234567892", doc_name="과징금 부과 처분", progress=""),
        ]
    )

    assert len(items[0].sanction_type) == 50
    assert items[1].sanction_type == "과징금"
    assert all(len(item.sanction_type) <= 50 for item in items)


# --------------------------------------------------------------------------- #
# F3. 마감일 없음과 수집 범위 안내
# --------------------------------------------------------------------------- #


def _notice_facts(judgment, *, bid_clse_dt: datetime | None, user_id: int):
    from src.app.services.copilot.summary import NoticeFacts

    return NoticeFacts(
        key=(NOTICE_NO, "000"),
        bid_ntce_nm="경비 용역",
        institution_name="서울특별시교육청",
        category="Servc",
        lwlt_rate=None,
        attachment_count=0,
        judgment=judgment,
        license_rows=(),
        region_rows=(),
        market=None,
        user_id=user_id,
        bid_clse_dt=bid_clse_dt,
    )


def _judgment_with_sanction_item():
    from src.app.services.copilot.qualification import QualificationJudgment

    return QualificationJudgment(
        verdict={"code": "GO_SCOPE", "label": "참여 가능", "level": "info"},
        items=[{"key": "sanction", "status": "unknown", "text": "", "evidence": []}],
        basis={},
        notices=[NOTICE_NO],
    )


def _seed_sanction_row(db) -> None:
    db.add(
        G2BSanction(
            bizno=USER_BIZNO,
            corp_name="가상산업",
            sanction_type="입찰참가자격 제한",
            start_date=date(2026, 1, 1),
            end_date=date(2027, 1, 1),
            reason="시험 데이터",
            source_ref=f"{USER_BIZNO}:20260101:20261112",
            fetched_at=utcnow(),
        )
    )
    db.commit()


def test_missing_close_date_is_unknown(isolated_db) -> None:
    from src.app.services.copilot import cards

    _seed_sanction_row(isolated_db)
    facts = _notice_facts(
        _judgment_with_sanction_item(),
        bid_clse_dt=None,
        user_id=1,
    )

    payload = cards.cards_for_facts(
        isolated_db,
        facts,
        now=NOW,
        stored_attachment=False,
        bizno_lookup=lambda session, user_id: USER_BIZNO,
    )

    qualification = next(card for card in payload["cards"] if card["card"] == "qualification")
    sanction = next(item for item in qualification["items"] if item["key"] == "sanction")
    assert sanction["status"] == "unknown"
    assert sanction["text"] == "공고 마감일이 없어 제재 기간을 비교할 수 없습니다"
    assert sanction["evidence"] == []


def test_ok_evidence_notes_collection_coverage(isolated_db, monkeypatch) -> None:
    from src.app.services.copilot import cards

    _seed_sanction_row(isolated_db)
    monkeypatch.setattr(cards, "get_coverage_start", lambda: date(2023, 12, 3), raising=False)
    facts = _notice_facts(
        _judgment_with_sanction_item(),
        bid_clse_dt=CLOSE_AT,
        user_id=1,
    )

    payload = cards.cards_for_facts(
        isolated_db,
        facts,
        now=NOW,
        stored_attachment=False,
        bizno_lookup=lambda session, user_id: OTHER_BIZNO,
    )

    qualification = next(card for card in payload["cards"] if card["card"] == "qualification")
    sanction = next(item for item in qualification["items"] if item["key"] == "sanction")
    assert sanction["status"] == "ok"
    assert sanction["text"] == "확인된 제재 없음(조달청 공개 정보 기준)"
    assert len(sanction["evidence"]) == 2
    assert sanction["evidence"][0]["value"] == "제재 이력 없음"
    assert "2023-12-03" in sanction["evidence"][1]["value"]
    assert "확인 불가" in sanction["evidence"][1]["value"]


def test_coverage_start_record_keeps_earliest(monkeypatch) -> None:
    from src.app.services.business import sanction_store

    assert hasattr(sanction_store, "record_coverage_start")
    assert hasattr(sanction_store, "get_coverage_start")
    stored: dict[str, Any] = {}

    class FakeCache:
        def get(self, key):
            return stored.get(key)

        def set(self, key, value, ttl):
            stored[key] = value

    monkeypatch.setattr(sanction_store, "cache", FakeCache())

    sanction_store.record_coverage_start(date(2024, 1, 1))
    sanction_store.record_coverage_start(date(2023, 12, 3))
    sanction_store.record_coverage_start(date(2024, 6, 1))

    assert sanction_store.get_coverage_start() == date(2023, 12, 3)
