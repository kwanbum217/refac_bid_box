"""02 카드 규칙 버전 읽기 필터·자동 재분석·일괄 재분석 스크립트 시험.

규칙 버전을 올린 뒤 옛 버전(`v1`) 행이 운영 DB 에 남아 있어도 사용자 화면에는
현재 버전(`v2`) 값만 보여야 합니다. 옛 행은 지우지 않고 읽기 경로에서 거르며,
옛 버전 행만 남은 공고는 저장된 첨부로 다시 분석합니다. 새 심볼 import 는 시험
함수 안에서 해서 기준 코드에서 수집 오류가 아니라 단언 실패로 드러나게 합니다.
SQLite 인메모리·임시 파일 DB 만 쓰고 운영 DB·Redis·Docker 에 붙지 않습니다.
"""

from __future__ import annotations

import asyncio
import importlib
import io
from datetime import timedelta
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.app.core.db import Base
from src.app.core.timeutil import utcnow
from src.app.models.attachments import (
    ATTACHMENT_STATUS_STORED,
    BidAttachmentFile,
    BidAttachmentText,
    BidRiskFinding,
)
from src.app.models.bids import BidAnnouncement
from src.app.services.copilot.risk_scan import RULE_VERSION as CURRENT_RISK_VERSION

NOTICE_NO = "R26BK00000201"
NOTICE_ORD = "000"
CATEGORY = "Servc"
INSTITUTION = "서울특별시교육청"
DELAY_TEXT = "지체상금률은 지체일수 1일당 1.5/1000로 한다."


def _risk_module() -> Any:
    return importlib.import_module("src.app.services.copilot.risk_findings")


def _collect_trigger() -> Any:
    return importlib.import_module("src.app.services.copilot.collect_trigger")


def _script_module() -> Any:
    return importlib.import_module("scripts.copilot_risk_reanalyze")


def _seed_notice(
    db: Any,
    no: str = NOTICE_NO,
    ord_: str = NOTICE_ORD,
    *,
    bid_clse_dt: Any = None,
) -> BidAnnouncement:
    now = utcnow()
    row = BidAnnouncement(
        bid_ntce_no=no,
        bid_ntce_ord=ord_,
        bid_ntce_nm="경비 용역",
        dminstt_nm=INSTITUTION,
        category=CATEGORY,
        presmpt_prce=100_000_000,
        base_amount=100_000_000,
        bid_ntce_dt=now,
        bid_clse_dt=bid_clse_dt or (now + timedelta(days=7)),
        collected_at=now,
        raw_data={},
    )
    db.add(row)
    db.commit()
    return row


def _seed_stored_attachment(
    db: Any,
    no: str = NOTICE_NO,
    ord_: str = NOTICE_ORD,
    *,
    texts: list[tuple[str, int, str]] | None = None,
) -> BidAttachmentFile:
    stored = BidAttachmentFile(
        bid_ntce_no=no,
        bid_ntce_ord=ord_,
        seq=1,
        file_name="공고문.pdf",
        ext="pdf",
        size=1024,
        sha256="b" * 64,
        status=ATTACHMENT_STATUS_STORED,
        stored_path=f"data/attachments/{no}/{ord_}/1.pdf",
        fetched_at=utcnow(),
    )
    db.add(stored)
    db.flush()
    for extractor, page, text in [("pdfplumber", 2, DELAY_TEXT)] if texts is None else texts:
        db.add(
            BidAttachmentText(
                file_id=stored.id,
                page_or_para=page,
                text=text,
                extractor=extractor,
                extracted_at=utcnow(),
            )
        )
    db.commit()
    return stored


def _add_finding(
    db: Any,
    no: str = NOTICE_NO,
    ord_: str = NOTICE_ORD,
    *,
    rule_version: str = "v1",
    level: str = "high",
    value: str = "31",
    clause: str = "unilateral_change",
) -> BidRiskFinding:
    row = BidRiskFinding(
        bid_ntce_no=no,
        bid_ntce_ord=ord_,
        clause=clause,
        value=value,
        unit="days",
        baseline=None,
        level=level,
        file_id=None,
        location="page:2",
        quote="계약기간은 2027년 12월 31일까지로 한다.",
        method="rule",
        rule_version=rule_version,
        created_at=utcnow(),
    )
    db.add(row)
    db.commit()
    return row


class _FakeRedis:
    """카드 경로가 쓰는 동기 Redis 대역입니다."""

    def __init__(self) -> None:
        self.values: dict[str, Any] = {}

    def client(self) -> Any:
        return self

    def get(self, key: str) -> Any:
        return self.values.get(key)

    def set(self, key: str, value: Any, ex: int | None = None, nx: bool = False) -> Any:
        if nx and key in self.values:
            return None
        self.values[key] = value
        return True

    def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if self.values.pop(key, None) is not None:
                removed += 1
        return removed


class _AsyncRedis:
    """Arq 작업 쪽이 쓰는 비동기 Redis 대역입니다."""

    def __init__(self) -> None:
        self.values: dict[str, Any] = {}

    async def set(self, key: str, value: Any, ex: int | None = None) -> bool:
        self.values[key] = value
        return True

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if self.values.pop(key, None) is not None:
                removed += 1
        return removed


# --------------------------------------------------------------------------- #
# 읽기 경로 필터
# --------------------------------------------------------------------------- #


def test_load_findings_returns_current_version_only(isolated_db) -> None:
    """(a) v1·v2 행이 함께 있으면 load_findings 는 v2 만 돌려줍니다."""
    module = _risk_module()
    _seed_notice(isolated_db)
    _add_finding(isolated_db, rule_version="v1", value="31")
    _add_finding(isolated_db, rule_version=CURRENT_RISK_VERSION, level="normal", value="2027-12-31")

    rows = module.load_findings(isolated_db, [(NOTICE_NO, NOTICE_ORD)])[(NOTICE_NO, NOTICE_ORD)]

    assert [row.rule_version for row in rows] == [CURRENT_RISK_VERSION]
    assert [row.value for row in rows] == ["2027-12-31"]


def test_load_findings_is_empty_for_legacy_only_notice(isolated_db) -> None:
    """(b) v1 행만 있으면 load_findings 결과는 빈 튜플입니다."""
    module = _risk_module()
    _seed_notice(isolated_db)
    _add_finding(isolated_db, rule_version="v1", value="31")

    rows = module.load_findings(isolated_db, [(NOTICE_NO, NOTICE_ORD)])[(NOTICE_NO, NOTICE_ORD)]

    assert rows == ()


def test_cards_and_summary_hide_legacy_rows(isolated_db) -> None:
    """카드·3줄 요약 표시 경로도 옛 버전 행을 노출하지 않습니다."""
    cards = importlib.import_module("src.app.services.copilot.cards")
    summary = importlib.import_module("src.app.services.copilot.summary")
    _seed_notice(isolated_db)
    legacy = _add_finding(isolated_db, rule_version="v1", value="31")

    assert cards._visible_findings([legacy]) == []
    assert summary._risk_line([legacy], 1, True) == "통상 기준 이내 · 발견 0건"


def test_bulk_high_count_ignores_legacy_rows(isolated_db) -> None:
    """(c) 목록 칩 높음 건수는 옛 버전 high 행을 세지 않습니다."""
    bulk_facts = importlib.import_module("src.app.services.copilot.bulk_facts")
    legacy_no = "R26BK00000211"
    current_no = "R26BK00000212"
    _seed_notice(isolated_db, no=legacy_no)
    _seed_notice(isolated_db, no=current_no)
    _add_finding(isolated_db, no=legacy_no, rule_version="v1", level="high")
    _add_finding(isolated_db, no=current_no, rule_version=CURRENT_RISK_VERSION, level="high")

    scope = bulk_facts.load_notice_scope_bulk(
        isolated_db,
        [(legacy_no, NOTICE_ORD), (current_no, NOTICE_ORD)],
        user_id=1,
    )

    assert scope.high_risk_counts[(legacy_no, NOTICE_ORD)] == 0
    assert scope.high_risk_counts[(current_no, NOTICE_ORD)] == 1


# --------------------------------------------------------------------------- #
# 자동 재분석 요청
# --------------------------------------------------------------------------- #


def test_request_collection_queues_reanalysis_for_legacy_only(isolated_db, monkeypatch) -> None:
    """(d) 저장된 첨부 + v1 행만 있으면 수집 대신 재분석 작업을 큐에 넣습니다."""
    trigger = _collect_trigger()
    _seed_notice(isolated_db)
    _seed_stored_attachment(isolated_db)
    _add_finding(isolated_db, rule_version="v1", value="31")

    reanalyzed: list[tuple[str, str]] = []
    collected: list[tuple[str, str]] = []
    monkeypatch.setattr(
        trigger,
        "_enqueue_reanalyze_job",
        lambda no, ord_: reanalyzed.append((no, ord_)) or True,
        raising=False,
    )
    monkeypatch.setattr(
        trigger,
        "_enqueue_collect_job",
        lambda no, ord_: collected.append((no, ord_)) or True,
    )
    redis = _FakeRedis()

    result = trigger.request_collection(
        isolated_db, redis, bid_ntce_no=NOTICE_NO, bid_ntce_ord=NOTICE_ORD
    )

    assert result == "queued"
    assert reanalyzed == [(NOTICE_NO, NOTICE_ORD)]
    assert collected == []


def test_request_collection_does_not_requeue_while_locked(isolated_db, monkeypatch) -> None:
    """재분석 요청이 잠금 중이면 다시 큐에 넣지 않고 in_progress 를 돌려줍니다."""
    trigger = _collect_trigger()
    _seed_notice(isolated_db)
    _seed_stored_attachment(isolated_db)
    _add_finding(isolated_db, rule_version="v1", value="31")

    reanalyzed: list[tuple[str, str]] = []
    monkeypatch.setattr(
        trigger,
        "_enqueue_reanalyze_job",
        lambda no, ord_: reanalyzed.append((no, ord_)) or True,
        raising=False,
    )
    redis = _FakeRedis()

    first = trigger.request_collection(isolated_db, redis, bid_ntce_no=NOTICE_NO)
    second = trigger.request_collection(isolated_db, redis, bid_ntce_no=NOTICE_NO)

    assert first == "queued"
    assert second == "in_progress"
    assert reanalyzed == [(NOTICE_NO, NOTICE_ORD)]


def test_request_collection_keeps_stored_for_notice_without_findings(
    isolated_db, monkeypatch
) -> None:
    """(e) 첨부가 저장돼 있고 결과가 0행이면 지금처럼 stored 입니다."""
    trigger = _collect_trigger()
    _seed_notice(isolated_db)
    _seed_stored_attachment(isolated_db)

    queued: list[tuple[str, str]] = []
    monkeypatch.setattr(
        trigger,
        "_enqueue_reanalyze_job",
        lambda no, ord_: queued.append((no, ord_)) or True,
        raising=False,
    )
    redis = _FakeRedis()

    result = trigger.request_collection(isolated_db, redis, bid_ntce_no=NOTICE_NO)

    assert result == "stored"
    assert queued == []
    assert redis.values == {}


def test_request_collection_keeps_stored_when_current_rules_find_nothing(
    isolated_db, monkeypatch
) -> None:
    """v1 행만 있어도 현재 규칙으로 0건이면 재분석을 반복하지 않고 stored 입니다."""
    trigger = _collect_trigger()
    _seed_notice(isolated_db)
    _seed_stored_attachment(isolated_db, texts=[("pdfplumber", 1, "청사 경비 업무이다.")])
    _add_finding(isolated_db, rule_version="v1", value="31")

    queued: list[tuple[str, str]] = []
    monkeypatch.setattr(
        trigger, "_enqueue_reanalyze_job", lambda no, ord_: queued.append((no, ord_)) or True
    )
    redis = _FakeRedis()

    result = trigger.request_collection(isolated_db, redis, bid_ntce_no=NOTICE_NO)

    assert result == "stored"
    assert queued == []
    assert redis.values == {}


# --------------------------------------------------------------------------- #
# 작업과 일괄 재분석 스크립트
# --------------------------------------------------------------------------- #


def _temp_db(tmp_path: Any) -> Any:
    engine = create_engine(f"sqlite:///{tmp_path / 'risk.db'}")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, autocommit=False, autoflush=False)


def test_analyze_stored_notice_task_reanalyzes_without_download(tmp_path, monkeypatch) -> None:
    tasks = importlib.import_module("src.tasks.scheduled_tasks")
    factory = _temp_db(tmp_path)
    session = factory()
    try:
        _seed_notice(session)
        _seed_stored_attachment(session)
        _add_finding(session, rule_version="v1", value="31")
    finally:
        session.close()
    monkeypatch.setattr(tasks, "SessionLocal", factory)

    result = asyncio.run(
        tasks.analyze_stored_notice({"redis": _AsyncRedis()}, NOTICE_NO, NOTICE_ORD)
    )

    assert result["status"] == "success"
    assert result["findings"] >= 1
    session = factory()
    try:
        versions = sorted({row.rule_version for row in session.query(BidRiskFinding).all()})
    finally:
        session.close()
    assert versions == ["v1", CURRENT_RISK_VERSION]


def test_reanalyze_script_dry_run_and_apply(tmp_path) -> None:
    """(f) 드라이런은 쓰지 않고, --apply 는 v2 행을 만들며 v1 행은 남깁니다."""
    script = _script_module()
    factory = _temp_db(tmp_path)
    session = factory()
    try:
        _seed_notice(session)
        _seed_stored_attachment(session)
        _add_finding(session, rule_version="v1", value="31")
    finally:
        session.close()

    summary = script.reanalyze_legacy_notices(factory, apply=False, out=io.StringIO())
    session = factory()
    try:
        before = sorted(row.rule_version for row in session.query(BidRiskFinding).all())
    finally:
        session.close()
    assert summary["targets"] == 1
    assert summary["apply"] is False
    assert before == ["v1"]

    summary = script.reanalyze_legacy_notices(factory, apply=True)
    session = factory()
    try:
        after = sorted(row.rule_version for row in session.query(BidRiskFinding).all())
        new_rows = [
            row for row in session.query(BidRiskFinding) if row.rule_version == CURRENT_RISK_VERSION
        ]
    finally:
        session.close()

    assert summary["success"] == 1
    assert summary["failed"] == 0
    assert summary["results"][0]["new_rows"] == len(new_rows)
    assert new_rows, "재분석이 현재 규칙 버전 행을 만들지 않았습니다."
    assert after.count("v1") == 1
