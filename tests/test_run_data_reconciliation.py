"""
tests/test_run_data_reconciliation.py

하류 동기화 오케스트레이션(scripts/run_data_reconciliation.py) 및 백필 연동 단위 테스트.
실제 DB, ChromaDB, Meilisearch 서버에 연결하지 않고 격리된 목(mock) 환경에서 검증합니다.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from scripts.backfill_from_g2b import _backfill
from scripts.run_data_reconciliation import (
    STAGE_CHROMADB_KB,
    STAGE_CONSISTENCY_CHECK,
    STAGE_DERIVED_AGGREGATES,
    STAGE_MEILISEARCH_INDEX,
    STAGE_ORDER,
    get_db_announcement_notice_numbers,
    parse_date_or_datetime,
    run_reconciliation,
    verify_reconciliation,
)
from src.app.core.db import Base
from src.app.models.bids import BidAnnouncement


@pytest.fixture
def mock_session():
    """테스트용 가상 DB 세션."""
    session = MagicMock()
    return session


def test_parse_date_or_datetime():
    """다양한 날짜 및 시각 문자열 형식이 올바르게 파싱되는지 검증."""
    dt1 = parse_date_or_datetime("20260827")
    assert dt1 == datetime(2026, 8, 27, 0, 0, 0)

    dt2 = parse_date_or_datetime("2026-08-27")
    assert dt2 == datetime(2026, 8, 27, 0, 0, 0)

    dt3 = parse_date_or_datetime("2026-08-27T14:30:00")
    assert dt3 == datetime(2026, 8, 27, 14, 30, 0)

    with pytest.raises(ValueError):
        parse_date_or_datetime("invalid-date")


def test_stage_order_is_correct(mock_session):
    """(e) 단계 실행 순서가 파생 집계 -> KB 색인 -> 검색 색인 -> 정합성 검사 순인지 검증."""
    executed_stages: list[str] = []

    def make_handler(stage_name: str):
        def handler(db):
            executed_stages.append(stage_name)
            return {"status": "ok"}

        return handler

    handlers = {
        STAGE_DERIVED_AGGREGATES: make_handler(STAGE_DERIVED_AGGREGATES),
        STAGE_CHROMADB_KB: make_handler(STAGE_CHROMADB_KB),
        STAGE_MEILISEARCH_INDEX: make_handler(STAGE_MEILISEARCH_INDEX),
        STAGE_CONSISTENCY_CHECK: make_handler(STAGE_CONSISTENCY_CHECK),
    }

    ret = run_reconciliation(
        since="20260827",
        session=mock_session,
        step_handlers=handlers,
    )

    assert ret == 0
    assert executed_stages == [
        STAGE_DERIVED_AGGREGATES,
        STAGE_CHROMADB_KB,
        STAGE_MEILISEARCH_INDEX,
        STAGE_CONSISTENCY_CHECK,
    ]
    assert executed_stages == STAGE_ORDER


def test_fail_closed_early_exit_on_stage_failure(mock_session):
    """(a) 한 단계가 실패하면 뒤 단계가 호출되지 않고 종료 코드가 1인지 검증 (fail-closed)."""
    executed_stages: list[str] = []

    def failing_kb_handler(db):
        executed_stages.append(STAGE_CHROMADB_KB)
        raise RuntimeError("ChromaDB 연결 실패 모의")

    handlers = {
        STAGE_DERIVED_AGGREGATES: lambda db: (
            executed_stages.append(STAGE_DERIVED_AGGREGATES) or {"status": "ok"}
        ),
        STAGE_CHROMADB_KB: failing_kb_handler,
        STAGE_MEILISEARCH_INDEX: lambda db: (
            executed_stages.append(STAGE_MEILISEARCH_INDEX) or {"status": "ok"}
        ),
        STAGE_CONSISTENCY_CHECK: lambda db: (
            executed_stages.append(STAGE_CONSISTENCY_CHECK) or {"status": "ok"}
        ),
    }

    ret = run_reconciliation(
        since="20260827",
        session=mock_session,
        step_handlers=handlers,
    )

    assert ret == 1
    # 파생 집계와 KB 색인까지만 실행되고, 이후 검색 색인과 정합성 검사는 호출되지 않아야 함
    assert executed_stages == [STAGE_DERIVED_AGGREGATES, STAGE_CHROMADB_KB]


def test_consistency_check_fails_when_diff_non_empty(mock_session):
    """(b) 모든 단계가 성공해도 정합성 차집합이 비어 있지 않으면 종료 코드가 1인지 검증."""
    db_items = {"20260827001", "20260827002", "20260827003"}
    chroma_items = {"20260827001", "20260827002"}  # 20260827003 누락
    meili_items = {"20260827001", "20260827002", "20260827003"}

    step_handlers = {
        STAGE_DERIVED_AGGREGATES: lambda db: {"status": "ok"},
        STAGE_CHROMADB_KB: lambda db: {"status": "success", "summary": "ok"},
        STAGE_MEILISEARCH_INDEX: lambda db: {"announcements": 0, "results": 3},
    }

    ret = run_reconciliation(
        since="20260827",
        session=mock_session,
        step_handlers=step_handlers,
        db_fetcher=lambda db, **kwargs: db_items,
        chroma_fetcher=lambda: chroma_items,
        meili_fetcher=lambda: meili_items,
    )

    assert ret == 1


def test_all_stages_and_consistency_check_pass(mock_session):
    """(c) 전부 통과하고 정합성 차집합이 0이면 종료 코드가 0인지 검증."""
    db_items = {"20260827001", "20260827002"}
    chroma_items = {"20260827001", "20260827002"}
    meili_items = {"20260827001", "20260827002"}

    step_handlers = {
        STAGE_DERIVED_AGGREGATES: lambda db: {"status": "ok"},
        STAGE_CHROMADB_KB: lambda db: {"status": "success", "summary": "ok"},
        STAGE_MEILISEARCH_INDEX: lambda db: {"announcements": 0, "results": 2},
    }

    ret = run_reconciliation(
        since="20260827",
        session=mock_session,
        step_handlers=step_handlers,
        db_fetcher=lambda db, **kwargs: db_items,
        chroma_fetcher=lambda: chroma_items,
        meili_fetcher=lambda: meili_items,
    )

    assert ret == 0


def test_dry_run_does_not_execute_actual_stages(mock_session):
    """(d) --dry-run 플래그 지정 시 실제 단계가 호출되지 않고 0으로 종료되는지 검증."""
    executed_stages: list[str] = []

    handlers = {
        stage: (lambda s: lambda db: executed_stages.append(s))(stage) for stage in STAGE_ORDER
    }

    ret = run_reconciliation(
        since="20260827",
        dry_run=True,
        session=mock_session,
        step_handlers=handlers,
    )

    assert ret == 0
    assert len(executed_stages) == 0


def test_missing_scope_arguments_returns_error(mock_session):
    """대상 구간 인자(--since 또는 --since-hours)가 없으면 1로 실패하는지 검증."""
    ret = run_reconciliation(
        since=None,
        since_hours=None,
        collected_since=None,
        session=mock_session,
    )
    assert ret == 1


def test_verify_reconciliation_logic():
    """verify_reconciliation 함수 자체의 차집합 계산 및 반환 스키마 검증."""
    mock_db = MagicMock()

    # 케이스 1: 일치
    res1 = verify_reconciliation(
        mock_db,
        db_fetcher=lambda db, **kw: {"A", "B"},
        chroma_fetcher=lambda: {"A", "B", "C"},
        meili_fetcher=lambda: {"A", "B"},
    )
    assert res1["passed"] is True
    assert res1["db_count"] == 2
    assert len(res1["missing_in_chroma"]) == 0
    assert len(res1["missing_in_meili"]) == 0

    # 케이스 2: Meilisearch 누락
    res2 = verify_reconciliation(
        mock_db,
        db_fetcher=lambda db, **kw: {"A", "B", "C"},
        chroma_fetcher=lambda: {"A", "B", "C"},
        meili_fetcher=lambda: {"A"},
    )
    assert res2["passed"] is False
    assert res2["missing_in_meili"] == {"B", "C"}


def test_verify_fails_on_single_chroma_announcement_missing():
    """DB 공고 대 ChromaDB 대조에서 1건 누락 시 passed가 거짓인지 검증."""
    mock_db = MagicMock()
    res = verify_reconciliation(
        mock_db,
        db_announcement_fetcher=lambda db, **kw: {"A", "B"},
        db_result_fetcher=lambda db, **kw: {"R1"},
        chroma_fetcher=lambda: {"A"},
        meili_announcement_fetcher=lambda: {"A", "B"},
        meili_result_fetcher=lambda: {"R1"},
    )
    assert res["passed"] is False
    assert res["missing_in_chroma_announcement"] == {"B"}
    assert res["missing_in_chroma"] == {"B"}
    assert res["missing_in_meili_announcement"] == set()
    assert res["missing_in_meili_result"] == set()


def test_verify_fails_on_single_meili_announcement_missing():
    """DB 공고 대 Meilisearch announcement 대조에서 1건 누락 시 passed가 거짓인지 검증."""
    mock_db = MagicMock()
    res = verify_reconciliation(
        mock_db,
        db_announcement_fetcher=lambda db, **kw: {"A", "B"},
        db_result_fetcher=lambda db, **kw: {"R1"},
        chroma_fetcher=lambda: {"A", "B"},
        meili_announcement_fetcher=lambda: {"A"},
        meili_result_fetcher=lambda: {"R1"},
    )
    assert res["passed"] is False
    assert res["missing_in_meili_announcement"] == {"B"}
    assert res["missing_in_chroma_announcement"] == set()
    assert res["missing_in_meili_result"] == set()


def test_verify_fails_on_single_meili_result_missing():
    """DB 낙찰 대 Meilisearch result 대조에서 1건 누락 시 passed가 거짓인지 검증."""
    mock_db = MagicMock()
    res = verify_reconciliation(
        mock_db,
        db_announcement_fetcher=lambda db, **kw: {"A"},
        db_result_fetcher=lambda db, **kw: {"R1", "R2"},
        chroma_fetcher=lambda: {"A"},
        meili_announcement_fetcher=lambda: {"A"},
        meili_result_fetcher=lambda: {"R1"},
    )
    assert res["passed"] is False
    assert res["missing_in_meili_result"] == {"R2"}
    assert res["missing_in_meili"] == {"R2"}
    assert res["missing_in_chroma_announcement"] == set()
    assert res["missing_in_meili_announcement"] == set()


@pytest.mark.asyncio
async def test_backfill_sync_downstream_triggers_reconciliation():
    """scripts/backfill_from_g2b.py의 --sync-downstream 동작 검증."""
    with (
        patch("scripts.backfill_from_g2b.SessionLocal"),
        patch("scripts.backfill_from_g2b._latest", return_value=None),
        patch("scripts.backfill_from_g2b.collect_bids") as mock_collect,
        patch("scripts.backfill_from_g2b._refresh_aggregates"),
        patch(
            "scripts.run_data_reconciliation.run_reconciliation", return_value=0
        ) as mock_reconcile,
    ):
        mock_collect.return_value = {
            "status": "success",
            "announcement_count": 5,
            "result_count": 5,
        }

        # 1. sync_downstream=True: run_reconciliation이 호출되고 반환코드가 전파됨
        ret = await _backfill(
            categories=["Cnstwk"],
            since="20260827",
            dry_run=False,
            until="20260827",
            sync_downstream=True,
        )
        assert ret == 0
        assert mock_reconcile.call_count == 1

        # 2. sync_downstream=False: run_reconciliation이 호출되지 않음
        mock_reconcile.reset_mock()
        ret_no_sync = await _backfill(
            categories=["Cnstwk"],
            since="20260827",
            dry_run=False,
            until="20260827",
            sync_downstream=False,
        )
        assert ret_no_sync == 0
        assert mock_reconcile.call_count == 0


# ---------------------------------------------------------------------------
# ChromaDB 대조 범위: KB 가 일부러 빼는 취소공고 회귀 시험
# ---------------------------------------------------------------------------

COLLECTED_AT = datetime(2026, 12, 1, 9, 0, 0)
CANCELLED = "취소공고"


@pytest.fixture
def announcement_session():
    """bid_announcements 테이블만 있는 SQLite 인메모리 세션.

    최신 차수·취소 제외 판정을 실제 SQL 로 검증하기 위해 목 세션이 아니라
    운영과 같은 ORM 문장을 실행합니다. DML 은 시험이 직접 넣습니다.
    """
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    session = factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _add_announcement_row(
    session,
    *,
    bid_ntce_no: str,
    bid_ntce_ord: str = "000",
    ntce_kind_nm: str | None = None,
    day_offset: int = 0,
) -> BidAnnouncement:
    """같은 공고번호의 차수 행을 하나 넣습니다."""
    row = BidAnnouncement(
        bid_ntce_no=bid_ntce_no,
        bid_ntce_ord=bid_ntce_ord,
        category="Servc",
        ntce_kind_nm=ntce_kind_nm,
        bid_ntce_dt=datetime(2026, 11, 20, 10, 0, 0) + timedelta(days=day_offset),
        collected_at=COLLECTED_AT,
    )
    session.add(row)
    return row


def _seed_cancelled_and_live_notices(session) -> None:
    """취소공고와 유효 공고를 섞어 넣습니다.

    CANCEL_ONLY: 유일한 차수가 취소공고입니다(KB 색인 제외 대상).
    CANCEL_LATEST: 000 은 유효, 001 이 취소공고입니다. 최신 차수가 취소공고이므로
      KB 는 이 공고를 색인하지 않으며, 이전 차수를 대신 넣지도 않습니다.
    RECANCELLED: 000 이 취소공고, 001 이 재공고입니다. 최신 차수가 유효하므로
      KB 색인 대상입니다.
    LIVE_ONLY: 유효 공고이고 KB 색인 대상입니다.
    """
    _add_announcement_row(session, bid_ntce_no="R26BK00000001", ntce_kind_nm=CANCELLED)
    _add_announcement_row(session, bid_ntce_no="R26BK00000002", bid_ntce_ord="000")
    _add_announcement_row(
        session, bid_ntce_no="R26BK00000002", bid_ntce_ord="001", ntce_kind_nm=CANCELLED
    )
    _add_announcement_row(session, bid_ntce_no="R26BK00000003", ntce_kind_nm=CANCELLED)
    _add_announcement_row(
        session, bid_ntce_no="R26BK00000003", bid_ntce_ord="001", ntce_kind_nm="재공고"
    )
    _add_announcement_row(session, bid_ntce_no="R26BK00000004")
    session.commit()


def test_kb_scoped_notice_numbers_matches_kb_source_scope(announcement_session):
    """KB 원천과 같은 범위(최신 차수 1행, 최신 차수가 취소공고면 제외)로 모으는지 검증."""
    from scripts.run_data_reconciliation import get_kb_scoped_announcement_notice_numbers

    _seed_cancelled_and_live_notices(announcement_session)

    scoped = get_kb_scoped_announcement_notice_numbers(announcement_session)
    assert scoped == {"R26BK00000003", "R26BK00000004"}

    # Meilisearch 공고 색인 대조용 집합은 취소공고도 담아야 한다.
    all_notices = get_db_announcement_notice_numbers(announcement_session)
    assert all_notices == {
        "R26BK00000001",
        "R26BK00000002",
        "R26BK00000003",
        "R26BK00000004",
    }


def test_chroma_check_passes_when_only_latest_cancelled_notice_is_absent(announcement_session):
    """최신 차수가 취소공고인 공고가 ChromaDB 에 없어도 누락으로 세지 않는지 검증.

    이것이 결함의 반례입니다. KB 가 일부러 빼는 공고를 누락으로 세면 하류 동기화가
    fail-closed 로 멈춥니다.
    """
    from scripts.run_data_reconciliation import get_kb_scoped_announcement_notice_numbers

    _seed_cancelled_and_live_notices(announcement_session)

    res = verify_reconciliation(
        announcement_session,
        db_kb_scope_fetcher=get_kb_scoped_announcement_notice_numbers,
        db_result_fetcher=lambda db, **kw: set(),
        chroma_fetcher=lambda: {"R26BK00000003", "R26BK00000004"},
        meili_announcement_fetcher=lambda: {
            "R26BK00000001",
            "R26BK00000002",
            "R26BK00000003",
            "R26BK00000004",
        },
        meili_result_fetcher=lambda: set(),
    )

    assert res["missing_in_chroma_announcement"] == set()
    assert res["passed"] is True
    assert res["db_kb_scope_count"] == 2
    assert res["db_announcement_count"] == 4


def test_chroma_check_still_fails_when_live_notice_is_absent(announcement_session):
    """유효한 최신 공고가 ChromaDB 에 없으면 실제 누락으로 실패하는지 검증."""
    from scripts.run_data_reconciliation import get_kb_scoped_announcement_notice_numbers

    _seed_cancelled_and_live_notices(announcement_session)

    res = verify_reconciliation(
        announcement_session,
        db_kb_scope_fetcher=get_kb_scoped_announcement_notice_numbers,
        db_result_fetcher=lambda db, **kw: set(),
        chroma_fetcher=lambda: {"R26BK00000003"},
        meili_announcement_fetcher=lambda: {
            "R26BK00000001",
            "R26BK00000002",
            "R26BK00000003",
            "R26BK00000004",
        },
        meili_result_fetcher=lambda: set(),
    )

    assert res["passed"] is False
    assert res["missing_in_chroma_announcement"] == {"R26BK00000004"}


def test_chroma_check_fails_when_previous_order_is_not_indexed(announcement_session):
    """최신 차수가 취소공고일 때 이전 차수를 색인 근거로 인정하지 않는지 검증.

    KB 는 이전 차수를 대신 넣지 않으므로, 취소되지 않은 이전 차수만 색인되어 있어도
    통과가 아닙니다. 최신 차수가 취소공고면 아예 대조 대상이 아닙니다.
    """
    from scripts.run_data_reconciliation import get_kb_scoped_announcement_notice_numbers

    _seed_cancelled_and_live_notices(announcement_session)

    res = verify_reconciliation(
        announcement_session,
        db_kb_scope_fetcher=get_kb_scoped_announcement_notice_numbers,
        db_result_fetcher=lambda db, **kw: set(),
        chroma_fetcher=lambda: set(),
        meili_announcement_fetcher=lambda: {
            "R26BK00000001",
            "R26BK00000002",
            "R26BK00000003",
            "R26BK00000004",
        },
        meili_result_fetcher=lambda: set(),
    )

    assert res["missing_in_chroma_announcement"] == {"R26BK00000003", "R26BK00000004"}


def test_meili_announcement_check_still_counts_cancelled_notice(announcement_session):
    """Meilisearch 공고 색인 대조는 취소공고도 담으므로 그 누락을 계속 잡는지 검증.

    색인 문서는 최신 차수를 취소 여부와 무관하게 담고 목록 조회에서 is_cancelled 로
    거르므로, 검색 색인 대조까지 취소공고를 빼면 실제 색인 누락을 놓칩니다.
    """
    from scripts.run_data_reconciliation import get_kb_scoped_announcement_notice_numbers

    _seed_cancelled_and_live_notices(announcement_session)

    res = verify_reconciliation(
        announcement_session,
        db_kb_scope_fetcher=get_kb_scoped_announcement_notice_numbers,
        db_result_fetcher=lambda db, **kw: set(),
        chroma_fetcher=lambda: {"R26BK00000003", "R26BK00000004"},
        meili_announcement_fetcher=lambda: {
            "R26BK00000002",
            "R26BK00000003",
            "R26BK00000004",
        },
        meili_result_fetcher=lambda: set(),
    )

    assert res["passed"] is False
    assert res["missing_in_chroma_announcement"] == set()
    assert res["missing_in_meili_announcement"] == {"R26BK00000001"}


def test_chroma_check_uses_kb_scope_when_no_fetcher_injected(announcement_session):
    """fetcher 를 주입하지 않는 기본 분기도 KB 색인 범위로 대조하는지 검증.

    프로덕션 진입점 main() 과 backfill --sync-downstream 은 db_kb_scope_fetcher 를
    주입하지 않습니다. 주입 없이 호출하면 verify_reconciliation 이
    get_kb_scoped_announcement_notice_numbers 로 DB 쪽 집합을 직접 만들어야 하며,
    전체 차수 집합으로 회귀하면 취소공고가 누락으로 세어져 이 시험이 실패합니다.
    """
    _seed_cancelled_and_live_notices(announcement_session)

    res = verify_reconciliation(
        announcement_session,
        db_result_fetcher=lambda db, **kw: set(),
        chroma_fetcher=lambda: {"R26BK00000003", "R26BK00000004"},
        meili_announcement_fetcher=lambda: {
            "R26BK00000001",
            "R26BK00000002",
            "R26BK00000003",
            "R26BK00000004",
        },
        meili_result_fetcher=lambda: set(),
    )

    assert res["db_kb_scope_count"] == 2
    assert res["db_announcement_count"] == 4
    assert res["missing_in_chroma_announcement"] == set()
    assert res["passed"] is True
