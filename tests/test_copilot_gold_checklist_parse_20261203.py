"""독소조항 정답 세트 검수지 파서 시험(2026-12-03).

실데이터 `data/gold/` 와 `.cache/` 를 읽지 않고 tmp_path 에 만든 합성
검수지만 씁니다. 새 심볼 import 는 시험 함수 안에서 하고, 없는 모듈은
ImportError 를 단언 실패로 바꿉니다. 기준 코드에서는 수집 오류가 아니라
단언 실패로 떨어져야 합니다.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

DECISION_COLUMNS = ["공고", "조항", "이유", "결정", "정답값", "메모"]


def _parser() -> Any:
    try:
        from scripts import copilot_gold_checklist_parse as module
    except ImportError as exc:  # pragma: no cover - 기준 코드 경로
        raise AssertionError(f"검수지 파서가 없습니다: {exc}") from exc
    return module


def _item(
    number: int,
    key: str,
    clause: str,
    reason: str,
    *,
    decision: str = "",
    answer: str = "",
    memo: str = "",
    extra_lines: list[str] | None = None,
    memo_lines: list[str] | None = None,
    original: list[str] | None = None,
    separator: bool = True,
) -> list[str]:
    lines = [
        f"[{number:03d}] {key} / {clause} / {reason}",
        "  공고명: 합성 청소용역 (경비업)",
        "  [A] 있음, 값: 180 일",
        "      메모: [para:3] 합성 근거",
        "  [B] 없음",
        "  원문(A가 근거로 본 부분, >> 표시가 근거 줄):",
    ]
    if original is None:
        original = ["       [para:2] 합성 원문 첫 줄", "    >> [para:3] 합성 원문 근거 줄"]
    lines.extend(original)
    if extra_lines:
        lines.extend(extra_lines)
    lines.extend([f"  판정: {decision}", f"  정답값: {answer}", f"  메모: {memo}"])
    if memo_lines:
        lines.extend(memo_lines)
    if separator:
        lines.append("-" * 60)
    return lines


def _checklist(*items: list[str]) -> str:
    lines = [
        "합성 검수지",
        "=" * 60,
        "",
        "1. 안내",
        "-" * 60,
        "판정: 이 줄은 안내문입니다",
        "=" * 60,
        "",
    ]
    for item in items:
        lines.append("")
        lines.extend(item)
    return "\n".join(lines) + "\n"


def _write_checklist(path: Path, *items: list[str]) -> Path:
    path.write_text(_checklist(*items), encoding="utf-8")
    return path


def _read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), [dict(row) for row in reader]


def _run(module: Any, checklist: Path, out: Path, report: Path | None = None) -> int:
    argv = ["--checklist", str(checklist), "--out", str(out)]
    if report is not None:
        argv += ["--report", str(report)]
    return int(module.main(argv))


def test_parse_writes_decision_csv_and_report(tmp_path: Path) -> None:
    module = _parser()
    checklist = _write_checklist(
        tmp_path / "checklist.txt",
        _item(
            1,
            "R26BK00000001_000",
            "용역·계약기간",
            "불일치",
            decision="A",
            memo="확인함\n두 번째 줄",
        ),
        _item(
            2,
            "R26BK00000002_000",
            "계약보증금 초과 추가 변상",
            "표본",
            decision="직접",
            answer="계약금액의 10%",
        ),
    )
    out = tmp_path / "decisions.csv"
    report = tmp_path / "report.json"

    assert _run(module, checklist, out, report) == 0

    fieldnames, rows = _read_csv(out)
    assert fieldnames == DECISION_COLUMNS
    assert rows[0] == {
        "공고": "R26BK00000001_000",
        "조항": "period",
        "이유": "불일치",
        "결정": "A",
        "정답값": "",
        "메모": "확인함\n두 번째 줄",
    }
    assert rows[1]["조항"] == "extra_compensation"
    assert rows[1]["결정"] == "직접"
    assert rows[1]["정답값"] == "계약금액의 10%"

    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["items"] == 2
    assert payload["filled"] == 2
    assert payload["blank"] == 0
    assert payload["by_reason"] == {"불일치": 1, "값 불일치": 0, "표본": 1}
    assert payload["by_decision"] == {"A": 1, "B": 0, "없음": 0, "직접": 1, "빈칸": 0}
    assert payload["status"] == "ok"
    assert payload["written"] is True
    assert payload["errors"] == []


def test_normalizes_spaces_fullwidth_and_case(tmp_path: Path) -> None:
    module = _parser()
    checklist = _write_checklist(
        tmp_path / "checklist.txt",
        _item(1, "R26BK00000001_000", "지체상금률", "불일치", decision=" a "),
        _item(2, "R26BK00000002_000", "지체상금률", "값 불일치", decision="\u3000b\u3000"),
        _item(3, "R26BK00000003_000", "지체상금률", "표본", decision="\uff21"),
        _item(4, "R26BK00000004_000", "지체상금률", "표본", decision="  "),
    )
    out = tmp_path / "decisions.csv"
    report = tmp_path / "report.json"

    assert _run(module, checklist, out, report) == 0

    _, rows = _read_csv(out)
    assert [row["결정"] for row in rows] == ["A", "B", "A", ""]
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["filled"] == 3
    assert payload["blank"] == 1
    assert payload["by_decision"]["빈칸"] == 1


def test_invalid_decision_reports_line_and_writes_no_csv(tmp_path: Path) -> None:
    module = _parser()
    checklist = _write_checklist(
        tmp_path / "checklist.txt",
        _item(1, "R26BK00000001_000", "용역·계약기간", "불일치", decision="C"),
    )
    text = checklist.read_text(encoding="utf-8")
    decision_line = text.splitlines().index("  판정: C") + 1
    out = tmp_path / "decisions.csv"
    report = tmp_path / "report.json"

    assert _run(module, checklist, out, report) == 1

    assert not out.exists()
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["status"] == "error"
    assert payload["written"] is False
    assert payload["errors"]
    assert payload["errors"][0]["line"] == decision_line
    assert "C" in payload["errors"][0]["message"]


def test_direct_decision_requires_answer(tmp_path: Path) -> None:
    module = _parser()
    checklist = _write_checklist(
        tmp_path / "checklist.txt",
        _item(1, "R26BK00000001_000", "용역·계약기간", "불일치", decision="직접"),
    )
    out = tmp_path / "decisions.csv"

    assert _run(module, checklist, out) == 1

    assert not out.exists()


def test_duplicate_and_unknown_names_are_errors(tmp_path: Path) -> None:
    module = _parser()
    duplicate = _write_checklist(
        tmp_path / "duplicate.txt",
        _item(1, "R26BK00000001_000", "용역·계약기간", "불일치", decision="A"),
        _item(2, "R26BK00000001_000", "용역·계약기간", "표본", decision="B"),
    )
    report = tmp_path / "duplicate_report.json"
    assert _run(module, duplicate, tmp_path / "duplicate.csv", report) == 1
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert any("중복" in error["message"] for error in payload["errors"])

    unknown_clause = _write_checklist(
        tmp_path / "unknown_clause.txt",
        _item(1, "R26BK00000002_000", "없는 조항", "불일치", decision="A"),
    )
    assert _run(module, unknown_clause, tmp_path / "unknown.csv") == 1

    unknown_reason = _write_checklist(
        tmp_path / "unknown_reason.txt",
        _item(1, "R26BK00000003_000", "용역·계약기간", "아무 이유", decision="A"),
    )
    assert _run(module, unknown_reason, tmp_path / "unknown2.csv") == 1


def test_missing_decision_line_is_error(tmp_path: Path) -> None:
    module = _parser()
    item = _item(1, "R26BK00000001_000", "용역·계약기간", "불일치", decision="A")
    item = [line for line in item if line != "  판정: A"]
    checklist = _write_checklist(tmp_path / "checklist.txt", item)
    out = tmp_path / "decisions.csv"
    report = tmp_path / "report.json"

    assert _run(module, checklist, out, report) == 1

    assert not out.exists()
    payload = json.loads(report.read_text(encoding="utf-8"))
    messages = [error["message"] for error in payload["errors"]]
    assert any("세 줄" in message for message in messages)
    assert any("수가 다릅니다" in message for message in messages)


def test_orphan_decision_line_is_error(tmp_path: Path) -> None:
    module = _parser()
    item = _item(1, "R26BK00000001_000", "용역·계약기간", "불일치", decision="A")
    checklist = _write_checklist(tmp_path / "checklist.txt", item[1:])
    out = tmp_path / "decisions.csv"

    assert _run(module, checklist, out) == 1

    assert not out.exists()


def test_original_text_and_multiline_memo_do_not_shift_fields(tmp_path: Path) -> None:
    module = _parser()
    last_item = _item(
        2,
        "R26BK00000002_000",
        "포괄 책임 전가",
        "표본",
        decision="B",
        memo="메모 첫 줄",
        original=[
            "    판정: A (원문에 인용된 다른 검수 문구)",
            "      [para:4] 합성 원문 본문",
        ],
        memo_lines=["  둘째 줄을 이어 적은 메모"],
        separator=False,
    )
    checklist = _write_checklist(
        tmp_path / "checklist.txt",
        _item(1, "R26BK00000001_000", "용역·계약기간", "불일치", decision="A"),
        last_item,
    )
    out = tmp_path / "decisions.csv"

    assert _run(module, checklist, out) == 0

    _, rows = _read_csv(out)
    assert len(rows) == 2
    assert rows[1]["공고"] == "R26BK00000002_000"
    assert rows[1]["결정"] == "B"
    assert "메모 첫 줄" in rows[1]["메모"]
    assert "둘째 줄을 이어 적은 메모" in rows[1]["메모"]


def test_parsed_decisions_round_trip_through_merge(tmp_path: Path) -> None:
    from scripts.copilot_gold_merge import (
        load_labeler_dir,
        merge_rows,
        read_decisions,
    )

    labels = tmp_path / "labels.csv"
    with labels.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            ["공고번호", "차수", "period_gold_value", "period_gold_present", "period_note"]
        )
        for order in ("0001", "0002", "0003", "0004"):
            writer.writerow([f"R26BK0000{order}", "000", "", "", ""])

    labels_a = tmp_path / "labels_a"
    labels_a.mkdir()
    labels_b = tmp_path / "labels_b"
    labels_b.mkdir()
    labelers = [
        ("0001", {"present": "Y", "value": 180, "note": "[para:3] 근거"}),
        ("0002", {"present": "N", "value": "", "note": ""}),
        ("0003", {"present": "Y", "value": 365, "note": ""}),
        ("0004", {"present": "Y", "value": 300, "note": ""}),
    ]
    for order, period_a in labelers:
        payload_a = {
            "공고번호": f"R26BK0000{order}",
            "차수": "000",
            "labels": {"period": period_a},
        }
        (labels_a / f"R26BK0000{order}_000.json").write_text(
            json.dumps(payload_a, ensure_ascii=False), encoding="utf-8"
        )
        payload_b = {
            "공고번호": f"R26BK0000{order}",
            "차수": "000",
            "labels": {"period": {"present": "N", "value": "", "note": ""}},
        }
        if order == "0001":
            payload_b["labels"]["period"] = {"present": "Y", "value": 180, "note": ""}
        (labels_b / f"R26BK0000{order}_000.json").write_text(
            json.dumps(payload_b, ensure_ascii=False), encoding="utf-8"
        )

    module = _parser()
    checklist = _write_checklist(
        tmp_path / "checklist.txt",
        _item(1, "R26BK00000001_000", "용역·계약기간", "표본", decision="A"),
        _item(2, "R26BK00000002_000", "용역·계약기간", "불일치", decision="B"),
        _item(3, "R26BK00000003_000", "용역·계약기간", "불일치", decision="없음"),
        _item(
            4,
            "R26BK00000004_000",
            "용역·계약기간",
            "값 불일치",
            decision="직접",
            answer="365",
        ),
    )
    decisions_path = tmp_path / "decisions.csv"
    assert _run(module, checklist, decisions_path) == 0

    fieldnames, rows = _read_csv(labels)
    decisions = read_decisions(decisions_path)
    assert len(decisions) == 4
    merged, summary = merge_rows(
        fieldnames,
        rows,
        decisions,
        load_labeler_dir(labels_a),
        load_labeler_dir(labels_b),
    )

    gold = {
        row["공고번호"]: (row["period_gold_present"], row["period_gold_value"]) for row in merged
    }
    assert gold["R26BK00000001"] == ("Y", "180")
    assert gold["R26BK00000002"] == ("N", "")
    assert gold["R26BK00000003"] == ("N", "")
    assert gold["R26BK00000004"] == ("Y", "365")
    assert summary["filled"] == 4
    assert summary["filled_by_choice"] == {"A": 1, "B": 1, "없음": 1, "직접": 1}
    assert summary["sample_review"]["checked"] == 1
    assert summary["sample_review"]["errors"] == 0
