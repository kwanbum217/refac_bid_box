"""4단계 부정당 제재 수집·저장·판정 조회와 일일 크론 시험.

조달청 API 응답은 httpx.MockTransport 로 대체하고, DB 는 테이블 두 개만 가진
인메모리 SQLite 를 씁니다. 운영 DB, Redis, 네트워크는 쓰지 않습니다.
새 심볼은 기준 코드에서 수집 오류가 나지 않도록 각 시험 함수 안에서 import 합니다.
"""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
from typing import Any

import httpx
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.app.core.db import Base
from src.app.core.timeutil import kst_now, kst_today, utcnow
from src.app.models.business import G2BSanction
from src.app.models.schedule_run_log import ScheduleRunLog

VALID_BIZNO = "1234567891"
OTHER_VALID_BIZNO = "1248100998"


def _new_session(*tables: Any) -> sessionmaker:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine, tables=list(tables))
    return sessionmaker(bind=engine, expire_on_commit=False)


def _sanction_item(
    bizno: str = VALID_BIZNO,
    *,
    start: str = "20260101",
    end: str | None = "20260630",
    corp_name: str = "한빛산업",
    doc_name: str = "부정당업자 제재",
    notice: str = "20251220",
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "bizno": bizno,
        "corpNm": corp_name,
        "rsttBgnDate": start,
        "unptRsttDocNm": doc_name,
        "lawordNm": "국가를 당사자로 하는 계약에 관한 법률",
        "lawordArtclClause": "제27조제1항",
        "ntfcnDt": notice,
    }
    if end is not None:
        item["rsttEndDate"] = end
    return item


def _handler(items: list[dict[str, Any]]):
    calls: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(dict(request.url.params))
        return httpx.Response(
            200,
            json={
                "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
                "body": {
                    "numOfRows": len(items),
                    "pageNo": 1,
                    "totalCount": len(items),
                    "items": {"item": items},
                },
            },
        )

    return handler, calls


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


# ============================================================================
# 1. 수집·저장
# ============================================================================


def test_ingest_inserts_new_sanctions() -> None:
    from src.app.services.business.sanction_store import (
        INGEST_STATUS_SUCCESS,
        ingest_sanctions,
    )

    factory = _new_session(G2BSanction.__table__)
    handler, calls = _handler([_sanction_item(), _sanction_item(OTHER_VALID_BIZNO)])

    with _client(handler) as client:
        session = factory()
        try:
            result = ingest_sanctions(
                session,
                client=client,
                service_key="unit-key",
                start_date=date(2026, 1, 1),
                end_date=date(2026, 1, 31),
            )
            rows = session.query(G2BSanction).order_by(G2BSanction.id).all()
        finally:
            session.close()

    assert result.status == INGEST_STATUS_SUCCESS
    assert (result.fetched, result.inserted, result.updated) == (2, 2, 0)
    assert len(calls) == 1
    assert [row.bizno for row in rows] == [VALID_BIZNO, OTHER_VALID_BIZNO]
    assert rows[0].source_ref == f"{VALID_BIZNO}:20260101:20251220"
    assert rows[0].end_date == date(2026, 6, 30)
    assert rows[0].reason == (
        "처분 문서: 부정당업자 제재 국가를 당사자로 하는 계약에 관한 법률 제27조제1항"
    )


def test_ingest_updates_changed_columns_only_and_keeps_one_row() -> None:
    from src.app.services.business.sanction_store import ingest_sanctions

    factory = _new_session(G2BSanction.__table__)
    first_handler, _ = _handler([_sanction_item(end="20260630")])
    second_handler, _ = _handler([_sanction_item(end="20261231", corp_name="한빛산업(주)")])

    session = factory()
    try:
        with _client(first_handler) as client:
            ingest_sanctions(
                session,
                client=client,
                service_key="unit-key",
                start_date=date(2026, 1, 1),
                end_date=date(2026, 1, 31),
            )
        with _client(second_handler) as client:
            result = ingest_sanctions(
                session,
                client=client,
                service_key="unit-key",
                start_date=date(2026, 1, 1),
                end_date=date(2026, 1, 31),
            )
        rows = session.query(G2BSanction).all()
    finally:
        session.close()

    assert (result.fetched, result.inserted, result.updated) == (1, 0, 1)
    assert len(rows) == 1
    assert rows[0].corp_name == "한빛산업(주)"
    assert rows[0].end_date == date(2026, 12, 31)


def test_ingest_keeps_rows_missing_from_later_response() -> None:
    from src.app.services.business.sanction_store import ingest_sanctions

    factory = _new_session(G2BSanction.__table__)
    both_handler, _ = _handler(
        [_sanction_item(), _sanction_item(start="20260201", notice="20260101")]
    )
    one_handler, _ = _handler([_sanction_item()])

    session = factory()
    try:
        with _client(both_handler) as client:
            ingest_sanctions(
                session,
                client=client,
                service_key="unit-key",
                start_date=date(2026, 1, 1),
                end_date=date(2026, 2, 28),
            )
        with _client(one_handler) as client:
            result = ingest_sanctions(
                session,
                client=client,
                service_key="unit-key",
                start_date=date(2026, 2, 1),
                end_date=date(2026, 2, 28),
            )
        rows = session.query(G2BSanction).all()
    finally:
        session.close()

    assert result.fetched == 1
    assert len(rows) == 2
    assert {row.start_date for row in rows} == {date(2026, 1, 1), date(2026, 2, 1)}


def test_ingest_blank_key_makes_no_http_call() -> None:
    from src.app.services.business.sanction_store import (
        INGEST_STATUS_DISABLED,
        ingest_sanctions,
    )

    factory = _new_session(G2BSanction.__table__)
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise AssertionError("키가 비어 있는데 HTTP 를 호출했습니다.")

    session = factory()
    try:
        with _client(handler) as client:
            result = ingest_sanctions(
                session,
                client=client,
                service_key="  ",
                start_date=date(2026, 1, 1),
                end_date=date(2026, 1, 31),
            )
        count = session.query(G2BSanction).count()
    finally:
        session.close()

    assert calls == []
    assert result.status == INGEST_STATUS_DISABLED
    assert (result.fetched, result.inserted, result.updated) == (0, 0, 0)
    assert count == 0


def test_ingest_lookup_query_count_does_not_grow_per_row() -> None:
    from src.app.services.business.sanction_store import ingest_sanctions

    factory = _new_session(G2BSanction.__table__)
    engine = factory.kw["bind"]
    statements: list[str] = []

    def _record(conn, cursor, statement, parameters, context, executemany) -> None:
        if "FROM g2b_sanctions" in statement:
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", _record)

    base = date(2020, 1, 1)
    items = [
        _sanction_item(
            start=f"{base + timedelta(days=index):%Y%m%d}",
            notice="20250101",
        )
        for index in range(2500)
    ]
    handler, _ = _handler(items)

    session = factory()
    try:
        with _client(handler) as client:
            result = ingest_sanctions(
                session,
                client=client,
                service_key="unit-key",
                start_date=date(2020, 1, 1),
                end_date=date(2026, 12, 31),
            )
        event.remove(engine, "before_cursor_execute", _record)
        count = session.query(G2BSanction).count()
    finally:
        session.close()

    assert result.inserted == 2500
    assert count == 2500
    # 1,000건 단위 IN 조회이므로 2,500건이어도 SELECT 는 3회다.
    assert 1 <= len(statements) <= 3


# ============================================================================
# 2. 사업자번호 판정 조회
# ============================================================================


def _seed_sanction(session, *, bizno: str = VALID_BIZNO, **kwargs: Any) -> None:
    session.add(
        G2BSanction(
            bizno=bizno,
            corp_name=kwargs.get("corp_name", "한빛산업"),
            sanction_type=kwargs.get("sanction_type", "부정당업자 제재"),
            start_date=kwargs.get("start_date", date(2026, 1, 1)),
            end_date=kwargs.get("end_date", date(2026, 6, 30)),
            reason=kwargs.get("reason", "국가계약법 제27조"),
            source_ref=kwargs.get("source_ref", f"{bizno}:20260101:20251220"),
            fetched_at=utcnow(),
        )
    )
    session.commit()


def test_judge_bizno_fail_warn_ok_and_unknown() -> None:
    from src.app.services.business.sanction_store import judge_bizno

    factory = _new_session(G2BSanction.__table__)
    session = factory()
    try:
        _seed_sanction(session)
        assert judge_bizno(session, VALID_BIZNO, bid_close_date=date(2026, 3, 1)) == "fail"
        assert judge_bizno(session, VALID_BIZNO, bid_close_date=date(2026, 9, 1)) == "warn"
        assert judge_bizno(session, OTHER_VALID_BIZNO, bid_close_date=date(2026, 3, 1)) == "ok"
        assert judge_bizno(session, "12345", bid_close_date=date(2026, 3, 1)) == "unknown"
        # 형식은 10자리지만 체크섬이 틀린 번호도 판정할 수 없다.
        assert judge_bizno(session, "1234567890", bid_close_date=date(2026, 3, 1)) == "unknown"
        assert judge_bizno(session, None, bid_close_date=date(2026, 3, 1)) == "unknown"
    finally:
        session.close()


def test_sanctions_for_bizno_reads_accumulated_history() -> None:
    from src.app.services.business.sanction_store import sanctions_for_bizno

    factory = _new_session(G2BSanction.__table__)
    session = factory()
    try:
        _seed_sanction(session)
        _seed_sanction(
            session,
            start_date=date(2025, 1, 1),
            end_date=date(2025, 3, 31),
            source_ref=f"{VALID_BIZNO}:20250101:20241220",
        )
        found = sanctions_for_bizno(session, "123-45-67891")
        missing = sanctions_for_bizno(session, "12345")
    finally:
        session.close()

    assert [item.start_date for item in found] == [date(2026, 1, 1), date(2025, 1, 1)]
    assert found[0].bizno == VALID_BIZNO
    assert missing == []


# ============================================================================
# 3. 일일 크론 등록과 조회 기간
# ============================================================================


def _cron_job_for(name: str):
    from src.tasks.worker import WorkerSettings

    for job in WorkerSettings.cron_jobs:
        target = getattr(job, "coroutine", job)
        if getattr(target, "__name__", "") == name:
            return job
    return None


def _contains(value: Any, expected: int) -> bool:
    if isinstance(value, (set, frozenset, list, tuple)):
        return expected in value
    return value == expected


def test_sanction_sync_task_registered_in_worker_cron() -> None:
    from src.tasks.scheduled_tasks import (
        SANCTION_SYNC_HOUR,
        SANCTION_SYNC_JOB_TIMEOUT_SECONDS,
        SANCTION_SYNC_MINUTE,
    )

    job = _cron_job_for("sanction_sync_task")

    assert job is not None
    assert (SANCTION_SYNC_HOUR, SANCTION_SYNC_MINUTE) == (5, 20)
    assert _contains(job.hour, SANCTION_SYNC_HOUR)
    assert _contains(job.minute, SANCTION_SYNC_MINUTE)
    assert job.timeout_s == SANCTION_SYNC_JOB_TIMEOUT_SECONDS


def test_sanction_sync_task_skips_without_key(monkeypatch) -> None:
    from src.tasks import scheduled_tasks

    monkeypatch.setattr(scheduled_tasks.settings, "G2B_USRINFO_SERVICE_KEY", "")

    outcome = asyncio.run(scheduled_tasks.sanction_sync_task({}))

    assert outcome["status"] == "disabled"
    assert outcome["reason"] == "G2B_USRINFO_SERVICE_KEY 미설정"


def _capture_ingest(monkeypatch) -> dict[str, Any]:
    from src.app.services.business import sanction_store

    captured: dict[str, Any] = {}

    def fake_ingest(session, *, client, service_key, start_date, end_date, now=None):
        captured.update(
            {
                "service_key": service_key,
                "start_date": start_date,
                "end_date": end_date,
                "session": session,
            }
        )
        return sanction_store.IngestResult(
            fetched=0, inserted=0, updated=0, status=sanction_store.INGEST_STATUS_SUCCESS
        )

    monkeypatch.setattr(sanction_store, "ingest_sanctions", fake_ingest)
    return captured


def test_sanction_sync_task_uses_day_after_last_success(monkeypatch) -> None:
    from src.tasks import scheduled_tasks

    factory = _new_session(G2BSanction.__table__, ScheduleRunLog.__table__)
    last_started = utcnow() - timedelta(days=3)
    seed = factory()
    seed.add(
        ScheduleRunLog(
            schedule_name="sanction_sync",
            started_at=last_started,
            finished_at=last_started,
            success=True,
            status="success",
        )
    )
    seed.commit()
    seed.close()

    monkeypatch.setattr(scheduled_tasks, "SessionLocal", factory)
    monkeypatch.setattr(scheduled_tasks.settings, "G2B_USRINFO_SERVICE_KEY", "unit-key")
    captured = _capture_ingest(monkeypatch)

    outcome = asyncio.run(scheduled_tasks.sanction_sync_task({}))

    assert outcome["status"] == "success"
    assert captured["start_date"] == kst_now(last_started).date() + timedelta(days=1)
    assert captured["end_date"] == kst_today()
    assert captured["service_key"] == "unit-key"


def test_sanction_sync_task_first_run_looks_back_three_years(monkeypatch) -> None:
    from src.tasks import scheduled_tasks

    factory = _new_session(G2BSanction.__table__, ScheduleRunLog.__table__)
    monkeypatch.setattr(scheduled_tasks, "SessionLocal", factory)
    monkeypatch.setattr(scheduled_tasks.settings, "G2B_USRINFO_SERVICE_KEY", "unit-key")
    captured = _capture_ingest(monkeypatch)

    asyncio.run(scheduled_tasks.sanction_sync_task({}))

    assert captured["start_date"] == kst_today() - timedelta(
        days=scheduled_tasks.SANCTION_SYNC_INITIAL_LOOKBACK_DAYS
    )
    assert scheduled_tasks.SANCTION_SYNC_INITIAL_LOOKBACK_DAYS >= 365 * 3
    assert captured["end_date"] == kst_today()
