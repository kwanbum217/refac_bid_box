#!/usr/bin/env python3
"""업종 조항 오프라인 재스캔.

`data/gold/copilot_risk_industry_*` 의 `labels.csv` 와 `label_input` 텍스트를
읽어, 업종 조항 5개(`staff_replacement`, `unilateral_termination`,
`payment_deduction`, `liability_shift`, `extra_compensation`)의 스캐너
결과를 채운 새 CSV 를 씁니다. 입력 labels.csv 는 덮어쓰지 않으며, 네트워크와
DB 를 쓰지 않습니다.

업종 조항 스캐너는 운영 설정 `COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED` 가
꺼져 있으면 동작하지 않으므로, 이 스크립트는 스캔하는 동안만 설정 객체의
플래그를 켰다가 원래 값으로 되돌립니다. `.env` 는 바꾸지 않습니다. 기존
5개 조항의 scanner 열 값은 입력 CSV 값을 그대로 옮깁니다.

label_input 텍스트 형식:
    # 공고 R26BK...-000 ...
    # 첨부 ...
    [para:1] 본문
    [cell:0] 표 셀
    (표식이 없는 줄은 앞 단위의 본문에 이어 붙입니다)

사용법:
    uv run python scripts/copilot_gold_rescan_industry.py \
        --labels data/gold/copilot_risk_industry_20261203/labels.csv \
        --label-input data/gold/copilot_risk_industry_20261203/label_input \
        --out .cache/industry_labels_rescanned.csv \
        --report .cache/industry_rescan_report.json
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.app.core.config import settings  # noqa: E402
from src.app.services.attachments.extract import TextUnit  # noqa: E402
from src.app.services.copilot.risk_scan import (  # noqa: E402
    CLAUSES,
    INDUSTRY_CLAUSES,
    RiskFinding,
    scan_risks,
)

SCANNER_SUFFIXES = ("scanner_value", "scanner_level", "scanner_quote")
CONTRACT_KIND = "service"
CONTRACT_SCOPE = "national"
_LEVEL_RANK = {"high": 0, "caution": 1, "normal": 2, "info": 3}
_UNIT_LINE = re.compile(r"^\[([a-z_]+):(\d+)\]\s?(.*)$")

# 기본 5개 조항과 업종 5개 조항을 합친 전체 10개 조항
ALL_CLAUSES = CLAUSES + INDUSTRY_CLAUSES


@contextmanager
def industry_scan_enabled() -> Iterator[None]:
    """스캔하는 동안만 설정 객체의 업종 조항 플래그를 켰다가 되돌립니다."""
    original = settings.COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED
    settings.COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED = True
    try:
        yield
    finally:
        settings.COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED = original


def parse_label_input(text: str) -> list[TextUnit]:
    """label_input 텍스트를 `[단위:번호] 본문` 인용 단위로 읽습니다."""
    units: list[TextUnit] = []
    current_type: str | None = None
    current_index = 0
    current_lines: list[str] = []

    def flush() -> None:
        if current_type is None:
            return
        body = "\n".join(line for line in current_lines).strip()
        if body:
            units.append(TextUnit(current_type, current_index, body))

    for line in text.splitlines():
        matched = _UNIT_LINE.match(line)
        if matched is not None:
            flush()
            current_type = matched.group(1)
            current_index = int(matched.group(2))
            current_lines = [matched.group(3)]
            continue
        if current_type is not None:
            current_lines.append(line)
    flush()
    return units


def _decimal_text(value: Decimal | None) -> str:
    if value is None:
        return ""
    return format(value.normalize(), "f")


def _best_finding(findings: Sequence[RiskFinding], clause: str) -> RiskFinding | None:
    candidates = [finding for finding in findings if finding.clause == clause]
    if not candidates:
        return None
    return min(candidates, key=lambda finding: _LEVEL_RANK.get(finding.level, 99))


def _scanner_columns(fieldnames: Sequence[str], clauses: Sequence[str]) -> list[str]:
    """입력에 없는 지정된 조항들의 scanner 열만 순서대로 만듭니다."""
    columns: list[str] = []
    for clause in clauses:
        for suffix in SCANNER_SUFFIXES:
            column = f"{clause}_{suffix}"
            if column not in fieldnames:
                columns.append(column)
    return columns


def notice_key(row: Mapping[str, str]) -> str:
    return f"{(row.get('공고번호') or '').strip()}_{(row.get('차수') or '').strip()}"


def rescan_rows(
    fieldnames: Sequence[str],
    rows: Sequence[Mapping[str, str]],
    label_input: str | Path,
    *,
    contract_kind: str = CONTRACT_KIND,
    contract_scope: str = CONTRACT_SCOPE,
    all_clauses: bool = False,
) -> tuple[list[str], list[dict[str, str]], dict[str, Any]]:
    """라벨 입력을 다시 스캔해 새 행과 요약을 돌려줍니다.

    all_clauses 가 False 면 업종 조항 5개만 스캔하고 기본 5개 조항의 scanner 열은
    입력 CSV 값을 그대로 둡니다. True 면 10개 조항 모두의 scanner 열을 비우고
    현재 스캐너로 다시 채웁니다.
    """
    directory = Path(label_input)
    target_clauses = ALL_CLAUSES if all_clauses else INDUSTRY_CLAUSES
    out_fieldnames = list(fieldnames) + _scanner_columns(fieldnames, target_clauses)
    rescanned: list[dict[str, str]] = []
    missing: list[str] = []
    failed: list[dict[str, str]] = []
    scanned = 0
    counts = dict.fromkeys(target_clauses, 0)

    for row in rows:
        out_row = {column: row.get(column, "") or "" for column in out_fieldnames}
        for clause in target_clauses:
            for suffix in SCANNER_SUFFIXES:
                column = f"{clause}_{suffix}"
                if column in out_row:
                    out_row[column] = ""
        rescanned.append(out_row)

        key = notice_key(row)
        path = directory / f"{key}.txt"
        if not path.is_file():
            missing.append(key)
            continue
        try:
            units = parse_label_input(path.read_text(encoding="utf-8", errors="replace"))
        except OSError as exc:
            failed.append({"공고": key, "이유": str(exc)})
            continue
        with industry_scan_enabled():
            findings = scan_risks(units, contract_kind=contract_kind, contract_scope=contract_scope)
        scanned += 1
        for clause in target_clauses:
            best = _best_finding(findings, clause)
            if best is None:
                continue
            out_row[f"{clause}_scanner_value"] = _decimal_text(best.value)
            out_row[f"{clause}_scanner_level"] = best.level
            out_row[f"{clause}_scanner_quote"] = best.quote
            counts[clause] += 1

    summary: dict[str, Any] = {
        "rows": len(rows),
        "scanned": scanned,
        "missing_inputs": missing,
        "failed_inputs": failed,
        "positive_counts": counts,
        "added_columns": _scanner_columns(fieldnames, target_clauses),
        "contract_kind": contract_kind,
        "contract_scope": contract_scope,
        "all_clauses": all_clauses,
    }
    return out_fieldnames, rescanned, summary


def read_labels(path: str | Path) -> tuple[list[str], list[dict[str, str]]]:
    with Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        rows = [{column: row.get(column, "") or "" for column in fieldnames} for row in reader]
    return fieldnames, rows


def write_labels(
    path: str | Path, fieldnames: Sequence[str], rows: Sequence[Mapping[str, str]]
) -> None:
    """입력과 같은 UTF-8 BOM 으로 새 labels CSV 를 씁니다."""
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(fieldnames), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="조항을 오프라인으로 다시 스캔해 labels CSV 사본을 만듭니다."
    )
    parser.add_argument("--labels", required=True, help="입력 labels.csv 경로")
    parser.add_argument("--label-input", required=True, help="label_input 텍스트 디렉터리")
    parser.add_argument("--out", required=True, help="새 labels.csv 경로")
    parser.add_argument("--report", default="", help="JSON 요약 보고서 경로(선택)")
    parser.add_argument("--contract-kind", default=CONTRACT_KIND)
    parser.add_argument("--contract-scope", default=CONTRACT_SCOPE)
    parser.add_argument(
        "--all-clauses",
        action="store_true",
        help="기본 5개 조항도 포함해 10개 조항 모두를 다시 스캔합니다.",
    )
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
    except OSError as exc:
        print(f"labels.csv 를 읽지 못했습니다: {exc}", file=sys.stderr)
        return 2

    out_fieldnames, rescanned, summary = rescan_rows(
        fieldnames,
        rows,
        args.label_input,
        contract_kind=args.contract_kind,
        contract_scope=args.contract_scope,
        all_clauses=args.all_clauses,
    )
    write_labels(out_path, out_fieldnames, rescanned)

    report = {
        "labels": str(labels_path),
        "label_input": args.label_input,
        "out": str(out_path),
        **summary,
    }
    if args.report:
        destination = Path(args.report)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    counts = summary["positive_counts"]
    assert isinstance(counts, dict)
    target_clauses = ALL_CLAUSES if args.all_clauses else INDUSTRY_CLAUSES
    detail = ", ".join(f"{clause} {counts[clause]}" for clause in target_clauses)
    label = "전체 조항" if args.all_clauses else "업종 조항"
    print(f"재스캔 완료: 행 {summary['rows']}건, 입력 있음 {summary['scanned']}건")
    print(f"{label} 양성: {detail}")
    if summary["missing_inputs"]:
        print(f"입력 없음: {len(summary['missing_inputs'])}건")
    print(f"출력: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
