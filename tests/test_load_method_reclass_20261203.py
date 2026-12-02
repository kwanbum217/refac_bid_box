"""
tests/test_load_method_reclass_20261203.py

낙찰방법 재분류 결과 JSONL 로더 계약 검증.

SQLite 인메모리 DB 와 임시 JSONL 만 씁니다. 운영 DB·Docker 에 접속하지
않습니다. 새 모듈 import 는 기준 코드에서 수집 오류가 아니라 단언 실패가 되도록
시험 함수 안에서 합니다.
"""

from __future__ import annotations

import importlib
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

PROJECT_ROOT = Path(__file__).resolve().parents[1]
LOADER_PATH = PROJECT_ROOT / "scripts" / "load_method_reclass.py"
LOADER_MODULE = "scripts.load_method_reclass"
TABLE = "notice_method_reclassifications"


def _load_loader() -> Any:
    assert LOADER_PATH.exists(), "로더 스크립트가 없습니다"
    try:
        return importlib.import_module(LOADER_MODULE)
    except ImportError:
        pytest.fail("로더 스크립트를 불러오지 못했습니다")


def _engine() -> Engine:
    from src.app.models.attachments import BidAttachmentFile
    from src.app.models.method_reclass import NoticeMethodReclassification

    engine = create_engine("sqlite:///:memory:")
    BidAttachmentFile.__table__.create(engine)
    NoticeMethodReclassification.__table__.create(engine)
    return engine


def _model() -> Any:
    from src.app.models.method_reclass import NoticeMethodReclassification

    return NoticeMethodReclassification


def _payload(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "bid_ntce_no": "R26BK01871409",
        "bid_ntce_ord": "000",
        "category": "Servc",
        "source_method_code": "낙030022",
        "verdict": "not_qualification",
        "standard_name": None,
        "standard_issuer": None,
        "standard_ref": None,
        "rule_key": None,
        "pass_score": None,
        "location": "표 1 셀 3",
        "quote": "소액수의 견적 공고",
        "rule_version": "r1-20261203",
        "judged_at": "2026-12-02T16:50:55+00:00",
        "files_total": 6,
        "files_used": 4,
        "extract_failed": False,
        "error": None,
    }
    row.update(overrides)
    return row


def _write(path: Path, payloads: list[Any]) -> Path:
    lines: list[str] = []
    for payload in payloads:
        lines.append(
            payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _count(engine: Engine) -> int:
    model = _model()
    with Session(engine) as session:
        return int(session.execute(sa.select(sa.func.count()).select_from(model)).scalar_one())


def _rows(engine: Engine) -> list[Any]:
    model = _model()
    with Session(engine) as session:
        return list(session.execute(sa.select(model).order_by(model.id)).scalars().all())


class _TrackingSession:
    """rollback 호출 여부를 기록하는 세션 대역."""

    def __init__(self, inner: Session) -> None:
        self.inner = inner
        self.rolled_back = False

    def rollback(self) -> None:
        self.rolled_back = True
        self.inner.rollback()

    def close(self) -> None:
        self.inner.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


def test_dry_run_writes_nothing_and_never_opens_a_session(tmp_path: Path) -> None:
    """dry-run 은 행 수를 세기만 하고 DB 세션을 열지 않는다."""
    loader = _load_loader()
    engine = _engine()
    path = _write(
        tmp_path / "rows.jsonl",
        [_payload(), _payload(bid_ntce_no="R26BK01871330", verdict="undetermined")],
    )

    def forbidden_session() -> Any:
        raise AssertionError("dry-run 에서 DB 세션을 열었습니다")

    try:
        summary = loader.run([path], execute=False, session_factory=forbidden_session)

        assert summary["status"] == "dry_run"
        assert summary["execute"] is False
        assert summary["rows_to_write"] == 2
        assert summary["rows_written"] == 0
        assert summary["batches"] == []
        assert summary["verdicts"] == {"not_qualification": 1, "undetermined": 1}
        assert _count(engine) == 0
    finally:
        engine.dispose()


def test_execute_upserts_rows_and_ignores_extra_fields(tmp_path: Path) -> None:
    """--execute 는 행을 적재하고 JSONL 부가 필드는 무시한다."""
    loader = _load_loader()
    engine = _engine()
    path = _write(
        tmp_path / "rows.jsonl",
        [
            _payload(
                pass_score=85.0,
                location="p.12",
                quote="정량평가 배점 합계 85점 이상이면 적격으로 본다.",
                unknown_extra_field="버려야 한다",
            ),
            _payload(bid_ntce_no="R26BK01871330", bid_ntce_ord="001", verdict="qualification"),
        ],
    )
    factory = sessionmaker(bind=engine)

    try:
        summary = loader.run([path], execute=True, session_factory=factory)

        assert summary["status"] == "ok"
        assert summary["rows_written"] == 2
        assert len(summary["batches"]) == 1
        assert _count(engine) == 2

        rows = _rows(engine)
        first = rows[0]
        assert first.bid_ntce_no == "R26BK01871409"
        assert first.category == "Servc"
        assert first.source_method_code == "낙030022"
        assert first.verdict == "not_qualification"
        assert Decimal(first.pass_score) == Decimal("85.00")
        assert first.file_id is None
        assert first.location == "p.12"
        assert first.rule_version == "r1-20261203"
        assert first.judged_at == datetime(2026, 12, 2, 16, 50, 55)
        assert not hasattr(first, "files_total")
        assert not hasattr(first, "unknown_extra_field")
    finally:
        engine.dispose()


def test_reloading_same_file_is_idempotent(tmp_path: Path) -> None:
    """같은 파일을 두 번 적재해도 행이 늘지 않는다."""
    loader = _load_loader()
    engine = _engine()
    path = _write(
        tmp_path / "rows.jsonl",
        [_payload(), _payload(bid_ntce_no="R26BK01871330")],
    )
    factory = sessionmaker(bind=engine)

    try:
        loader.run([path], execute=True, session_factory=factory)
        summary = loader.run([path], execute=True, session_factory=factory)

        assert summary["status"] == "ok"
        assert summary["rows_written"] == 2
        assert _count(engine) == 2
    finally:
        engine.dispose()


def test_bad_rows_are_skipped_and_reasons_aggregated(tmp_path: Path) -> None:
    """오류 행은 건너뛰고 사유별로 모아 보고한다."""
    loader = _load_loader()
    engine = _engine()
    path = _write(
        tmp_path / "rows.jsonl",
        [
            _payload(),
            _payload(bid_ntce_no="R26BK01870001", verdict=None),
            _payload(bid_ntce_no="R26BK01870002", verdict="maybe"),
            _payload(bid_ntce_no="R" * 41),
            _payload(bid_ntce_no="R26BK01870004", pass_score="팔십오점"),
            _payload(bid_ntce_no="R26BK01870005", judged_at="어제"),
            _payload(bid_ntce_no="R26BK01870006", category=None),
            "{깨진 json",
        ],
    )
    factory = sessionmaker(bind=engine)

    try:
        summary = loader.run([path], execute=True, session_factory=factory)

        assert summary["status"] == "ok"
        assert summary["rows_to_write"] == 1
        assert summary["rows_written"] == 1
        assert summary["error_rows"] == 7
        assert _count(engine) == 1

        reasons = summary["error_reasons"]
        assert reasons["missing_required:verdict"] == 1
        assert reasons["unknown_verdict:maybe"] == 1
        assert reasons["too_long:bid_ntce_no"] == 1
        assert reasons["bad_pass_score"] == 1
        assert reasons["bad_judged_at"] == 1
        assert reasons["missing_required:category"] == 1
        assert reasons["invalid_json"] == 1
    finally:
        engine.dispose()


def test_quote_over_text_limit_is_truncated(tmp_path: Path) -> None:
    """quote 가 Text 상한을 넘으면 UTF-8 바이트 기준으로 잘라 넣는다."""
    loader = _load_loader()
    engine = _engine()
    path = _write(tmp_path / "rows.jsonl", [_payload(quote="가" * 40000)])
    factory = sessionmaker(bind=engine)

    try:
        summary = loader.run([path], execute=True, session_factory=factory)

        assert summary["quote_truncated"] == 1
        assert summary["error_rows"] == 0

        row = _rows(engine)[0]
        assert len(row.quote.encode("utf-8")) <= 65535
        assert row.quote.startswith("가")
    finally:
        engine.dispose()


def test_duplicate_key_keeps_last_line(tmp_path: Path) -> None:
    """같은 (공고번호, 차수, rule_version) 은 마지막 줄로 한 행만 적재한다."""
    loader = _load_loader()
    engine = _engine()
    path = _write(
        tmp_path / "rows.jsonl",
        [
            _payload(verdict="not_qualification"),
            _payload(verdict="qualification", pass_score=85),
        ],
    )
    factory = sessionmaker(bind=engine)

    try:
        summary = loader.run([path], execute=True, session_factory=factory)

        assert summary["rows_to_write"] == 1
        assert summary["duplicate_rows"] == 1
        assert _count(engine) == 1
        row = _rows(engine)[0]
        assert row.verdict == "qualification"
        assert Decimal(row.pass_score) == Decimal("85.00")
    finally:
        engine.dispose()


def test_batch_failure_rolls_back_and_reports_last_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """배치 중 예외가 나면 rollback 후 중단하고 마지막 성공 배치를 보고한다."""
    loader = _load_loader()
    engine = _engine()
    path = _write(
        tmp_path / "rows.jsonl",
        [
            _payload(bid_ntce_no="R26BK01870001"),
            _payload(bid_ntce_no="R26BK01870002"),
            _payload(bid_ntce_no="R26BK01870003"),
            _payload(bid_ntce_no="R26BK01870004"),
        ],
    )
    real_upsert = loader.upsert_reclassifications
    calls: list[int] = []
    sessions: list[_TrackingSession] = []

    def flaky_upsert(session: Any, rows: Any) -> int:
        calls.append(len(rows))
        if len(calls) == 2:
            raise RuntimeError("배치 저장 실패")
        return real_upsert(session, rows)

    def factory() -> _TrackingSession:
        tracking = _TrackingSession(Session(engine))
        sessions.append(tracking)
        return tracking

    monkeypatch.setattr(loader, "upsert_reclassifications", flaky_upsert)

    try:
        summary = loader.run([path], execute=True, batch_size=2, session_factory=factory)

        assert summary["status"] == "error"
        assert "배치 저장 실패" in summary["error"]
        assert summary["rows_written"] == 2
        assert summary["last_successful_batch"] == 0
        assert calls == [2, 2]
        assert sessions[0].rolled_back is True
        assert _count(engine) == 2
        loaded = {row.bid_ntce_no for row in _rows(engine)}
        assert loaded == {"R26BK01870001", "R26BK01870002"}
    finally:
        engine.dispose()


def test_cli_dry_run_writes_report_without_database(tmp_path: Path) -> None:
    """CLI 기본 모드는 dry-run 이며 --report 로 결과 JSON 만 남긴다."""
    loader = _load_loader()
    engine = _engine()
    path = _write(
        tmp_path / "rows.jsonl",
        [_payload(), _payload(bid_ntce_no="R26BK01871330", verdict=None)],
    )
    report = tmp_path / "report.json"

    try:
        code = loader.main([str(path), "--report", str(report)])

        assert code == 0
        assert report.exists()
        payload = json.loads(report.read_text(encoding="utf-8"))
        assert payload["status"] == "dry_run"
        assert payload["rows_to_write"] == 1
        assert payload["error_rows"] == 1
        assert _count(engine) == 0
    finally:
        engine.dispose()


def test_cli_missing_file_exits_with_input_error(tmp_path: Path) -> None:
    """없는 파일은 DB 에 접근하지 않고 입력 오류(2)로 끝난다."""
    loader = _load_loader()
    code = loader.main([str(tmp_path / "없는파일.jsonl")])
    assert code == 2
