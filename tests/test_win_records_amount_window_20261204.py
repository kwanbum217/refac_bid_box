"""낙찰 실적 자동 산출의 NULL 금액 처리와 최근 3년 창 시험.

(1) `bid_results.sucsf_bid_amt` 가 NULL 인 행은 건수에만 세고 금액에는
    더하지 않는다. 원문 `sucsfbidAmt` 는 단가계약 단가(소수점 포함)일 수
    있으므로 금액 대체에 쓰지 않는다.
(2) 집계 기간은 `max(2025-01-01, 기준일 3년 전 같은 날짜)` 부터 기준일 다음 날
    0시 미만까지이며, 윤년 2월 29일 기준일은 3년 전 2월 28일로 계산한다.

DB 는 세 테이블만 가진 인메모리 SQLite 이고 사업자번호 복호화는 가짜 함수로
대체한다. 운영 DB, Redis, 네트워크는 쓰지 않는다. 새 심볼은 기준 코드에서
수집 오류가 나지 않도록 각 시험 함수 안에서 import 한다.
"""

from __future__ import annotations

import itertools
from datetime import datetime
from typing import Any

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from src.app.core.db import Base
from src.app.models.bids import BidResult
from src.app.models.business import AccountBusinessIdentity, AccountWinRecord

USER_ONE_BIZNO = "1234567891"
USER_TWO_BIZNO = "1248100998"
NOW = datetime(2026, 12, 1, 3, 50, 0)

_SEED_SEQUENCE = itertools.count(1)


def _new_session() -> sessionmaker:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(
        engine,
        tables=[
            BidResult.__table__,
            AccountBusinessIdentity.__table__,
            AccountWinRecord.__table__,
        ],
    )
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
            bid_ntce_no=f"R26BK{next(_SEED_SEQUENCE):012d}",
            bid_ntce_ord="00",
            category=category,
            sucsf_bid_amt=amount,
            rl_openg_dt=opened_at,
            raw_data=raw_data,
        )
    )
    session.commit()


def _lookup_for(biznos: dict[int, str | None]):
    def lookup(session: Session, user_id: int) -> str | None:
        return biznos.get(user_id)

    return lookup


def _rows_by_category(session: Session) -> dict[str, AccountWinRecord]:
    return {row.category: row for row in session.execute(select(AccountWinRecord)).scalars().all()}


# ============================================================================
# 1. 금액: NULL 이면 건수만 세고 금액은 0
# ============================================================================


def test_null_amount_counts_row_with_zero_amount() -> None:
    from src.app.services.business.win_records import refresh_win_records

    factory = _new_session()
    session = factory()
    try:
        _seed_identity(session, 1, USER_ONE_BIZNO)
        _seed_bid(
            session,
            category="Servc",
            opened_at=datetime(2025, 3, 1, 10, 0),
            amount=None,
            raw_data={"bidwinnrBizno": USER_ONE_BIZNO, "sucsfbidAmt": "471.53"},
        )

        refresh_win_records(session, now=NOW, bizno_lookup=_lookup_for({1: USER_ONE_BIZNO}))

        rows = _rows_by_category(session)
    finally:
        session.close()

    assert rows["Servc"].win_count == 1
    assert rows["Servc"].win_amount == 0


# ============================================================================
# 2. 기간: 최근 3년 창과 2025 하한
# ============================================================================


def test_window_starts_three_years_before_period_end() -> None:
    from src.app.services.business.win_records import refresh_win_records

    factory = _new_session()
    session = factory()
    try:
        _seed_identity(session, 1, USER_ONE_BIZNO)
        _seed_bid(
            session,
            category="Servc",
            opened_at=datetime(2025, 1, 2, 10, 0),
            amount=100,
            raw_data={"bidwinnrBizno": USER_ONE_BIZNO},
        )
        _seed_bid(
            session,
            category="Servc",
            opened_at=datetime(2025, 6, 14, 23, 59),
            amount=200,
            raw_data={"bidwinnrBizno": USER_ONE_BIZNO},
        )
        _seed_bid(
            session,
            category="Servc",
            opened_at=datetime(2025, 6, 15, 0, 0),
            amount=300,
            raw_data={"bidwinnrBizno": USER_ONE_BIZNO},
        )

        refresh_win_records(
            session,
            now=datetime(2028, 6, 15, 3, 0),
            bizno_lookup=_lookup_for({1: USER_ONE_BIZNO}),
        )

        rows = _rows_by_category(session)
    finally:
        session.close()

    assert rows["Servc"].win_count == 1
    assert rows["Servc"].win_amount == 300
    assert rows["Servc"].period_start == datetime(2025, 6, 15)


def test_window_ends_at_period_end_day_exclusive_after() -> None:
    from src.app.services.business.win_records import refresh_win_records

    factory = _new_session()
    session = factory()
    try:
        _seed_identity(session, 1, USER_ONE_BIZNO)
        _seed_bid(
            session,
            category="Servc",
            opened_at=datetime(2028, 6, 15, 23, 59, 59),
            amount=700,
            raw_data={"bidwinnrBizno": USER_ONE_BIZNO},
        )
        _seed_bid(
            session,
            category="Servc",
            opened_at=datetime(2028, 6, 16, 0, 0),
            amount=800,
            raw_data={"bidwinnrBizno": USER_ONE_BIZNO},
        )

        refresh_win_records(
            session,
            now=datetime(2028, 6, 15, 3, 0),
            bizno_lookup=_lookup_for({1: USER_ONE_BIZNO}),
        )

        rows = _rows_by_category(session)
    finally:
        session.close()

    assert rows["Servc"].win_count == 1
    assert rows["Servc"].win_amount == 700


def test_window_keeps_2025_floor_when_three_years_is_earlier() -> None:
    from src.app.services.business.win_records import refresh_win_records

    factory = _new_session()
    session = factory()
    try:
        _seed_identity(session, 1, USER_ONE_BIZNO)
        _seed_bid(
            session,
            category="Servc",
            opened_at=datetime(2024, 12, 31, 23, 59),
            amount=100,
            raw_data={"bidwinnrBizno": USER_ONE_BIZNO},
        )
        _seed_bid(
            session,
            category="Servc",
            opened_at=datetime(2025, 1, 1, 0, 0),
            amount=200,
            raw_data={"bidwinnrBizno": USER_ONE_BIZNO},
        )

        refresh_win_records(
            session,
            now=datetime(2027, 6, 15, 3, 0),
            bizno_lookup=_lookup_for({1: USER_ONE_BIZNO}),
        )

        rows = _rows_by_category(session)
    finally:
        session.close()

    assert rows["Servc"].win_count == 1
    assert rows["Servc"].win_amount == 200
    assert rows["Servc"].period_start == datetime(2025, 1, 1)


def test_window_start_handles_leap_day_period_end() -> None:
    from src.app.services.business.win_records import refresh_win_records

    factory = _new_session()
    session = factory()
    try:
        _seed_identity(session, 1, USER_ONE_BIZNO)
        _seed_bid(
            session,
            category="Servc",
            opened_at=datetime(2025, 2, 27, 23, 59),
            amount=100,
            raw_data={"bidwinnrBizno": USER_ONE_BIZNO},
        )
        _seed_bid(
            session,
            category="Servc",
            opened_at=datetime(2025, 2, 28, 0, 0),
            amount=200,
            raw_data={"bidwinnrBizno": USER_ONE_BIZNO},
        )
        _seed_bid(
            session,
            category="Servc",
            opened_at=datetime(2025, 3, 1, 0, 0),
            amount=300,
            raw_data={"bidwinnrBizno": USER_ONE_BIZNO},
        )

        refresh_win_records(
            session,
            now=datetime(2028, 2, 29, 3, 0),
            bizno_lookup=_lookup_for({1: USER_ONE_BIZNO}),
        )

        rows = _rows_by_category(session)
    finally:
        session.close()

    assert rows["Servc"].win_count == 2
    assert rows["Servc"].win_amount == 500
    assert rows["Servc"].period_start == datetime(2025, 2, 28)
