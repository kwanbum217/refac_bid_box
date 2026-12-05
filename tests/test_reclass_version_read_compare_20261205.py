from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path


def _row(
    *,
    bid_no: str,
    order: str = "001",
    row_id: int,
    version: str,
    verdict: str,
    judged_at: datetime,
    rule_key: str | None = None,
    quote: str | None = None,
) -> dict[str, object]:
    return {
        "id": row_id,
        "bid_ntce_no": bid_no,
        "bid_ntce_ord": order,
        "category": "Servc",
        "source_method_code": "낙030022",
        "verdict": verdict,
        "rule_version": version,
        "rule_key": rule_key,
        "quote": quote,
        "judged_at": judged_at,
    }


def _sqlite_session():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from src.app.core.db import Base
    from src.app.models.bids import BidAnnouncement
    from src.app.models.method_reclass import NoticeMethodReclassification

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(
        engine,
        tables=[BidAnnouncement.__table__, NoticeMethodReclassification.__table__],
    )
    return engine, Session(engine)


def test_sqlite_fixture_reports_missing_verdict_and_rule_key_differences():
    try:
        from scripts.reclass_version_read_compare import _load_rows, compare_queries
    except ImportError as exc:
        raise AssertionError("재분류 버전 비교 스크립트가 구현되어야 합니다.") from exc
    from src.app.models.method_reclass import NoticeMethodReclassification
    from src.app.services.method_reclass_rules import RULE_VERSION

    engine, db = _sqlite_session()
    base = datetime(2026, 12, 5)
    try:
        db.add_all(
            [
                NoticeMethodReclassification(
                    id=1,
                    bid_ntce_no="MISSING",
                    bid_ntce_ord="001",
                    category="Servc",
                    source_method_code="낙030022",
                    verdict="undetermined",
                    rule_version="r3-20261203",
                    judged_at=base,
                ),
                NoticeMethodReclassification(
                    id=2,
                    bid_ntce_no="VERDICT",
                    bid_ntce_ord="001",
                    category="Servc",
                    source_method_code="낙030022",
                    verdict="qualification",
                    rule_version="r3-20261203",
                    rule_key="same-key",
                    judged_at=base + timedelta(days=1),
                ),
                NoticeMethodReclassification(
                    id=3,
                    bid_ntce_no="VERDICT",
                    bid_ntce_ord="001",
                    category="Servc",
                    source_method_code="낙030022",
                    verdict="not_qualification",
                    rule_version=RULE_VERSION,
                    rule_key="same-key",
                    judged_at=base,
                ),
                NoticeMethodReclassification(
                    id=4,
                    bid_ntce_no="RULE-KEY",
                    bid_ntce_ord="001",
                    category="Servc",
                    source_method_code="낙030022",
                    verdict="qualification",
                    rule_version="r3-20261203",
                    rule_key="legacy-key",
                    judged_at=base + timedelta(days=1),
                ),
                NoticeMethodReclassification(
                    id=5,
                    bid_ntce_no="RULE-KEY",
                    bid_ntce_ord="001",
                    category="Servc",
                    source_method_code="낙030022",
                    verdict="qualification",
                    rule_version=RULE_VERSION,
                    rule_key="promoted-key",
                    judged_at=base,
                ),
            ]
        )
        db.commit()

        result = compare_queries(_load_rows(db), RULE_VERSION)
    finally:
        db.close()
        engine.dispose()

    assert result["reason_counts"] == {
        "promoted_version_row_missing": 1,
        "verdict_changed": 1,
        "rule_key_changed": 1,
    }
    assert result["_removed"] == [("MISSING", "001")]
    assert result["_verdict_changed"] == [("VERDICT", "001")]
    assert result["_rule_key_changed"] == [("RULE-KEY", "001")]


def test_classify_missing_promoted_distinguishes_text_cache_and_superseded_rows():
    try:
        from scripts.reclass_version_read_compare import classify_missing_promoted
    except ImportError as exc:
        raise AssertionError("재분류 버전 비교 스크립트가 구현되어야 합니다.") from exc

    base = datetime(2026, 12, 5)
    rows = [
        _row(
            bid_no="INITIAL-ONLY",
            row_id=1,
            version="r3",
            verdict="undetermined",
            judged_at=base,
        ),
        _row(
            bid_no="SUPERSEDED",
            order="001",
            row_id=2,
            version="r12",
            verdict="qualification",
            judged_at=base,
        ),
        _row(
            bid_no="SUPERSEDED",
            order="001",
            row_id=3,
            version="r13",
            verdict="qualification",
            judged_at=base + timedelta(days=1),
        ),
    ]
    announcements = [
        {
            "bid_ntce_no": "INITIAL-ONLY",
            "bid_ntce_ord": "001",
            "category": "Servc",
            "bid_ntce_dt": base,
            "raw_data": {
                "sucsfbidMthdCd": "낙030022",
                "ntceSpecDocUrl1": "https://example.test/spec",
            },
        },
        {
            "bid_ntce_no": "SUPERSEDED",
            "bid_ntce_ord": "001",
            "category": "Servc",
            "bid_ntce_dt": base,
            "raw_data": {
                "sucsfbidMthdCd": "낙030022",
                "ntceSpecDocUrl1": "https://example.test/spec",
            },
        },
        {
            "bid_ntce_no": "SUPERSEDED",
            "bid_ntce_ord": "002",
            "category": "Servc",
            "bid_ntce_dt": base + timedelta(days=1),
            "raw_data": {
                "sucsfbidMthdCd": "낙030022",
                "stdNtceDocUrl": "https://example.test/standard",
            },
        },
    ]

    result = classify_missing_promoted(rows, "current", announcements, base)
    by_bid = {row["bid_ntce_no"]: row for row in result["details"]}

    assert result["count"] == 2
    assert by_bid["INITIAL-ONLY"]["cause"] == "rejudge_text_cache_result_missing"
    assert by_bid["INITIAL-ONLY"]["target_order"] == "001"
    assert by_bid["INITIAL-ONLY"]["text_cache_required_for_rejudge"] is True
    assert by_bid["SUPERSEDED"]["cause"] == "superseded_by_later_eligible_order"
    assert by_bid["SUPERSEDED"]["target_order"] == "002"
    assert result["by_legacy_version_set"] == [
        {"versions": "r12,r13", "count": 1},
        {"versions": "r3", "count": 1},
    ]


def test_json_output_file_contains_changed_keys(tmp_path: Path, monkeypatch, capsys):
    import json

    try:
        from scripts import reclass_version_read_compare as compare_script
    except ImportError as exc:
        raise AssertionError("재분류 버전 비교 스크립트가 구현되어야 합니다.") from exc
    from src.app.models.method_reclass import NoticeMethodReclassification
    from src.app.services.method_reclass_rules import RULE_VERSION

    engine, db = _sqlite_session()
    base = datetime(2026, 12, 5)
    try:
        db.add_all(
            [
                NoticeMethodReclassification(
                    id=1,
                    bid_ntce_no="CHANGED",
                    bid_ntce_ord="001",
                    category="Servc",
                    source_method_code="낙030022",
                    verdict="not_qualification",
                    rule_version="r3-20261203",
                    rule_key="legacy-key",
                    judged_at=base + timedelta(days=1),
                ),
                NoticeMethodReclassification(
                    id=2,
                    bid_ntce_no="CHANGED",
                    bid_ntce_ord="001",
                    category="Servc",
                    source_method_code="낙030022",
                    verdict="qualification",
                    rule_version=RULE_VERSION,
                    rule_key="promoted-key",
                    judged_at=base,
                ),
            ]
        )
        db.commit()
        monkeypatch.setattr(compare_script, "SessionLocal", lambda: db)
        output_path = tmp_path / "comparison.json"

        exit_code = compare_script.main(["--json", "--output", str(output_path)])
        stdout = capsys.readouterr().out
        output = json.loads(output_path.read_text(encoding="utf-8"))
    finally:
        db.close()
        engine.dispose()

    assert exit_code == 0
    assert json.loads(stdout)["comparison"]["reason_counts"] == {
        "promoted_version_row_missing": 0,
        "verdict_changed": 1,
        "rule_key_changed": 1,
    }
    assert output["changed_notice_keys"] == [
        {
            "bid_ntce_no": "CHANGED",
            "bid_ntce_ord": "001",
            "reasons": ["verdict_changed", "rule_key_changed"],
            "before": {
                "verdict": "not_qualification",
                "rule_key": "legacy-key",
                "rule_version": "r3-20261203",
            },
            "after": {
                "verdict": "qualification",
                "rule_key": "promoted-key",
                "rule_version": RULE_VERSION,
            },
        }
    ]
