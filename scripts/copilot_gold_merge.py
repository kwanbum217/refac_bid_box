#!/usr/bin/env python3
"""AI 입찰 코파일럿 독소조항 정답 세트 검수 결정 병합.

검수 페이지(`data/gold/copilot_risk_20261201/review.html`)가 내보낸 결정 CSV
와 두 라벨러(A, B)의 결과를 합쳐 labels.csv 의 `*_gold_present`,
`*_gold_value` 칸을 채운 새 CSV 를 씁니다. 입력 labels.csv 는 덮어쓰지
않으며, 표본 검수에서 두 라벨러가 일치했는데 사람이 다르게 판정한 비율을
계산해 JSON 보고서와 표준출력에 냅니다.

규칙(공고·조항 쌍마다):
    결정 A    -> A 라벨러의 present·value
    결정 B    -> B 라벨러의 present·value
    결정 없음 -> present N, value 빈 값
    결정 직접 -> present Y, value 는 정답값 칸
    결정 빈 값 -> 채점 제외(gold 칸을 비움)
    결정 없음 + 두 라벨러 일치 -> 일치한 present·value
    결정 없음 + 두 라벨러 불일치 -> 채점 제외(gold 칸을 비움)

라벨러 JSON 은 두 형식을 모두 읽습니다.
    옛 형식: {"notice": "R26BK...", "clauses": [{"clause", "present", "value"}]}
    새 형식: {"공고번호", "차수", "labels": {조항: {"present": "Y"|"N"|"미판정",
             "value", "note"}}}
새 형식의 `미판정` 은 판정이 없는 것으로 보아 병합에서 제외합니다. labels.csv
에 업종 조항(`*_gold_present`) 열이 있으면 업종 조항도 같은 규칙으로 채웁니다.

사용법:
    uv run python scripts/copilot_gold_merge.py \
        --labels data/gold/copilot_risk_20261201/labels.csv \
        --decisions data/gold/copilot_risk_20261201/gold_review_decisions_20261201.csv \
        --labels-a data/gold/copilot_risk_20261201/labels_a \
        --labels-b data/gold/copilot_risk_20261201/labels_b \
        --out data/gold/copilot_risk_20261201/labels_merged.csv \
        --report data/gold/copilot_risk_20261201/merge_report.json
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

PRESENT_COLUMN_SUFFIX = "_gold_present"
VALUE_COLUMN_SUFFIX = "_gold_value"
NOTE_COLUMN_SUFFIX = "_note"
NEW_FORMAT_FLAG = "_new_format"
PRESENT_YES = "Y"
PRESENT_NO = "N"
CHOICE_A = "A"
CHOICE_B = "B"
CHOICE_NONE = "없음"
CHOICE_DIRECT = "직접"
CHOICES = (CHOICE_A, CHOICE_B, CHOICE_NONE, CHOICE_DIRECT)
REASON_SAMPLE = "표본"
SAMPLE_ERROR_WARN_RATE = 0.05

LabelEntry = Mapping[str, Any]
LabelerIndex = Mapping[str, Mapping[str, LabelEntry]]


def num(value: Any) -> float | None:
    """라벨러 값 비교용 숫자. `build_review_page.agree` 와 같은 규칙입니다."""
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", ""))
    except ValueError:
        return None


def agree(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    """두 라벨러(또는 사람 결정)의 판정 일치 여부.

    `data/gold/copilot_risk_20261201/tools/build_review_page.py` 의 `agree()`
    와 같은 규칙입니다. present 가 다르면 불일치, 둘 다 없으면 일치, 값은
    상대 오차 0.1% 이내면 일치로 봅니다.
    """
    pa, pb = bool(a.get("present")), bool(b.get("present"))
    if pa != pb:
        return False
    if not pa:
        return True
    va, vb = num(a.get("value")), num(b.get("value"))
    if va is None and vb is None:
        return True
    if va is None or vb is None:
        return False
    return abs(va - vb) <= max(1e-6, 0.001 * max(abs(va), abs(vb)))


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _value_text(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    return str(value).strip()


def notice_key(no: str, order: str) -> str:
    """labels.csv 의 공고 키. 검수 페이지의 `공고` 값과 같은 형식입니다."""
    return f"{no}_{order}"


def load_labeler_dir(directory: str | Path) -> dict[str, dict[str, LabelEntry]]:
    """라벨러 결과 JSON 디렉터리를 `공고 키 -> 조항 -> 결과` 로 읽습니다.

    옛 형식(`notice` + `clauses` 목록)과 새 형식(`공고번호`·`차수` + `labels`
    사전)을 모두 읽습니다. 새 형식의 present 는 `Y`/`N` 문자열이며 `미판정`
    은 판정이 없는 것으로 보아 넣지 않습니다.
    """
    index: dict[str, dict[str, LabelEntry]] = {}
    for path in sorted(Path(directory).glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        labels = payload.get("labels")
        if isinstance(labels, Mapping):
            new_clauses = _new_format_clauses(labels)
            index[_new_format_key(payload, path)] = new_clauses
            continue
        key = _text(payload.get("notice")) or path.stem
        clauses: dict[str, LabelEntry] = {}
        for clause in payload.get("clauses", []) or []:
            if isinstance(clause, dict) and _text(clause.get("clause")):
                clauses[_text(clause.get("clause"))] = clause
        index[key] = clauses
    return index


def _new_format_key(payload: Mapping[str, Any], path: Path) -> str:
    """새 형식의 공고 키. 공고번호·차수가 있으면 `공고번호_차수`, 없으면 파일명."""
    no = _text(payload.get("공고번호"))
    order = _text(payload.get("차수"))
    if no and order:
        return notice_key(no, order)
    return _text(payload.get("notice")) or path.stem


def _new_format_clauses(labels: Mapping[str, Any]) -> dict[str, LabelEntry]:
    """새 형식 `labels` 사전을 조항별 present·value·note 로 바꿉니다."""
    clauses: dict[str, LabelEntry] = {}
    for clause, raw in labels.items():
        name = _text(clause)
        if not name or not isinstance(raw, Mapping):
            continue
        present_raw = _text(raw.get("present")).upper()
        if present_raw not in (PRESENT_YES, PRESENT_NO):
            continue
        entry: dict[str, Any] = {
            "present": present_raw == PRESENT_YES,
            "value": raw.get("value", ""),
            NEW_FORMAT_FLAG: True,
        }
        note = _text(raw.get("note"))
        if note:
            entry["note"] = note
        clauses[name] = entry
    return clauses


def read_labels(path: str | Path) -> tuple[list[str], list[dict[str, str]]]:
    """labels.csv 를 열 순서와 함께 읽습니다. BOM 은 걷어냅니다."""
    with Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        rows = [{column: row.get(column, "") or "" for column in fieldnames} for row in reader]
    return fieldnames, rows


def read_decisions(path: str | Path) -> list[dict[str, str]]:
    """검수 페이지가 내보낸 결정 CSV 를 읽습니다."""
    with Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def clauses_from_fieldnames(fieldnames: Sequence[str]) -> list[str]:
    """labels.csv 머리글에서 조항 식별자를 머리글 순서대로 뽑습니다."""
    return [
        column[: -len(PRESENT_COLUMN_SUFFIX)]
        for column in fieldnames
        if column.endswith(PRESENT_COLUMN_SUFFIX)
    ]


def _snapshot(decision: Mapping[str, str], side: str) -> LabelEntry | None:
    """결정 CSV 에 함께 실린 A/B 판정 스냅샷. 없으면 None 입니다."""
    present_raw = _text(decision.get(f"{side}판정")).upper()
    if present_raw not in {"Y", "N"}:
        return None
    return {"present": present_raw == PRESENT_YES, "value": _text(decision.get(f"{side}값"))}


def _labeler_entry(
    labelers: LabelerIndex,
    decision: Mapping[str, str],
    key: str,
    clause: str,
    side: str,
) -> LabelEntry | None:
    entry = labelers.get(key, {}).get(clause)
    if entry is not None:
        return entry
    return _snapshot(decision, side)


def _human_result(
    decision: Mapping[str, str],
    labels_a: LabelerIndex,
    labels_b: LabelerIndex,
    key: str,
    clause: str,
) -> dict[str, Any] | None:
    """결정 값으로 사람이 판정한 present·value 를 만듭니다."""
    choice = _text(decision.get("결정"))
    if choice == CHOICE_A:
        entry = _labeler_entry(labels_a, decision, key, clause, "A")
        return dict(entry) if entry is not None else None
    if choice == CHOICE_B:
        entry = _labeler_entry(labels_b, decision, key, clause, "B")
        return dict(entry) if entry is not None else None
    if choice == CHOICE_NONE:
        return {"present": False, "value": ""}
    if choice == CHOICE_DIRECT:
        return {"present": True, "value": _text(decision.get("정답값"))}
    return None


def _decision_error(decision: Mapping[str, str]) -> str | None:
    choice = _text(decision.get("결정"))
    if choice and choice not in CHOICES:
        return f"알 수 없는 결정 값: {choice}"
    return None


def _unknown_decision(
    decision: Mapping[str, str],
    row_index: Mapping[str, Mapping[str, str]],
    clauses: Sequence[str],
) -> bool:
    key = _text(decision.get("공고"))
    clause = _text(decision.get("조항"))
    return key not in row_index or clause not in clauses


def _sample_review(
    decisions: Sequence[Mapping[str, str]],
    row_index: Mapping[str, Mapping[str, str]],
    clauses: Sequence[str],
    labels_a: LabelerIndex,
    labels_b: LabelerIndex,
) -> dict[str, Any]:
    """표본 검수에서 라벨러 일치 값과 사람 판정이 다른 비율을 계산합니다."""
    checked = 0
    errors = 0
    unavailable = 0
    details: list[dict[str, str]] = []
    for decision in decisions:
        if _text(decision.get("이유")) != REASON_SAMPLE:
            continue
        if not _text(decision.get("결정")):
            continue
        key = _text(decision.get("공고"))
        clause = _text(decision.get("조항"))
        if key not in row_index or clause not in clauses:
            continue
        entry_a = labels_a.get(key, {}).get(clause)
        entry_b = labels_b.get(key, {}).get(clause)
        if entry_a is None or entry_b is None:
            entry_a = _labeler_entry(labels_a, decision, key, clause, "A")
            entry_b = _labeler_entry(labels_b, decision, key, clause, "B")
        if entry_a is None or entry_b is None or not agree(entry_a, entry_b):
            unavailable += 1
            continue
        human = _human_result(decision, labels_a, labels_b, key, clause)
        if human is None:
            unavailable += 1
            continue
        checked += 1
        if not agree(human, entry_a):
            errors += 1
            details.append(
                {
                    "공고": key,
                    "조항": clause,
                    "결정": _text(decision.get("결정")),
                    "사람값": _value_text(human.get("value")),
                    "라벨러값": _value_text(entry_a.get("value")),
                }
            )
    rate = (errors / checked) if checked else None
    return {
        "checked": checked,
        "errors": errors,
        "error_rate": round(rate, 4) if rate is not None else None,
        "warn": rate is not None and rate > SAMPLE_ERROR_WARN_RATE,
        "threshold": SAMPLE_ERROR_WARN_RATE,
        "unavailable": unavailable,
        "details": details,
    }


def _apply_entry(
    merged_row: dict[str, str],
    present_column: str,
    value_column: str,
    note_column: str,
    entry: Mapping[str, Any],
) -> None:
    """채택한 라벨러·사람 판정을 gold 칸에 옮깁니다. note 는 있을 때만 덮습니다."""
    merged_row[present_column] = PRESENT_YES if bool(entry.get("present")) else PRESENT_NO
    merged_row[value_column] = _value_text(entry.get("value"))
    note = _text(entry.get("note"))
    if note and entry.get(NEW_FORMAT_FLAG) and note_column in merged_row:
        merged_row[note_column] = note


def merge_rows(
    fieldnames: Sequence[str],
    rows: Sequence[Mapping[str, str]],
    decisions: Sequence[Mapping[str, str]],
    labels_a: LabelerIndex,
    labels_b: LabelerIndex,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """행과 결정을 합쳐 gold 칸을 채운 새 행들과 요약을 돌려줍니다."""
    clauses = clauses_from_fieldnames(fieldnames)
    merged = [{column: row.get(column, "") or "" for column in fieldnames} for row in rows]
    row_index = {notice_key(row.get("공고번호", ""), row.get("차수", "")): row for row in rows}

    decision_index: dict[tuple[str, str], dict[str, str]] = {}
    unknown: list[dict[str, str]] = []
    invalid: list[dict[str, str]] = []
    duplicates: list[dict[str, str]] = []
    for decision in decisions:
        key = _text(decision.get("공고"))
        clause = _text(decision.get("조항"))
        if _unknown_decision(decision, row_index, clauses):
            unknown.append({"공고": key, "조항": clause})
            continue
        error = _decision_error(decision)
        if error is not None:
            invalid.append({"공고": key, "조항": clause, "이유": error})
            continue
        pair = (key, clause)
        if pair in decision_index:
            duplicates.append({"공고": key, "조항": clause})
        decision_index[pair] = dict(decision)

    by_choice = dict.fromkeys(CHOICES, 0)
    filled = 0
    filled_from_agreement = 0
    skipped_empty = 0
    unfilled_disagreement = 0
    missing_labeler: list[dict[str, str]] = []

    for row, merged_row in zip(rows, merged, strict=True):
        key = notice_key(row.get("공고번호", ""), row.get("차수", ""))
        for clause in clauses:
            present_column = f"{clause}{PRESENT_COLUMN_SUFFIX}"
            value_column = f"{clause}{VALUE_COLUMN_SUFFIX}"
            note_column = f"{clause}{NOTE_COLUMN_SUFFIX}"
            merged_row[present_column] = ""
            merged_row[value_column] = ""
            matched_decision = decision_index.get((key, clause))
            if matched_decision is not None:
                choice = _text(matched_decision.get("결정"))
                if not choice:
                    skipped_empty += 1
                    continue
                if choice in (CHOICE_A, CHOICE_B):
                    side = "A" if choice == CHOICE_A else "B"
                    labelers = labels_a if choice == CHOICE_A else labels_b
                    entry = _labeler_entry(labelers, matched_decision, key, clause, side)
                    if entry is None:
                        missing_labeler.append({"공고": key, "조항": clause, "판정": choice})
                        continue
                    _apply_entry(merged_row, present_column, value_column, note_column, entry)
                elif choice == CHOICE_NONE:
                    merged_row[present_column] = PRESENT_NO
                else:
                    merged_row[present_column] = PRESENT_YES
                    merged_row[value_column] = _text(matched_decision.get("정답값"))
                by_choice[choice] += 1
                filled += 1
                continue

            entry_a = labels_a.get(key, {}).get(clause)
            entry_b = labels_b.get(key, {}).get(clause)
            if entry_a is not None and entry_b is not None and agree(entry_a, entry_b):
                _apply_entry(merged_row, present_column, value_column, note_column, entry_a)
                filled += 1
                filled_from_agreement += 1
            else:
                unfilled_disagreement += 1

    summary: dict[str, Any] = {
        "rows": len(rows),
        "clauses": clauses,
        "decisions": len(decisions),
        "filled": filled,
        "filled_by_choice": by_choice,
        "filled_from_agreement": filled_from_agreement,
        "skipped_empty_decision": skipped_empty,
        "unfilled_disagreement": unfilled_disagreement,
        "unknown": unknown,
        "invalid_choices": invalid,
        "duplicate_decisions": duplicates,
        "missing_labeler": missing_labeler,
        "sample_review": _sample_review(decisions, row_index, clauses, labels_a, labels_b),
    }
    return merged, summary


def write_labels(
    path: str | Path, fieldnames: Sequence[str], rows: Sequence[Mapping[str, str]]
) -> None:
    """입력과 같은 열 순서·UTF-8 BOM 으로 labels CSV 를 씁니다."""
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(fieldnames), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_report(path: str | Path, report: Mapping[str, Any]) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _rate_text(rate: float | None) -> str:
    return "-" if rate is None else f"{rate * 100:.2f}%"


def format_summary(summary: Mapping[str, Any]) -> str:
    by_choice = summary["filled_by_choice"]
    assert isinstance(by_choice, dict)
    sample = summary["sample_review"]
    assert isinstance(sample, dict)
    lines = [
        (
            f"병합 완료: 행 {summary['rows']}건, 채움 {summary['filled']}쌍 "
            f"(A {by_choice[CHOICE_A]}, B {by_choice[CHOICE_B]}, "
            f"없음 {by_choice[CHOICE_NONE]}, 직접 {by_choice[CHOICE_DIRECT]}, "
            f"라벨러 일치 {summary['filled_from_agreement']})"
        ),
        (
            f"표본 검수 일치 오류율: {_rate_text(sample['error_rate'])} "
            f"({sample['errors']}/{sample['checked']})"
        ),
    ]
    if sample["warn"]:
        lines.append("경고: 일치 오류율이 5% 를 넘습니다. 라벨러 판정 규칙을 다시 확인하십시오.")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="검수 결정 CSV 와 두 라벨러 결과를 합쳐 gold 칸을 채웁니다."
    )
    parser.add_argument("--labels", required=True, help="입력 labels.csv 경로")
    parser.add_argument("--decisions", required=True, help="검수 결정 CSV 경로")
    parser.add_argument("--labels-a", required=True, help="A 라벨러 JSON 디렉터리")
    parser.add_argument("--labels-b", required=True, help="B 라벨러 JSON 디렉터리")
    parser.add_argument("--out", required=True, help="새 labels.csv 경로")
    parser.add_argument("--report", required=True, help="JSON 요약 보고서 경로")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    labels_path = Path(args.labels)
    out_path = Path(args.out)
    if out_path.resolve() == labels_path.resolve():
        print("입력 labels.csv 를 덮어쓸 수 없습니다.", file=sys.stderr)
        return 2

    try:
        fieldnames, rows = read_labels(labels_path)
        decisions = read_decisions(args.decisions)
        labels_a = load_labeler_dir(args.labels_a)
        labels_b = load_labeler_dir(args.labels_b)
    except OSError as exc:
        print(f"입력 파일을 읽지 못했습니다: {exc}", file=sys.stderr)
        return 2

    merged, summary = merge_rows(fieldnames, rows, decisions, labels_a, labels_b)
    report: dict[str, Any] = {
        "labels": str(labels_path),
        "decisions": args.decisions,
        "labels_a": args.labels_a,
        "labels_b": args.labels_b,
        "out": str(out_path),
        "report": args.report,
        **summary,
    }

    has_errors = bool(summary["unknown"] or summary["invalid_choices"])
    report["status"] = "error" if has_errors else "ok"
    report["written"] = not has_errors
    write_report(args.report, report)

    if has_errors:
        for item in summary["unknown"]:
            print(
                f"오류: labels.csv 에 없는 공고·조항 {item['공고']}|{item['조항']}", file=sys.stderr
            )
        for item in summary["invalid_choices"]:
            print(
                f"오류: {item['공고']}|{item['조항']} {item['이유']}",
                file=sys.stderr,
            )
        print(f"보고서: {args.report}", file=sys.stderr)
        return 1

    write_labels(out_path, fieldnames, merged)
    print(format_summary(summary))
    print(f"출력: {out_path}")
    print(f"보고서: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
