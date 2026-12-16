#!/usr/bin/env python3
"""
scripts/load_method_reclass.py

낙찰방법 재분류 배치 결과 JSONL 을 `notice_method_reclassifications` 에 적재합니다.

기본은 dry-run 입니다. 파일을 읽어 행 단위로 검증하고 파일별 줄 수, 유효 행,
오류 행(사유별), verdict·rule_version 분포만 출력하며 DB 세션을 열지 않습니다.
`--execute` 를 명시할 때만 `upsert_reclassifications` 로 batch-size 씩 쓰고
배치마다 commit 합니다. 한 배치가 실패하면 rollback 후 중단하고 마지막 성공
배치 위치를 보고합니다.

행 단위 규칙:
- 필수 필드가 없거나, 알 수 없는 verdict 이거나, 문자열 열 길이를 넘거나,
  pass_score 가 숫자가 아니거나, judged_at 을 파싱할 수 없으면 그 행은 버리고
  사유를 모읍니다.
- quote 가 Text 상한(65535 바이트)을 넘으면 UTF-8 기준으로 잘라 넣고 건수를 셉니다.
- 같은 (공고번호, 차수, rule_version) 이 여러 줄이면 마지막 줄을 씁니다.
- JSONL 의 files_total·files_used·extract_failed·error 같은 부가 필드는 버리고,
  JSONL 에 없는 file_id 는 None 으로 둡니다.

실행:
    uv run python scripts/load_method_reclass.py .cache/reclass_batch/results_r1.jsonl
    uv run python scripts/load_method_reclass.py a.jsonl b.jsonl --execute --batch-size 500
    uv run python scripts/load_method_reclass.py a.jsonl --report .orca/reports/load.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import String  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from src.app.models.method_reclass import (  # noqa: E402
    VERDICTS,
    NoticeMethodReclassification,
)
from src.app.services.method_reclass_store import (  # noqa: E402
    insert_reclassifications_if_absent,
    upsert_reclassifications,
)

# 모델의 String 열 길이. 이 길이를 넘는 값은 행 단위 오류로 버립니다.
STRING_LIMITS: dict[str, int] = {
    column.name: column.type.length
    for column in NoticeMethodReclassification.__table__.columns
    if isinstance(column.type, String) and column.type.length is not None
}

# 모델 quote 열은 MySQL TEXT 입니다. UTF-8 바이트 상한을 넘으면 잘라 넣습니다.
QUOTE_MAX_BYTES = 65535

# 저장 함수가 요구하는 열. category 는 저장 함수의 필수 열이라 함께 검사합니다.
REQUIRED_FIELDS = (
    "bid_ntce_no",
    "bid_ntce_ord",
    "category",
    "verdict",
    "rule_version",
    "judged_at",
)

# JSONL 에는 있으나 테이블 열이 아닌 부가 필드. 읽고 버립니다.
EXTRA_FIELDS = ("files_total", "files_used", "extract_failed", "error")

# 모델 열 이름. JSONL 에서 이 열만 옮깁니다.
COLUMN_NAMES = tuple(
    column.name for column in NoticeMethodReclassification.__table__.columns if column.name != "id"
)

DEFAULT_BATCH_SIZE = 500


@dataclass
class RowIssue:
    """버린 행 하나와 사유."""

    path: str
    line: int
    reason: str


@dataclass
class FileStats:
    """파일 하나의 읽기 결과."""

    path: str
    lines: int = 0
    blank_lines: int = 0
    valid_rows: int = 0
    error_rows: int = 0
    duplicate_rows: int = 0


@dataclass
class ParsedRows:
    """모든 JSONL 을 읽은 결과. rows 는 중복 키를 합친 최종 적재 대상입니다."""

    rows: list[dict[str, Any]] = field(default_factory=list)
    issues: list[RowIssue] = field(default_factory=list)
    files: list[FileStats] = field(default_factory=list)
    duplicate_rows: int = 0
    quote_truncated: int = 0


def _text(value: Any, name: str) -> str | None:
    """문자열 열 값을 정리합니다. None 은 그대로 두고 그 밖의 타입은 버립니다."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"not_string:{name}")
    return value


def _parse_judged_at(value: Any) -> datetime:
    """UTC ISO 문자열을 naive UTC datetime 으로 바꿉니다."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        normalized = value.strip()
        if normalized.endswith(("Z", "z")):
            normalized = f"{normalized[:-1]}+00:00"
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError as exc:
            raise ValueError("bad_judged_at") from exc
    else:
        raise ValueError("bad_judged_at")

    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


def _parse_pass_score(value: Any) -> Decimal | None:
    """pass_score 를 Decimal 로 바꿉니다. null 은 None 입니다."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("bad_pass_score")
    if isinstance(value, Decimal):
        parsed = value
    elif isinstance(value, (int, float)):
        parsed = Decimal(str(value))
    elif isinstance(value, str) and value.strip():
        try:
            parsed = Decimal(value.strip())
        except InvalidOperation as exc:
            raise ValueError("bad_pass_score") from exc
    else:
        raise ValueError("bad_pass_score")

    if not parsed.is_finite():
        raise ValueError("bad_pass_score")
    return parsed


def _truncate_quote(value: Any) -> tuple[str | None, bool]:
    """quote 를 UTF-8 65535 바이트 이하로 자릅니다. 잘렸는지도 돌려줍니다."""
    quote = _text(value, "quote")
    if quote is None:
        return None, False
    encoded = quote.encode("utf-8")
    if len(encoded) <= QUOTE_MAX_BYTES:
        return quote, False
    return encoded[:QUOTE_MAX_BYTES].decode("utf-8", errors="ignore"), True


def normalize_row(payload: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """JSONL 한 줄을 저장 가능한 행으로 바꿉니다.

    문제가 있으면 사유 문자열을 가진 ValueError 를 던집니다.
    두 번째 반환값은 quote 를 잘랐는지 여부입니다.
    """
    missing = [name for name in REQUIRED_FIELDS if payload.get(name) in (None, "")]
    if missing:
        raise ValueError(f"missing_required:{missing[0]}")

    verdict = payload["verdict"]
    if verdict not in VERDICTS:
        raise ValueError(f"unknown_verdict:{verdict}")

    row: dict[str, Any] = {}
    truncated = False
    for name in COLUMN_NAMES:
        value = payload.get(name)
        if name == "quote":
            row[name], truncated = _truncate_quote(value)
            continue
        if name == "judged_at":
            row[name] = _parse_judged_at(value)
            continue
        if name == "pass_score":
            row[name] = _parse_pass_score(value)
            continue
        if name == "file_id":
            # JSONL 에 file_id 가 없으므로 항상 None 으로 둡니다.
            row[name] = None
            continue
        text_value = _text(value, name)
        row[name] = text_value

    for name, limit in STRING_LIMITS.items():
        value = row.get(name)
        if isinstance(value, str) and len(value) > limit:
            raise ValueError(f"too_long:{name}")

    return row, truncated


def _iter_lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def parse_files(paths: Sequence[Path]) -> ParsedRows:
    """여러 JSONL 을 읽어 행을 검증·중복 제거하고 오류를 모읍니다."""
    parsed = ParsedRows()
    deduped: dict[tuple[str, str, str], dict[str, Any]] = {}

    for path in paths:
        stats = FileStats(path=str(path))
        parsed.files.append(stats)
        for line_no, line in enumerate(_iter_lines(path), 1):
            stats.lines += 1
            if not line.strip():
                stats.blank_lines += 1
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                stats.error_rows += 1
                parsed.issues.append(RowIssue(str(path), line_no, "invalid_json"))
                continue
            if not isinstance(payload, dict):
                stats.error_rows += 1
                parsed.issues.append(RowIssue(str(path), line_no, "not_object"))
                continue

            try:
                row, truncated = normalize_row(payload)
            except ValueError as exc:
                stats.error_rows += 1
                parsed.issues.append(RowIssue(str(path), line_no, str(exc)))
                continue

            stats.valid_rows += 1
            if truncated:
                parsed.quote_truncated += 1

            key = (row["bid_ntce_no"], row["bid_ntce_ord"], row["rule_version"])
            if key in deduped:
                stats.duplicate_rows += 1
                parsed.duplicate_rows += 1
            else:
                parsed.rows.append(row)
            deduped[key] = row

    parsed.rows = [deduped[key] for key in dict.fromkeys(deduped)]
    # dict.fromkeys 는 삽입 순서를 유지하므로 위 재구성은 중복 제거 후 최종 값만
    # 남깁니다. rows 의 순서는 파일·줄 순서입니다.
    return parsed


def _distribution(rows: Sequence[Mapping[str, Any]], column: str) -> dict[str, int]:
    counter = Counter(str(row.get(column)) for row in rows if row.get(column) is not None)
    return dict(sorted(counter.items()))


def build_summary(parsed: ParsedRows, *, execute: bool) -> dict[str, Any]:
    """dry-run·적재 결과 보고서의 공통 부분을 만듭니다."""
    reasons = Counter(issue.reason for issue in parsed.issues)
    return {
        "status": "dry_run" if not execute else "ok",
        "execute": execute,
        "files": [
            {
                "path": stats.path,
                "lines": stats.lines,
                "blank_lines": stats.blank_lines,
                "valid_rows": stats.valid_rows,
                "error_rows": stats.error_rows,
                "duplicate_rows": stats.duplicate_rows,
            }
            for stats in parsed.files
        ],
        "total_lines": sum(stats.lines for stats in parsed.files),
        "valid_rows": sum(stats.valid_rows for stats in parsed.files),
        "rows_to_write": len(parsed.rows),
        "duplicate_rows": parsed.duplicate_rows,
        "error_rows": len(parsed.issues),
        "error_reasons": dict(sorted(reasons.items())),
        "errors": [
            {"file": issue.path, "line": issue.line, "reason": issue.reason}
            for issue in parsed.issues
        ],
        "quote_truncated": parsed.quote_truncated,
        "verdicts": _distribution(parsed.rows, "verdict"),
        "rule_versions": _distribution(parsed.rows, "rule_version"),
        "batches": [],
        "rows_written": 0,
        "last_successful_batch": None,
        "last_successful_row": 0,
        "error": None,
    }


def apply_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    session_factory: Any,
    batch_size: int,
    summary: dict[str, Any],
) -> dict[str, Any]:
    """행을 batch_size 씩 upsert 하고 배치마다 commit 합니다.

    실패하면 rollback 후 중단하고 마지막 성공 배치 위치를 summary 에 남깁니다.
    """
    session = session_factory()
    try:
        total = len(rows)
        for index, start in enumerate(range(0, total, batch_size)):
            batch = rows[start : start + batch_size]
            try:
                saved = upsert_reclassifications(session, batch)
            except Exception as exc:
                session.rollback()
                summary["status"] = "error"
                summary["error"] = f"{type(exc).__name__}: {exc}"
                summary["last_successful_batch"] = index - 1 if index > 0 else None
                summary["last_successful_row"] = start
                return summary

            summary["rows_written"] += saved
            summary["batches"].append(
                {"index": index, "start": start, "rows": len(batch), "saved": saved}
            )
            summary["last_successful_batch"] = index
            summary["last_successful_row"] = start + len(batch)

        summary["status"] = "ok"
        return summary
    finally:
        session.close()


def apply_payloads(
    payloads: Sequence[Mapping[str, Any]],
    *,
    session_factory: Any = None,
) -> int:
    """검증된 새 판정 행만 추가합니다.

    같은 (공고번호, 차수, rule_version) 키가 이미 있으면 갱신하지 않고 건너뜁니다.
    그림자 적재처럼 기존 행을 보존해야 하는 경로에서 사용합니다.
    """
    if not payloads:
        return 0

    normalized: dict[tuple[str, str, str], dict[str, Any]] = {}
    for payload in payloads:
        row, _ = normalize_row(payload)
        key = (str(row["bid_ntce_no"]), str(row["bid_ntce_ord"]), str(row["rule_version"]))
        normalized[key] = row
    if not normalized:
        return 0

    if session_factory is None:
        from src.app.core.db import SessionLocal

        session_factory = SessionLocal

    session = session_factory()
    try:
        return insert_reclassifications_if_absent(session, list(normalized.values()))
    finally:
        session.close()


def apply_judge_results(
    db: Session,
    records: Sequence[Mapping[str, Any]],
    *,
    commit: bool = True,
) -> dict[str, Any]:
    """판정 레코드를 행 단위로 검증해 새 행만 적재하고 집계를 돌려줍니다.

    `apply_payloads` 와 다릅니다.
    - 레코드 하나가 검증에 걸려도 실행을 멈추지 않고 사유를 모아 돌려줍니다.
      일일 판정 고리는 하루 수백 건을 한 번에 넣으므로, 한 건의 이상한 레코드가
      남은 공고 전체를 미판정으로 남기면 안 됩니다.
    - 호줌 인이 연 세션을 그대로 씁니다. 호출부가 트랜잭션과 마감을 책임집니다.

    반환값은 `records`(입력 수), `accepted`(검증 통과 수), `written`(실제 삽입 행),
    `errors`(거른 사유), `verdicts`(판정별 통과 수) 입니다.
    """
    accepted: list[dict[str, Any]] = []
    errors: list[str] = []
    verdicts: dict[str, int] = {}
    seen: set[tuple[str, str, str]] = set()
    for record in records:
        label = f"{record.get('bid_ntce_no')}_{record.get('bid_ntce_ord')}"
        try:
            row, _ = normalize_row(record)
        except ValueError as exc:
            errors.append(f"{label}: {exc}")
            continue
        key = (str(row["bid_ntce_no"]), str(row["bid_ntce_ord"]), str(row["rule_version"]))
        if key in seen:
            continue
        seen.add(key)
        accepted.append(row)
        verdict = str(row["verdict"])
        verdicts[verdict] = verdicts.get(verdict, 0) + 1

    written = 0
    if accepted:
        written = insert_reclassifications_if_absent(db, accepted)
        if commit and written:
            db.commit()
    return {
        "records": len(records),
        "accepted": len(accepted),
        "written": written,
        "errors": errors,
        "verdicts": verdicts,
    }


def run(
    paths: Sequence[Path],
    *,
    execute: bool = False,
    batch_size: int = DEFAULT_BATCH_SIZE,
    session_factory: Any = None,
) -> dict[str, Any]:
    """JSONL 을 검증하고, execute 일 때만 DB 에 적재합니다."""
    if not paths:
        raise ValueError("읽을 JSONL 경로가 없습니다")
    if batch_size < 1:
        raise ValueError("batch-size 는 1 이상이어야 합니다")
    for path in paths:
        if not path.is_file():
            raise ValueError(f"파일이 없습니다: {path}")

    parsed = parse_files(paths)
    summary = build_summary(parsed, execute=execute)
    if not execute or not parsed.rows:
        return summary

    if session_factory is None:
        from src.app.core.db import SessionLocal

        session_factory = SessionLocal

    return apply_rows(
        parsed.rows,
        session_factory=session_factory,
        batch_size=batch_size,
        summary=summary,
    )


def _format_distribution(label: str, values: Mapping[str, int]) -> str:
    if not values:
        return f"{label}: (없음)"
    joined = ", ".join(f"{key}={count}" for key, count in values.items())
    return f"{label}: {joined}"


def print_summary(summary: Mapping[str, Any]) -> None:
    """사람이 읽는 요약을 표준출력에 씁니다."""
    for stats in summary["files"]:
        print(
            f"[파일] {stats['path']} 줄 {stats['lines']} "
            f"유효 {stats['valid_rows']} 오류 {stats['error_rows']} "
            f"중복 {stats['duplicate_rows']}"
        )
    mode = "execute" if summary["execute"] else "dry-run"
    print(
        f"[{mode}] 적재 대상 {summary['rows_to_write']}행 "
        f"(유효 {summary['valid_rows']}, 중복 {summary['duplicate_rows']}, "
        f"오류 {summary['error_rows']}, quote 절단 {summary['quote_truncated']})"
    )
    if summary["error_reasons"]:
        print(_format_distribution("오류 사유", summary["error_reasons"]))
    print(_format_distribution("verdict", summary["verdicts"]))
    print(_format_distribution("rule_version", summary["rule_versions"]))
    if summary["execute"]:
        print(
            f"적재 {summary['rows_written']}행, 배치 {len(summary['batches'])}개, "
            f"마지막 성공 배치 {summary['last_successful_batch']}"
        )
    if summary["error"]:
        print(f"오류로 중단했습니다: {summary['error']}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="낙찰방법 재분류 결과 JSONL 을 notice_method_reclassifications 에 적재합니다.",
    )
    parser.add_argument("jsonl", nargs="+", type=Path, help="배치 재분류 결과 JSONL 경로")
    parser.add_argument(
        "--execute",
        action="store_true",
        help="실제로 DB 에 씁니다. 지정하지 않으면 dry-run 입니다.",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=f"한 번에 upsert 할 행 수 (기본 {DEFAULT_BATCH_SIZE})",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=None,
        help="검증·적재 결과를 JSON 으로 저장할 경로",
    )
    return parser


def run_cli(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        summary = run(
            args.jsonl,
            execute=args.execute,
            batch_size=args.batch_size,
        )
    except ValueError as exc:
        print(f"입력 오류: {exc}", file=sys.stderr)
        return 2

    print_summary(summary)

    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    return 1 if summary["status"] == "error" else 0


def main(argv: Sequence[str] | None = None) -> int:
    return run_cli(argv)


if __name__ == "__main__":
    raise SystemExit(main())
