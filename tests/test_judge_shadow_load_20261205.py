from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker


def _factory(isolated_db):
    return sessionmaker(bind=isolated_db.get_bind())


def _seed_notice(session, notice_no: str, *, version: str = "base-method") -> None:
    from src.app.models.bids import BidAnnouncement
    from src.app.models.method_reclass import NoticeMethodReclassification

    session.add(
        BidAnnouncement(
            bid_ntce_no=notice_no,
            bid_ntce_ord="000",
            bid_ntce_nm="테스트 공고",
            dminstt_nm="서울특별시",
            category="Servc",
            raw_data={
                "sucsfbidMthdCd": "낙030022",
                "ntceSpecDocUrl1": f"https://example.com/{notice_no}.pdf",
                "ntceSpecFileNm1": "공고문.pdf",
            },
        )
    )
    session.add(
        NoticeMethodReclassification(
            bid_ntce_no=notice_no,
            bid_ntce_ord="000",
            category="Servc",
            source_method_code="낙030022",
            verdict="not_qualification",
            rule_version=version,
            judged_at=datetime(2026, 12, 5),
        )
    )
    session.commit()


def _seed_cache(cache_root: Path, notice_no: str) -> None:
    from scripts.reclass_batch import TextCache

    cache = TextCache(cache_root)
    cache.save_notice(
        notice_no,
        "000",
        [("공고문.pdf#쪽 1", "이 공고는 적격심사 기준으로 평가합니다.")],
    )


def test_shadow_load_public_cli_exists() -> None:
    project_root = Path(__file__).resolve().parents[1]
    assert (project_root / "scripts" / "judge_shadow_load.py").is_file()


def _method_row_count(session, version: str) -> int:
    from src.app.models.method_reclass import NoticeMethodReclassification

    return int(
        session.scalar(
            select(func.count())
            .select_from(NoticeMethodReclassification)
            .where(NoticeMethodReclassification.rule_version == version)
        )
        or 0
    )


def test_cli_execute_creates_new_method_version_row_and_is_idempotent(
    isolated_db,
    monkeypatch,
    tmp_path: Path,
    capsys,
):
    shadow = pytest.importorskip("scripts.judge_shadow_load")
    from src.app.services.method_reclass_rules import RULE_VERSION

    notice_no = "NOTICE-001"
    _seed_notice(isolated_db, notice_no, version="method-old")
    _seed_cache(tmp_path / "texts", notice_no)
    factory = _factory(isolated_db)
    monkeypatch.setattr(shadow, "SessionLocal", factory)
    work_dir = tmp_path / "work"

    exit_code = shadow.main(
        [
            "--domain",
            "method_reclass",
            "--base-version",
            "method-old",
            "--text-cache",
            str(tmp_path / "texts"),
            "--work-dir",
            str(work_dir),
            "--execute",
            "--json",
        ]
    )
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert summary["targets"] == 1
    assert summary["judged"] == 1
    assert summary["inserted_rows"] == 1
    assert summary["unresolved_count"] == 0
    assert summary["coverage"] == 1.0
    assert _method_row_count(isolated_db, RULE_VERSION) == 1
    assert _method_row_count(isolated_db, "method-old") == 1

    exit_code = shadow.main(
        [
            "--domain",
            "method_reclass",
            "--base-version",
            "method-old",
            "--text-cache",
            str(tmp_path / "texts"),
            "--work-dir",
            str(work_dir),
            "--execute",
            "--json",
        ]
    )
    repeated = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert repeated["skipped_existing"] == 1
    assert repeated["inserted_rows"] == 0
    assert _method_row_count(isolated_db, RULE_VERSION) == 1
    assert _method_row_count(isolated_db, "method-old") == 1


def test_dry_run_does_not_change_database_rows(isolated_db, monkeypatch, tmp_path: Path):
    shadow = pytest.importorskip("scripts.judge_shadow_load")
    from src.app.models.method_reclass import NoticeMethodReclassification

    notice_no = "NOTICE-002"
    _seed_notice(isolated_db, notice_no, version="method-old")
    before = int(
        isolated_db.scalar(select(func.count()).select_from(NoticeMethodReclassification)) or 0
    )
    factory = _factory(isolated_db)
    monkeypatch.setattr(shadow, "SessionLocal", factory)

    summary, exit_code = shadow.run_shadow_load(
        domain="method_reclass",
        base_version="method-old",
        execute=False,
        work_dir=tmp_path / "work",
        text_cache_root=tmp_path / "texts",
        session_factory=factory,
    )

    after = int(
        isolated_db.scalar(select(func.count()).select_from(NoticeMethodReclassification)) or 0
    )
    assert exit_code == 0
    assert summary["targets"] == 1
    assert summary["inserted_rows"] == 0
    assert before == after == 1


def test_uncached_notice_without_allow_refetch_is_unresolved(
    isolated_db,
    tmp_path: Path,
):
    shadow = pytest.importorskip("scripts.judge_shadow_load")
    from src.app.services.method_reclass_rules import RULE_VERSION

    notice_no = "NOTICE-003"
    _seed_notice(isolated_db, notice_no, version="method-old")
    factory = _factory(isolated_db)

    summary, exit_code = shadow.run_shadow_load(
        domain="method_reclass",
        base_version="method-old",
        execute=True,
        allow_refetch=False,
        work_dir=tmp_path / "work",
        text_cache_root=tmp_path / "texts",
        session_factory=factory,
    )

    assert exit_code == 1
    assert summary["unresolved_count"] == 1
    assert summary["unresolved"][0]["reason"] == "text_cache_missing"
    assert _method_row_count(isolated_db, RULE_VERSION) == 0
    assert _method_row_count(isolated_db, "method-old") == 1


def test_allow_refetch_uses_fake_download_and_judge(
    isolated_db,
    tmp_path: Path,
):
    shadow = pytest.importorskip("scripts.judge_shadow_load")
    from src.app.services.method_reclass_rules import RULE_VERSION, ReclassVerdict

    notice_no = "NOTICE-004"
    _seed_notice(isolated_db, notice_no, version="method-old")
    factory = _factory(isolated_db)
    downloads: list[str] = []

    def fake_download(url: str) -> bytes:
        downloads.append(url)
        return b"fake-pdf"

    def fake_extractor(data: bytes, name: str):
        return [
            SimpleNamespace(
                index=1,
                text="가짜 첨부에는 적격심사 표현이 있습니다.",
                unit_type="page",
                table_index=None,
                cell_index=None,
            )
        ]

    def fake_judge(
        segments, *, notice_date=None, estimated_price=None, **registration
    ) -> ReclassVerdict:
        assert segments
        return ReclassVerdict(
            verdict="qualification",
            reason="fake_signal",
            rule_version=RULE_VERSION,
        )

    summary, exit_code = shadow.run_shadow_load(
        domain="method_reclass",
        base_version="method-old",
        execute=True,
        allow_refetch=True,
        work_dir=tmp_path / "work",
        text_cache_root=tmp_path / "texts",
        session_factory=factory,
        download=fake_download,
        extractor=fake_extractor,
        judge=fake_judge,
    )

    assert exit_code == 0
    assert summary["refetched"] == 1
    assert summary["inserted_rows"] == 1
    assert summary["coverage"] == 1.0
    assert len(downloads) == 1
    assert summary.get("refetch_requests") == 1
    assert summary.get("refetch_failures") == 0
    assert _method_row_count(isolated_db, RULE_VERSION) == 1


def test_copilot_risk_targets_exact_base_version_and_records_zero_result_completion(
    isolated_db,
    tmp_path: Path,
):
    shadow = pytest.importorskip("scripts.judge_shadow_load")
    from src.app.models.attachments import BidAttachmentFile, BidAttachmentText, BidRiskFinding
    from src.app.models.bids import BidAnnouncement
    from src.app.services.copilot.risk_scan import RULE_VERSION

    selected = "RISK-BASE"
    ignored = "RISK-OTHER"
    for notice_no, version in (("NOTICE-005", selected), ("NOTICE-006", ignored)):
        isolated_db.add(
            BidAnnouncement(
                bid_ntce_no=notice_no,
                bid_ntce_ord="000",
                bid_ntce_nm="테스트 공고",
                dminstt_nm="서울특별시",
                category="Servc",
                raw_data={},
            )
        )
        isolated_db.add(
            BidRiskFinding(
                bid_ntce_no=notice_no,
                bid_ntce_ord="000",
                clause="delay_penalty",
                value="10",
                unit="per_mille_per_day",
                level="info",
                method="rule",
                rule_version=version,
            )
        )
    isolated_db.flush()
    attachment = BidAttachmentFile(
        bid_ntce_no="NOTICE-005",
        bid_ntce_ord="000",
        seq=1,
        file_name="공고문.pdf",
        ext="pdf",
        size=1,
        sha256="b" * 64,
        status="stored",
    )
    isolated_db.add(attachment)
    isolated_db.flush()
    isolated_db.add(
        BidAttachmentText(
            file_id=attachment.id,
            page_or_para=1,
            text="지체상금은 1천분의 10으로 한다.",
            extractor="pdfplumber",
        )
    )
    isolated_db.commit()
    factory = _factory(isolated_db)
    work_dir = tmp_path / "work"

    summary, exit_code = shadow.run_shadow_load(
        domain="copilot_risk",
        base_version=selected,
        execute=True,
        work_dir=work_dir,
        session_factory=factory,
    )

    assert exit_code == 0
    assert summary["targets"] == 1
    assert summary["judged"] == 1
    assert summary["coverage"] == 1.0
    assert (work_dir / "copilot_risk_completed.jsonl").is_file()
    current_rows = isolated_db.scalars(
        select(BidRiskFinding).where(BidRiskFinding.rule_version == RULE_VERSION)
    ).all()
    assert {(row.bid_ntce_no, row.bid_ntce_ord) for row in current_rows} == {("NOTICE-005", "000")}

    repeated, repeated_code = shadow.run_shadow_load(
        domain="copilot_risk",
        base_version=selected,
        execute=True,
        work_dir=work_dir,
        session_factory=factory,
    )
    assert repeated_code == 0
    assert repeated["skipped_existing"] == 1
    assert repeated["inserted_rows"] == 0
    assert int(
        isolated_db.scalar(
            select(func.count())
            .select_from(BidRiskFinding)
            .where(BidRiskFinding.rule_version == RULE_VERSION)
        )
        or 0
    ) == len(current_rows)


def test_copilot_risk_zero_result_is_covered_by_completion_record(
    isolated_db,
    monkeypatch,
    tmp_path: Path,
):
    shadow = pytest.importorskip("scripts.judge_shadow_load")
    from src.app.models.attachments import BidRiskFinding
    from src.app.services.copilot.risk_scan import RULE_VERSION

    isolated_db.add(
        BidRiskFinding(
            bid_ntce_no="NOTICE-007",
            bid_ntce_ord="000",
            clause="delay_penalty",
            value="10",
            unit="per_mille_per_day",
            level="info",
            method="rule",
            rule_version="risk-base",
        )
    )
    isolated_db.commit()
    factory = _factory(isolated_db)
    work_dir = tmp_path / "work"

    monkeypatch.setattr(
        shadow,
        "reanalyze_one",
        lambda session_factory, notice_no, notice_ord: {
            "status": "success",
            "new_rows": 0,
            "bid_ntce_no": notice_no,
            "bid_ntce_ord": notice_ord,
        },
    )
    summary, exit_code = shadow.run_shadow_load(
        domain="copilot_risk",
        base_version="risk-base",
        execute=True,
        work_dir=work_dir,
        session_factory=factory,
    )

    assert exit_code == 0
    assert summary["judged"] == 1
    assert summary["inserted_rows"] == 0
    assert summary["unresolved_count"] == 0
    assert summary["coverage"] == 1.0
    assert (work_dir / "copilot_risk_completed.jsonl").is_file()
    assert (
        int(
            isolated_db.scalar(
                select(func.count())
                .select_from(BidRiskFinding)
                .where(BidRiskFinding.rule_version == RULE_VERSION)
            )
            or 0
        )
        == 0
    )


def _method_payload(
    notice_no: str,
    *,
    verdict: str = "qualification",
    rule_version: str = "method-v2",
) -> dict[str, str]:
    return {
        "bid_ntce_no": notice_no,
        "bid_ntce_ord": "000",
        "category": "Servc",
        "verdict": verdict,
        "rule_version": rule_version,
    }


def test_insert_only_keeps_existing_same_key_and_returns_zero(isolated_db) -> None:
    from src.app.services import method_reclass_store as store

    assert hasattr(store, "insert_reclassifications_if_absent")
    from src.app.models.method_reclass import NoticeMethodReclassification

    first = _method_payload("NOTICE-INSERT-001", verdict="not_qualification")
    assert store.insert_reclassifications_if_absent(isolated_db, [first]) == 1

    repeated = _method_payload("NOTICE-INSERT-001", verdict="qualification")
    assert store.insert_reclassifications_if_absent(isolated_db, [repeated]) == 0

    row = isolated_db.scalar(
        select(NoticeMethodReclassification).where(
            NoticeMethodReclassification.bid_ntce_no == "NOTICE-INSERT-001"
        )
    )
    assert row is not None
    assert row.verdict == "not_qualification"


def test_insert_only_inserts_new_key(isolated_db) -> None:
    from src.app.services import method_reclass_store as store

    assert hasattr(store, "insert_reclassifications_if_absent")
    from src.app.models.method_reclass import NoticeMethodReclassification

    saved = store.insert_reclassifications_if_absent(
        isolated_db, [_method_payload("NOTICE-INSERT-002")]
    )

    assert saved == 1
    assert (
        isolated_db.scalar(
            select(func.count())
            .select_from(NoticeMethodReclassification)
            .where(NoticeMethodReclassification.bid_ntce_no == "NOTICE-INSERT-002")
        )
        or 0
    ) == 1


def test_insert_only_preserves_row_inserted_after_precheck(isolated_db) -> None:
    from src.app.services import method_reclass_store as store

    assert hasattr(store, "insert_reclassifications_if_absent")
    from src.app.models.method_reclass import NoticeMethodReclassification

    precheck = isolated_db.scalar(
        select(func.count())
        .select_from(NoticeMethodReclassification)
        .where(NoticeMethodReclassification.bid_ntce_no == "NOTICE-INSERT-003")
    )
    assert precheck == 0
    isolated_db.rollback()

    competitor = _factory(isolated_db)()
    from src.app.models.method_reclass import NoticeMethodReclassification as ReclassRow

    competitor.add(
        ReclassRow(
            bid_ntce_no="NOTICE-INSERT-003",
            bid_ntce_ord="000",
            category="Servc",
            verdict="not_qualification",
            rule_version="method-v2",
            quote="먼저 적재된 값",
        )
    )
    competitor.commit()
    competitor.close()

    saved = store.insert_reclassifications_if_absent(
        isolated_db, [_method_payload("NOTICE-INSERT-003", verdict="qualification")]
    )

    assert saved == 0
    row = isolated_db.scalar(
        select(NoticeMethodReclassification).where(
            NoticeMethodReclassification.bid_ntce_no == "NOTICE-INSERT-003"
        )
    )
    assert row is not None
    assert row.verdict == "not_qualification"
    assert row.quote == "먼저 적재된 값"


def test_mysql_insert_only_sql_only_self_assigns_key_columns() -> None:
    import re
    from types import SimpleNamespace

    from sqlalchemy.dialects import mysql

    from src.app.services import method_reclass_store as store

    assert hasattr(store, "insert_reclassifications_if_absent")

    class FakeResult:
        rowcount = 1

    class FakeSelectResult:
        def __init__(self, rows: FakeSession) -> None:
            self._rows = rows

        def scalar_one(self) -> int:
            return self._rows.key_row_count

    class FakeSession:
        def __init__(self) -> None:
            self.statement = None
            self.committed = False
            self.key_row_count = 0

        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="mysql"))

        def execute(self, statement):
            if getattr(statement, "is_select", False):
                return FakeSelectResult(self)
            self.statement = statement
            self.key_row_count = 1
            return FakeResult()

        def commit(self) -> None:
            self.committed = True

    session = FakeSession()
    saved = store.insert_reclassifications_if_absent(session, [_method_payload("NOTICE-MYSQL-001")])

    assert saved == 1
    assert session.committed is True
    compiled = str(session.statement.compile(dialect=mysql.dialect()))
    assert "ON DUPLICATE KEY UPDATE" in compiled
    update_clause = compiled.split("ON DUPLICATE KEY UPDATE", 1)[1]
    for key in ("bid_ntce_no", "bid_ntce_ord", "rule_version"):
        assert re.search(
            rf"\b{key}\s*=\s*(?:new\.|VALUES\(){key}\)?",
            update_clause,
            re.IGNORECASE,
        )
    for column in store.UPDATE_COLUMNS:
        assert not re.search(rf"\b{column}\s*=", update_clause, re.IGNORECASE)
