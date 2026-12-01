"""4단계 낙찰 실적 자동 산출과 일일 크론 시험(설계서 8.3).

`bid_results.raw_data` 의 `bidwinnrBizno` 집계, 2025-01-01 이전·외국법인 제외,
upsert·0건 삭제·등록 해제 삭제, 사용자 수와 무관한 단일 스캔을 확인합니다.
DB 는 테이블 세 개만 가진 인메모리 SQLite 이고, 사업자번호 복호화는 가짜
함수로 대체합니다. 운영 DB, Redis, 네트워크는 쓰지 않습니다.
새 심볼은 기준 코드에서 수집 오류가 나지 않도록 각 시험 함수 안에서 import 합니다.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from typing import Any

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from src.app.core.db import Base
from src.app.models.bids import BidResult
from src.app.models.business import AccountBusinessIdentity, AccountWinRecord

USER_ONE_BIZNO = "1234567891"
USER_TWO_BIZNO = "1248100998"
UNKNOWN_BIZNO = "9999999999"
FOREIGN_BIZNO = "F123456789"


def _new_session(*tables: Any) -> sessionmaker:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine, tables=list(tables) or None)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _seed_identity(session: Session, user_id: int, bizno: str) -> None:
    session.add(
        AccountBusinessIdentity(
            user_id=user_id,
            bizno_ciphertext=f"cipher-{user_id}",
            bizno_hash=f"{user_id:064d}",
            verified=True,
            method="checksum",
        )
    )
    session.commit()


def _seed_bid(
    session: Session,
    *,
    category: str,
    opened_at: datetime,
    amount: int | None,
    raw_data: dict[str, Any] | None,
) -> None:
    session.add(
        BidResult(
            bid_ntce_no=f"R26BK{opened_at:%Y%m%d%H%M%S}{category}",
            bid_ntce_ord="00",
            category=category,
            sucsf_bid_amt=amount,
            rl_openg_dt=opened_at,
            raw_data=raw_data,
        )
    )
    session.commit()


def _lookup_for(biznos: dict[int, str | None]):
    calls: list[int] = []

    def lookup(session: Session, user_id: int) -> str | None:
        calls.append(user_id)
        return biznos.get(user_id)

    return lookup, calls


NOW = datetime(2026, 12, 1, 3, 50, 0)


def _factory_with_identities() -> sessionmaker:
    return _new_session(
        BidResult.__table__,
        AccountBusinessIdentity.__table__,
        AccountWinRecord.__table__,
    )


# ============================================================================
# 1. 집계
# ============================================================================


def test_refresh_aggregates_recent_wins_by_user_and_category() -> None:
    from src.app.services.business.win_records import WIN_RECORDS_PERIOD_START, refresh_win_records

    factory = _factory_with_identities()
    session = factory()
    try:
        _seed_identity(session, 1, USER_ONE_BIZNO)
        _seed_identity(session, 2, USER_TWO_BIZNO)
        _seed_bid(
            session,
            category="Servc",
            opened_at=datetime(2025, 3, 1, 10, 0),
            amount=1000,
            raw_data={"bidwinnrBizno": "123-45-67891"},
        )
        _seed_bid(
            session,
            category="Servc",
            opened_at=datetime(2025, 4, 1, 10, 0),
            amount=2000,
            raw_data={"bidwinnrBizno": USER_ONE_BIZNO},
        )
        _seed_bid(
            session,
            category="Thng",
            opened_at=datetime(2026, 1, 1, 10, 0),
            amount=500,
            raw_data={"bidwinnrBizno": USER_TWO_BIZNO},
        )
        _seed_bid(
            session,
            category="Frgcpt",
            opened_at=datetime(2025, 8, 1, 10, 0),
            amount=None,
            raw_data={"bidwinnrBizno": USER_TWO_BIZNO},
        )
        lookup, calls = _lookup_for({1: USER_ONE_BIZNO, 2: USER_TWO_BIZNO})

        result = refresh_win_records(session, now=NOW, bizno_lookup=lookup)

        rows = (
            session.execute(
                select(AccountWinRecord).order_by(
                    AccountWinRecord.user_id, AccountWinRecord.category
                )
            )
            .scalars()
            .all()
        )
    finally:
        session.close()

    assert calls == [1, 2]
    assert result.users == 2
    assert result.rows_scanned == 4
    assert result.records_written == 3
    assert [(row.user_id, row.category, row.win_count, row.win_amount) for row in rows] == [
        (1, "Servc", 2, 3000),
        (2, "Frgcpt", 1, 0),
        (2, "Thng", 1, 500),
    ]
    assert {row.period_start for row in rows} == {WIN_RECORDS_PERIOD_START}
    assert {row.period_end for row in rows} == {datetime(2026, 12, 1)}
    assert {row.refreshed_at for row in rows} == {NOW}


def test_refresh_excludes_pre_2025_foreign_and_unresolvable_bizno() -> None:
    from src.app.services.business.win_records import refresh_win_records

    factory = _factory_with_identities()
    session = factory()
    try:
        _seed_identity(session, 1, USER_ONE_BIZNO)
        # 2024년은 raw_data 가 비어 있어 집계 대상이 아니다.
        _seed_bid(
            session,
            category="Servc",
            opened_at=datetime(2024, 12, 31, 10, 0),
            amount=9999,
            raw_data={"bidwinnrBizno": USER_ONE_BIZNO},
        )
        # 외국법인 번호는 계약상 설치된 회원 번호가 아니므로 제외한다.
        _seed_bid(
            session,
            category="Thng",
            opened_at=datetime(2025, 5, 1, 10, 0),
            amount=7777,
            raw_data={"bidwinnrBizno": FOREIGN_BIZNO},
        )
        # raw_data 가 NULL 이거나 형식이 틀린 값도 제외한다.
        _seed_bid(
            session,
            category="Cnstwk",
            opened_at=datetime(2025, 6, 1, 10, 0),
            amount=8888,
            raw_data=None,
        )
        _seed_bid(
            session,
            category="Cnstwk",
            opened_at=datetime(2025, 7, 1, 10, 0),
            amount=6666,
            raw_data={"bidwinnrBizno": "999-99-99999"},
        )
        lookup, _ = _lookup_for({1: USER_ONE_BIZNO})

        result = refresh_win_records(session, now=NOW, bizno_lookup=lookup)

        count = session.execute(select(AccountWinRecord)).scalars().all()
    finally:
        session.close()

    assert result.users == 1
    # 2024년 행만 스캔 범위 밖이고 나머지 세 행은 읽되 집계하지 않는다.
    assert result.rows_scanned == 3
    assert result.records_written == 0
    assert count == []


# ============================================================================
# 2. 갱신·삭제
# ============================================================================


def test_refresh_updates_existing_rows_idempotently() -> None:
    from src.app.services.business.win_records import refresh_win_records

    factory = _factory_with_identities()
    lookup, _ = _lookup_for({1: USER_ONE_BIZNO})
    session = factory()
    try:
        _seed_identity(session, 1, USER_ONE_BIZNO)
        _seed_bid(
            session,
            category="Servc",
            opened_at=datetime(2025, 3, 1, 10, 0),
            amount=1000,
            raw_data={"bidwinnrBizno": USER_ONE_BIZNO},
        )
        first = refresh_win_records(session, now=NOW, bizno_lookup=lookup)

        _seed_bid(
            session,
            category="Servc",
            opened_at=datetime(2025, 4, 1, 10, 0),
            amount=2500,
            raw_data={"bidwinnrBizno": "123-45-67891"},
        )
        second = refresh_win_records(session, now=datetime(2026, 12, 2, 3, 50), bizno_lookup=lookup)

        rows = session.execute(select(AccountWinRecord)).scalars().all()
    finally:
        session.close()

    assert (first.records_written, second.records_written) == (1, 1)
    assert len(rows) == 1
    assert (rows[0].win_count, rows[0].win_amount) == (2, 3500)
    assert rows[0].period_end == datetime(2026, 12, 2)
    assert rows[0].refreshed_at == datetime(2026, 12, 2, 3, 50)


def test_refresh_deletes_rows_when_win_count_drops_to_zero() -> None:
    from src.app.services.business.win_records import refresh_win_records

    factory = _factory_with_identities()
    lookup, _ = _lookup_for({1: USER_ONE_BIZNO})
    session = factory()
    try:
        _seed_identity(session, 1, USER_ONE_BIZNO)
        _seed_bid(
            session,
            category="Servc",
            opened_at=datetime(2025, 3, 1, 10, 0),
            amount=1000,
            raw_data={"bidwinnrBizno": USER_ONE_BIZNO},
        )
        _seed_bid(
            session,
            category="Thng",
            opened_at=datetime(2025, 4, 1, 10, 0),
            amount=2000,
            raw_data={"bidwinnrBizno": USER_ONE_BIZNO},
        )
        refresh_win_records(session, now=NOW, bizno_lookup=lookup)

        # 정정으로 Servc 낙찰이 사라지면 그 업무구분 행만 지운다.
        for row in session.execute(
            select(BidResult).where(BidResult.category == "Servc")
        ).scalars():
            session.delete(row)
        session.commit()

        result = refresh_win_records(session, now=NOW, bizno_lookup=lookup)

        rows = session.execute(select(AccountWinRecord)).scalars().all()
    finally:
        session.close()

    assert result.records_written == 1
    assert [(row.category, row.win_count) for row in rows] == [("Thng", 1)]


def test_refresh_deletes_rows_when_bizno_unregistered_or_unreadable() -> None:
    from src.app.services.business.win_records import refresh_win_records

    factory = _factory_with_identities()
    lookup, _ = _lookup_for({1: USER_ONE_BIZNO, 2: USER_TWO_BIZNO})
    session = factory()
    try:
        _seed_identity(session, 1, USER_ONE_BIZNO)
        _seed_identity(session, 2, USER_TWO_BIZNO)
        _seed_bid(
            session,
            category="Servc",
            opened_at=datetime(2025, 3, 1, 10, 0),
            amount=1000,
            raw_data={"bidwinnrBizno": USER_ONE_BIZNO},
        )
        _seed_bid(
            session,
            category="Thng",
            opened_at=datetime(2025, 4, 1, 10, 0),
            amount=2000,
            raw_data={"bidwinnrBizno": USER_TWO_BIZNO},
        )
        refresh_win_records(session, now=NOW, bizno_lookup=lookup)

        # 1번은 등록을 해제하고, 2번은 복호화가 실패한 상태를 만든다.
        for row in session.execute(
            select(AccountBusinessIdentity).where(AccountBusinessIdentity.user_id == 1)
        ).scalars():
            session.delete(row)
        session.commit()
        failing_lookup, _ = _lookup_for({2: None})

        result = refresh_win_records(session, now=NOW, bizno_lookup=failing_lookup)

        rows = session.execute(select(AccountWinRecord)).scalars().all()
    finally:
        session.close()

    assert result.users == 1
    assert result.records_written == 0
    assert rows == []


# ============================================================================
# 3. 단일 스캔
# ============================================================================


def _count_bid_result_selects(factory: sessionmaker) -> int:
    engine = factory.kw["bind"]
    statements: list[str] = []

    def _record(conn, cursor, statement, parameters, context, executemany) -> None:
        if "FROM bid_results" in statement:
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", _record)
    try:
        session = factory()
        try:
            lookup, _ = _lookup_for({index: f"12345678{index:02d}" for index in range(1, 4)})
            from src.app.services.business.win_records import refresh_win_records

            refresh_win_records(session, now=NOW, bizno_lookup=lookup)
        finally:
            session.close()
    finally:
        event.remove(engine, "before_cursor_execute", _record)
    return len(statements)


def _seed_users_bids(user_count: int) -> sessionmaker:
    factory = _factory_with_identities()
    session = factory()
    try:
        for index in range(1, user_count + 1):
            _seed_identity(session, index, f"12345678{index:02d}")
        _seed_bid(
            session,
            category="Servc",
            opened_at=datetime(2025, 3, 1, 10, 0),
            amount=1000,
            raw_data={"bidwinnrBizno": "1234567801"},
        )
        _seed_bid(
            session,
            category="Thng",
            opened_at=datetime(2025, 4, 1, 10, 0),
            amount=2000,
            raw_data={"bidwinnrBizno": "1234567802"},
        )
    finally:
        session.close()
    return factory


def test_refresh_scans_bid_results_once_regardless_of_user_count() -> None:
    single_user = _count_bid_result_selects(_seed_users_bids(1))
    three_users = _count_bid_result_selects(_seed_users_bids(3))

    assert single_user == 1
    assert three_users == 1


# ============================================================================
# 4. 일일 크론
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


def test_win_records_refresh_cron_registered() -> None:
    from src.tasks.scheduled_tasks import (
        WIN_RECORDS_REFRESH_HOUR,
        WIN_RECORDS_REFRESH_JOB_TIMEOUT_SECONDS,
        WIN_RECORDS_REFRESH_MINUTE,
    )

    job = _cron_job_for("win_records_refresh_task")

    assert job is not None
    assert (WIN_RECORDS_REFRESH_HOUR, WIN_RECORDS_REFRESH_MINUTE) == (3, 50)
    assert _contains(job.hour, WIN_RECORDS_REFRESH_HOUR)
    assert _contains(job.minute, WIN_RECORDS_REFRESH_MINUTE)
    assert job.timeout_s == WIN_RECORDS_REFRESH_JOB_TIMEOUT_SECONDS


def test_win_records_refresh_task_disabled_without_key(monkeypatch) -> None:
    from src.tasks import scheduled_tasks

    monkeypatch.setattr(scheduled_tasks, "settings", SimpleNamespace(BIZNO_ENCRYPTION_KEY=""))

    outcome = asyncio.run(scheduled_tasks.win_records_refresh_task({}))

    assert outcome["status"] == "disabled"
    assert outcome["reason"] == "BIZNO_ENCRYPTION_KEY 미설정"


def test_win_records_refresh_task_disabled_without_identity_module(monkeypatch) -> None:
    from src.app.services.business import win_records
    from src.tasks import scheduled_tasks

    def missing_identity(session, **kwargs):
        raise ImportError("no identity module")

    monkeypatch.setattr(
        scheduled_tasks, "settings", SimpleNamespace(BIZNO_ENCRYPTION_KEY="unit-key")
    )
    monkeypatch.setattr(win_records, "refresh_win_records", missing_identity)

    outcome = asyncio.run(scheduled_tasks.win_records_refresh_task({}))

    assert outcome["status"] == "disabled"
    assert outcome["reason"] == "identity 모듈 없음"


def test_win_records_refresh_task_reports_service_result(monkeypatch) -> None:
    from src.app.services.business import win_records
    from src.tasks import scheduled_tasks

    factory = _new_session()
    monkeypatch.setattr(
        scheduled_tasks, "settings", SimpleNamespace(BIZNO_ENCRYPTION_KEY="unit-key")
    )
    monkeypatch.setattr(scheduled_tasks, "SessionLocal", factory)
    monkeypatch.setattr(
        win_records,
        "refresh_win_records",
        lambda session, now: win_records.RefreshResult(users=2, rows_scanned=7, records_written=3),
    )

    outcome = asyncio.run(scheduled_tasks.win_records_refresh_task({}))

    assert outcome == {
        "status": "success",
        "users": 2,
        "rows_scanned": 7,
        "records_written": 3,
    }
