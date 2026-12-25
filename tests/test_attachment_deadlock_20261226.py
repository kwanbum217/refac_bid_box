"""첨부 수집·원문 분석 저장의 MySQL 교착 방지 시험.

2026-12-26 운영에서 새 공고 두 건의 첨부를 동시에 수집하다 교착 1213 이 났습니다.
지울 행이 없는 DELETE 가 인덱스 간격을 잠근 것이 원인입니다. SQLite 시험은 실행된
SQL 순서를 확인하고, MySQL 시험은 `MYSQL_TEST_URL` 이 있을 때만 전용 스키마
`concurrency_test` 에서 두 트랜잭션을 겹쳐 돌립니다.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from src.app.models.attachments import BidAttachmentFile, BidAttachmentText, BidRiskFinding
from src.app.services.attachments import store
from src.app.services.attachments.extract import AttachmentExtractionError, TextUnit
from src.app.services.copilot.risk_findings import analyze_notice

NOTICE_A = "R26BK01477992"
NOTICE_B = "R26BK01881839"
NOTICE_ORD = "000"
RISK_TEXT = "지체상금률은 지체일수 1일당 1.5/1000로 한다."
TABLES = [BidAttachmentFile.__table__, BidAttachmentText.__table__, BidRiskFinding.__table__]


def _raw_data(notice_no: str) -> dict[str, str]:
    return {
        "ntceSpecDocUrl1": f"https://www.g2b.go.kr/{notice_no}.pdf",
        "ntceSpecFileNm1": "notice.pdf",
    }


def _collect(
    session: Session,
    notice_no: str,
    root: Path,
    *,
    body: bytes = b"%PDF-1.4 first",
    force: bool = False,
) -> store.CollectResult:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        return store.collect_notice(
            session,
            bid_ntce_no=notice_no,
            bid_ntce_ord=NOTICE_ORD,
            raw_data=_raw_data(notice_no),
            client=client,
            storage_root=root,
            force=force,
        )


def _analyze(session: Session, notice_no: str) -> list[BidRiskFinding]:
    return analyze_notice(
        session,
        bid_ntce_no=notice_no,
        bid_ntce_ord=NOTICE_ORD,
        contract_kind="service",
        contract_scope="local",
    )


def _fake_extract(monkeypatch: pytest.MonkeyPatch, log: list[str] | None = None) -> None:
    def extract(data: bytes, file_name: str) -> list[TextUnit]:
        if log is not None:
            log.append("EXTRACT")
        label = data.decode("latin-1").split()[-1]
        return [TextUnit("page", 1, f"{RISK_TEXT} {label}")]

    monkeypatch.setattr(store, "extract_text", extract)


@pytest.fixture
def sql_log(isolated_db: Session) -> Iterator[list[str]]:
    log: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        log.append(" ".join(statement.split()))

    engine = isolated_db.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    yield log
    event.remove(engine, "before_cursor_execute", record)


def _deletes(log: list[str]) -> list[str]:
    return [line for line in log if line.startswith("DELETE")]


def _texts(session: Session) -> list[str]:
    return list(session.scalars(select(BidAttachmentText.text).order_by(BidAttachmentText.id)))


def test_new_attachment_is_saved_without_delete_after_extraction(
    isolated_db: Session,
    sql_log: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_extract(monkeypatch, sql_log)

    result = _collect(isolated_db, NOTICE_A, tmp_path)

    assert result.stored == (1,)
    assert _texts(isolated_db) == [f"{RISK_TEXT} first"]
    assert _deletes(sql_log) == []
    writes = [i for i, line in enumerate(sql_log) if line.startswith(("INSERT", "UPDATE"))]
    assert sql_log.index("EXTRACT") < min(writes)


def test_recollect_replaces_texts_by_primary_key_after_extraction(
    isolated_db: Session,
    sql_log: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_extract(monkeypatch, sql_log)
    _collect(isolated_db, NOTICE_A, tmp_path)
    sql_log.clear()

    _collect(isolated_db, NOTICE_A, tmp_path, body=b"%PDF-1.4 second", force=True)

    assert _texts(isolated_db) == [f"{RISK_TEXT} second"]
    deletes = _deletes(sql_log)
    assert len(deletes) == 1
    assert "WHERE bid_attachment_texts.id IN" in deletes[0]
    assert sql_log.index("EXTRACT") < sql_log.index(deletes[0])


def test_recollect_extraction_failure_still_removes_old_texts(
    isolated_db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_extract(monkeypatch)
    _collect(isolated_db, NOTICE_A, tmp_path)

    def broken(data: bytes, file_name: str) -> list[TextUnit]:
        raise AttachmentExtractionError("손상")

    monkeypatch.setattr(store, "extract_text", broken)
    _collect(isolated_db, NOTICE_A, tmp_path, body=b"%PDF-1.4 second", force=True)

    row = isolated_db.scalars(select(BidAttachmentFile)).one()
    assert row.error == "텍스트를 추출하지 못했습니다: 손상"
    assert _texts(isolated_db) == []


def test_analyze_deletes_findings_only_when_they_exist(
    isolated_db: Session,
    sql_log: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_extract(monkeypatch)
    _collect(isolated_db, NOTICE_A, tmp_path)
    sql_log.clear()

    first = [(row.clause, row.value, row.quote) for row in _analyze(isolated_db, NOTICE_A)]
    isolated_db.commit()

    assert first
    assert _deletes(sql_log) == []

    second = [(row.clause, row.value, row.quote) for row in _analyze(isolated_db, NOTICE_A)]
    isolated_db.commit()

    stored = isolated_db.scalars(select(BidRiskFinding)).all()
    assert second == first
    assert [(row.clause, row.value, row.quote) for row in stored] == first
    deletes = _deletes(sql_log)
    assert len(deletes) == 1
    assert "WHERE bid_risk_findings.id IN" in deletes[0]


@pytest.fixture
def mysql_engine() -> Iterator[Engine]:
    url = os.getenv("MYSQL_TEST_URL")
    if not url:
        pytest.skip("MYSQL_TEST_URL이 설정되지 않아 MySQL 교착 재현 시험을 건너뜁니다.")
    parsed = make_url(url)
    if not parsed.drivername.startswith("mysql"):
        pytest.skip("MYSQL_TEST_URL이 MySQL 방언이 아니어서 건너뜁니다.")
    server = create_engine(parsed, connect_args={"connect_timeout": 3})
    try:
        with server.begin() as connection:
            connection.execute(
                text(
                    "CREATE DATABASE IF NOT EXISTS concurrency_test "
                    "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
            )
    except Exception as exc:
        pytest.skip(f"MySQL 8 인스턴스에 접속할 수 없어 건너뜁니다: {exc}")
    finally:
        server.dispose()

    engine = create_engine(parsed.set(database="concurrency_test"))
    metadata = BidAttachmentFile.metadata
    metadata.drop_all(engine, tables=TABLES)
    metadata.create_all(engine, tables=TABLES)
    yield engine
    metadata.drop_all(engine, tables=TABLES)
    engine.dispose()


def _run_overlapped(engine: Engine, work: Callable[[Session, str], None]) -> list[str]:
    """두 트랜잭션을 DELETE 직후와 INSERT 직후에서 만나게 해 겹쳐 돌립니다.

    지울 행이 없는 DELETE 를 둘 다 실행하면 서로의 간격 잠금 때문에 INSERT 에서
    교착합니다. INSERT 직후의 만남은 두 트랜잭션이 커밋 전에 함께 쓸 수 있었는지
    확인합니다.
    """
    barriers = {"DELETE": threading.Barrier(2), "INSERT": threading.Barrier(2)}
    insert_tables = ("INSERT INTO bid_attachment_texts", "INSERT INTO bid_risk_findings")
    seen = threading.local()
    errors: list[str] = []

    def meet(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if statement.startswith("DELETE"):
            kind = "DELETE"
        elif statement.startswith(insert_tables):
            kind = "INSERT"
        else:
            return
        if getattr(seen, kind, False):
            return
        setattr(seen, kind, True)
        barriers[kind].wait(timeout=10)

    def run(notice_no: str) -> None:
        session = sessionmaker(bind=engine, autocommit=False, autoflush=False)()
        try:
            work(session, notice_no)
            session.commit()
        except Exception as exc:
            errors.append(f"{notice_no}: {exc!r}")
            for barrier in barriers.values():
                barrier.abort()
        finally:
            session.close()

    event.listen(engine, "after_cursor_execute", meet)
    try:
        threads = [threading.Thread(target=run, args=(no,)) for no in (NOTICE_A, NOTICE_B)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
    finally:
        event.remove(engine, "after_cursor_execute", meet)
    return errors


@pytest.mark.mysql_integration
def test_mysql_concurrent_new_collect_has_no_deadlock(
    mysql_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_extract(monkeypatch)

    errors = _run_overlapped(
        mysql_engine, lambda session, no: _collect(session, no, tmp_path) and None
    )

    assert errors == []
    with Session(mysql_engine) as session:
        assert len(_texts(session)) == 2


@pytest.mark.mysql_integration
def test_mysql_concurrent_first_analysis_has_no_deadlock(
    mysql_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_extract(monkeypatch)
    with Session(mysql_engine, autoflush=False) as session:
        for notice_no in (NOTICE_A, NOTICE_B):
            _collect(session, notice_no, tmp_path)

    errors = _run_overlapped(mysql_engine, lambda session, no: _analyze(session, no) and None)

    assert errors == []
    with Session(mysql_engine) as session:
        notices = set(session.scalars(select(BidRiskFinding.bid_ntce_no)))
        assert notices == {NOTICE_A, NOTICE_B}
