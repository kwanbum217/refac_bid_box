"""독소조항 판정 스냅샷 덤프·비교 도구 시험 (SQLite 인메모리 DB).

dump 는 저장된 첨부가 있는 공고의 현재 스캐너 결과를 TSV 로 쓰고, diff 는 두
TSV 를 (공고번호, 차수, 조항, 인용) 키로 비교해 --expect 목록 밖 변경이 있으면
종료 코드 1 을 냅니다. 검사 항목: dump 결정성과 정렬, DB 무변경, 의도한 변경
허용, 목록 밖 변경 1, 입력 키 목록 불일치 2, level 만 바뀐 행과 한쪽 키 검출,
--json 출력, --limit·--as-of 필터. 새 모듈은 시험 함수 안에서 import 해서
기준 코드에서 수집 오류가 아니라 단언 실패로 드러나게 합니다.
"""

from __future__ import annotations

import importlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import delete, func, select, update

from src.app.core.timeutil import utcnow
from src.app.models.attachments import (
    ATTACHMENT_STATUS_STORED,
    EXTRACTOR_PDFPLUMBER,
    BidAttachmentFile,
    BidAttachmentText,
    BidRiskFinding,
)
from src.app.models.bids import BidAnnouncement

DELAY_TEXT = "지체상금률은 지체일수 1일당 1.5/1000로 한다."
DELAY_CHANGED_TEXT = "지연배상금은 3/1000으로 한다."
INSTITUTION = "서울특별시교육청"


def _script() -> Any:
    return importlib.import_module("scripts.copilot_risk_snapshot_diff")


def _seed_notice(
    db: Any,
    no: str,
    ord_: str = "000",
    *,
    text: str = DELAY_TEXT,
    category: str = "Servc",
    institution: str = INSTITUTION,
    bid_ntce_dt: datetime | None = None,
) -> tuple[BidAnnouncement, int]:
    now = utcnow()
    announcement = BidAnnouncement(
        bid_ntce_no=no,
        bid_ntce_ord=ord_,
        bid_ntce_nm="경비 용역",
        dminstt_nm=institution,
        category=category,
        presmpt_prce=100_000_000,
        base_amount=100_000_000,
        bid_ntce_dt=bid_ntce_dt or now,
        bid_clse_dt=now,
        collected_at=now,
        raw_data={},
    )
    db.add(announcement)
    db.flush()
    stored = BidAttachmentFile(
        bid_ntce_no=no,
        bid_ntce_ord=ord_,
        seq=1,
        file_name="공고문.pdf",
        ext="pdf",
        size=1024,
        sha256="a" * 64,
        status=ATTACHMENT_STATUS_STORED,
        stored_path=f"data/attachments/{no}/{ord_}/1.pdf",
        fetched_at=now,
    )
    db.add(stored)
    db.flush()
    db.add(
        BidAttachmentText(
            file_id=stored.id,
            page_or_para=1,
            text=text,
            extractor=EXTRACTOR_PDFPLUMBER,
            extracted_at=now,
        )
    )
    db.commit()
    return announcement, int(stored.id)


def _replace_text(db: Any, file_id: int, text: str) -> None:
    db.execute(
        update(BidAttachmentText).where(BidAttachmentText.file_id == file_id).values(text=text)
    )
    db.commit()


def _read_tsv(path: Path) -> list[list[str]]:
    return [line.split("\t") for line in path.read_text(encoding="utf-8").splitlines()]


def _write_tsv(path: Path, columns: tuple[str, ...], rows: list[dict[str, str]]) -> None:
    lines = ["\t".join(columns)]
    lines.extend("\t".join(row[column] for column in columns) for row in rows)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _snapshot_row(no: str, ord_: str = "000", **overrides: str) -> dict[str, str]:
    row = {
        "bid_ntce_no": no,
        "bid_ntce_ord": ord_,
        "clause": "delay_penalty",
        "value": "1.5",
        "unit": "per_mille_per_day",
        "baseline": "1",
        "level": "caution",
        "quote": DELAY_TEXT,
        "rule_version": "v2",
        "location": "page:1",
    }
    row.update(overrides)
    return row


def test_dump_is_deterministic_and_sorted(isolated_db: Any, tmp_path: Path) -> None:
    script = _script()
    _seed_notice(isolated_db, "R26BK0002")
    _seed_notice(isolated_db, "R26BK0001")
    first = tmp_path / "first.tsv"
    second = tmp_path / "second.tsv"

    assert script.main(["dump", "--output", str(first)], session=isolated_db) == 0
    assert script.main(["dump", "--output", str(second)], session=isolated_db) == 0

    assert first.read_bytes() == second.read_bytes()
    lines = _read_tsv(first)
    assert lines[0] == list(script.SNAPSHOT_COLUMNS)
    keys = [(line[0], line[1]) for line in lines[1:]]
    assert keys == sorted(keys)
    assert keys
    assert {line[0] for line in lines[1:]} == {"R26BK0001", "R26BK0002"}
    keys_file = Path(f"{first}.keys")
    assert keys_file.is_file()
    assert [tuple(line) for line in _read_tsv(keys_file)[1:]] == [
        ("R26BK0001", "000"),
        ("R26BK0002", "000"),
    ]


def test_dump_does_not_change_db_rows(isolated_db: Any, tmp_path: Path) -> None:
    _seed_notice(isolated_db, "R26BK0001")
    _seed_notice(isolated_db, "R26BK0002")
    isolated_db.add(
        BidRiskFinding(
            bid_ntce_no="R26BK0001",
            bid_ntce_ord="000",
            clause="delay_penalty",
            value="9",
            unit="per_mille_per_day",
            baseline=None,
            level="high",
            quote="기존 판정",
            method="rule",
            rule_version="v2",
            created_at=utcnow(),
        )
    )
    isolated_db.commit()

    counts_before = {
        model.__tablename__: isolated_db.scalar(select(func.count()).select_from(model))
        for model in (BidAttachmentFile, BidAttachmentText, BidRiskFinding)
    }
    texts_before = [row[0] for row in isolated_db.execute(select(BidAttachmentText.text)).all()]

    script = _script()
    assert script.main(["dump", "--output", str(tmp_path / "a.tsv")], session=isolated_db) == 0

    counts_after = {
        model.__tablename__: isolated_db.scalar(select(func.count()).select_from(model))
        for model in (BidAttachmentFile, BidAttachmentText, BidRiskFinding)
    }
    texts_after = [row[0] for row in isolated_db.execute(select(BidAttachmentText.text)).all()]
    findings = isolated_db.execute(select(BidRiskFinding)).scalars().all()
    assert counts_before == counts_after
    assert texts_before == texts_after
    assert [finding.quote for finding in findings] == ["기존 판정"]


def test_diff_intended_change_with_expect_exits_zero(
    isolated_db: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = _script()
    _seed_notice(isolated_db, "R26BK0001")
    _announcement, changed_file_id = _seed_notice(isolated_db, "R26BK0002")
    before = tmp_path / "before.tsv"
    after = tmp_path / "after.tsv"
    expect = tmp_path / "expect.keys"

    assert script.main(["dump", "--output", str(before)], session=isolated_db) == 0
    _replace_text(isolated_db, changed_file_id, DELAY_CHANGED_TEXT)
    assert script.main(["dump", "--output", str(after)], session=isolated_db) == 0
    script.write_keys(expect, [("R26BK0002", "000")])

    assert (
        script.main(
            ["diff", str(before), str(after), "--expect", str(expect)],
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "바뀐 항목" in output
    assert "[값 변경]" in output or "[before 만]" in output
    assert "[expect] 목록 밖 변경 0건" in output


def test_diff_unintended_change_exits_one(
    isolated_db: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = _script()
    _seed_notice(isolated_db, "R26BK0001")
    _announcement, changed_file_id = _seed_notice(isolated_db, "R26BK0002")
    before = tmp_path / "before.tsv"
    after = tmp_path / "after.tsv"
    expect = tmp_path / "expect.keys"

    assert script.main(["dump", "--output", str(before)], session=isolated_db) == 0
    _replace_text(isolated_db, changed_file_id, DELAY_CHANGED_TEXT)
    assert script.main(["dump", "--output", str(after)], session=isolated_db) == 0
    script.write_keys(expect, [("R26BK0001", "000")])

    assert script.main(["diff", str(before), str(after), "--expect", str(expect)]) == 1

    output = capsys.readouterr().out
    assert "[expect] 목록 밖 변경 2건" in output
    assert "목록 밖: R26BK0002 000" in output


def test_diff_input_key_mismatch_exits_two(
    isolated_db: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = _script()
    _seed_notice(isolated_db, "R26BK0001")
    _announcement, removed_file_id = _seed_notice(isolated_db, "R26BK0002")
    before = tmp_path / "before.tsv"
    after = tmp_path / "after.tsv"

    assert script.main(["dump", "--output", str(before)], session=isolated_db) == 0
    isolated_db.execute(
        delete(BidAttachmentText).where(BidAttachmentText.file_id == removed_file_id)
    )
    isolated_db.execute(delete(BidAttachmentFile).where(BidAttachmentFile.id == removed_file_id))
    isolated_db.commit()
    assert script.main(["dump", "--output", str(after)], session=isolated_db) == 0

    assert script.main(["diff", str(before), str(after)]) == 2

    assert "입력 키 목록이 다릅니다" in capsys.readouterr().err


def test_diff_detects_level_only_change_and_one_sided_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = _script()
    before = tmp_path / "before.tsv"
    after = tmp_path / "after.tsv"
    _write_tsv(before, script.SNAPSHOT_COLUMNS, [_snapshot_row("R26BK0001")])
    _write_tsv(
        after,
        script.SNAPSHOT_COLUMNS,
        [
            _snapshot_row("R26BK0001", level="high"),
            _snapshot_row("R26BK0002"),
        ],
    )

    assert script.main(["diff", str(before), str(after)]) == 1

    output = capsys.readouterr().out
    assert "[값 변경] R26BK0001 000 delay_penalty" in output
    assert "level: caution -> high" in output
    assert "[after 만] R26BK0002 000" in output
    assert "[expect] 목록이 없어 모든 차이 2건을 의도 밖으로 셉니다" in output


def test_diff_json_reports_unintended_items(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = _script()
    before = tmp_path / "before.tsv"
    after = tmp_path / "after.tsv"
    expect = tmp_path / "expect.keys"
    _write_tsv(before, script.SNAPSHOT_COLUMNS, [_snapshot_row("R26BK0001")])
    _write_tsv(after, script.SNAPSHOT_COLUMNS, [_snapshot_row("R26BK0001", value="2.5")])
    expect.write_text("bid_ntce_no\tbid_ntce_ord\nR26BK0009\t000\n", encoding="utf-8")

    assert script.main(["diff", str(before), str(after), "--expect", str(expect), "--json"]) == 1

    payload = json.loads(capsys.readouterr().out)
    assert payload["before"] == before.as_posix()
    assert payload["counts"]["value_changed"] == 1
    assert payload["value_changed"][0]["changes"]["value"] == {
        "before": "1.5",
        "after": "2.5",
    }
    assert payload["expect"]["provided"] is True
    assert payload["expect"]["unintended_count"] == 1
    assert payload["expect"]["unintended"][0]["bid_ntce_no"] == "R26BK0001"


def test_dump_applies_as_of_and_limit_to_keys(isolated_db: Any, tmp_path: Path) -> None:
    script = _script()
    _seed_notice(isolated_db, "R26BK0001", bid_ntce_dt=datetime(2027, 1, 1))
    _seed_notice(isolated_db, "R26BK0002", bid_ntce_dt=datetime(2026, 1, 1))
    _seed_notice(isolated_db, "R26BK0003", bid_ntce_dt=datetime(2026, 6, 1))
    output = tmp_path / "filtered.tsv"

    assert (
        script.main(
            ["dump", "--as-of", "2026-12-31", "--limit", "1", "--output", str(output)],
            session=isolated_db,
        )
        == 0
    )

    keys = [tuple(line) for line in _read_tsv(Path(f"{output}.keys"))[1:]]
    assert keys == [("R26BK0002", "000")]
    assert {line[0] for line in _read_tsv(output)[1:]} == {"R26BK0002"}


def test_diff_missing_column_exits_two(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    script = _script()
    before = tmp_path / "before.tsv"
    after = tmp_path / "after.tsv"
    partial_columns = tuple(column for column in script.SNAPSHOT_COLUMNS if column != "level")
    _write_tsv(before, partial_columns, [_snapshot_row("R26BK0001")])
    _write_tsv(after, script.SNAPSHOT_COLUMNS, [_snapshot_row("R26BK0001")])

    assert script.main(["diff", str(before), str(after)]) == 2

    error = capsys.readouterr().err
    assert "없는 열" in error
    assert "level" in error


def test_diff_duplicate_key_exits_two(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    script = _script()
    before = tmp_path / "before.tsv"
    after = tmp_path / "after.tsv"
    row = _snapshot_row("R26BK0001")
    _write_tsv(before, script.SNAPSHOT_COLUMNS, [row, dict(row)])
    _write_tsv(after, script.SNAPSHOT_COLUMNS, [row])

    assert script.main(["diff", str(before), str(after)]) == 2

    error = capsys.readouterr().err
    assert "중복 키" in error
    assert "R26BK0001 / 000 / delay_penalty" in error


def test_diff_one_sided_keys_exits_two(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    script = _script()
    before = tmp_path / "before.tsv"
    after = tmp_path / "after.tsv"
    before_keys = tmp_path / "before.keys"
    _write_tsv(before, script.SNAPSHOT_COLUMNS, [_snapshot_row("R26BK0001")])
    _write_tsv(after, script.SNAPSHOT_COLUMNS, [_snapshot_row("R26BK0001")])
    script.write_keys(before_keys, [("R26BK0001", "000")])

    assert script.main(["diff", str(before), str(after), "--before-keys", str(before_keys)]) == 2

    assert "한쪽 dump 의 입력 키 목록만 있습니다" in capsys.readouterr().err


def test_diff_explicit_key_sets_mismatch_exits_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = _script()
    before = tmp_path / "before.tsv"
    after = tmp_path / "after.tsv"
    before_keys = tmp_path / "before.keys"
    after_keys = tmp_path / "after.keys"
    _write_tsv(before, script.SNAPSHOT_COLUMNS, [_snapshot_row("R26BK0001")])
    _write_tsv(after, script.SNAPSHOT_COLUMNS, [_snapshot_row("R26BK0001")])
    script.write_keys(before_keys, [("R26BK0001", "000")])
    script.write_keys(after_keys, [("R26BK0002", "000")])

    assert (
        script.main(
            [
                "diff",
                str(before),
                str(after),
                "--before-keys",
                str(before_keys),
                "--after-keys",
                str(after_keys),
            ]
        )
        == 2
    )

    error = capsys.readouterr().err
    assert "입력 키 목록이 다릅니다" in error
    assert "before 만: R26BK0001 000" in error
    assert "after 만: R26BK0002 000" in error


def test_diff_empty_snapshots_exit_zero(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    script = _script()
    before = tmp_path / "before.tsv"
    after = tmp_path / "after.tsv"
    _write_tsv(before, script.SNAPSHOT_COLUMNS, [])
    _write_tsv(after, script.SNAPSHOT_COLUMNS, [])

    assert script.main(["diff", str(before), str(after), "--json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"]["before_rows"] == 0
    assert payload["counts"]["after_rows"] == 0
    assert payload["counts"]["changed_rows"] == 0
    assert payload["expect"]["unintended_count"] == 0


def test_dump_industry_clauses_off_excludes_industry_rows(isolated_db: Any, tmp_path: Path) -> None:
    from src.app.services.copilot import risk_scan

    script = _script()
    _seed_notice(
        isolated_db,
        "R26BK0003",
        text="발주기관이 요구하면 계약상대자는 투입 인력을 즉시 교체하여야 하며 이의를 제기할 수 없다.",
    )
    on_path = tmp_path / "on.tsv"
    off_path = tmp_path / "off.tsv"
    before = risk_scan.settings.COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED

    args_on = ["dump", "--industry-clauses", "on", "--output", str(on_path)]
    args_off = ["dump", "--industry-clauses", "off", "--output", str(off_path)]
    assert script.main(args_on, session=isolated_db) == 0
    assert script.main(args_off, session=isolated_db) == 0

    on_clauses = {line[2] for line in _read_tsv(on_path)[1:]}
    off_clauses = {line[2] for line in _read_tsv(off_path)[1:]}
    assert on_clauses & set(risk_scan.INDUSTRY_CLAUSES)
    assert not off_clauses & set(risk_scan.INDUSTRY_CLAUSES)
    assert before == risk_scan.settings.COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED


def test_diff_same_quote_at_two_locations_is_not_duplicate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = _script()
    before = tmp_path / "before.tsv"
    after = tmp_path / "after.tsv"
    first = _snapshot_row("R26BK0001", location="para:8")
    second = _snapshot_row("R26BK0001", location="para:59")
    _write_tsv(before, script.SNAPSHOT_COLUMNS, [first, second])
    _write_tsv(after, script.SNAPSHOT_COLUMNS, [first, second])

    assert script.main(["diff", str(before), str(after)]) == 0
    assert "중복 키" not in capsys.readouterr().err

    moved = _snapshot_row("R26BK0001", location="para:60")
    _write_tsv(after, script.SNAPSHOT_COLUMNS, [first, moved])
    assert script.main(["diff", str(before), str(after)]) == 1
