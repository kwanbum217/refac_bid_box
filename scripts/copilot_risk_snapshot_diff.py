"""독소조항(코파일럿 02 카드) 판정 전수 비교 도구.

저장된 첨부 텍스트가 있는 공고마다 현재 코드의 `risk_scan.scan_risks` 결과를
TSV 로 덤프하고(dump), 두 덤프를 (공고번호, 차수, 조항, 인용, 위치) 키로 비교해
값(value, unit, baseline, level) 차이와 한쪽에만 있는 키를 보고합니다(diff).
판정 엔진 이관과 규칙 승격 게이트의 "전수 비교 의도 밖 변경 0건" 기준을
기계로 판정하는 입력입니다.

판정 로직은 여기서 만들지 않습니다. 저장 단위 선택은
`risk_findings._stored_text_units`, 판정은 `risk_scan.scan_risks`, 계약
종류·범위는 `risk_findings.contract_kind_for_category` 와
`contract_scope_for_institution` 을 그대로 씁니다. DB 는 SELECT 만 하고
커밋하지 않습니다(`analyze_notice` 처럼 기존 행을 지우지 않음).

사용법:

    uv run python scripts/copilot_risk_snapshot_diff.py dump --limit 50 \
        --output .cache/before.tsv --keys-output .cache/before.keys
    uv run python scripts/copilot_risk_snapshot_diff.py dump --limit 50 \
        --output .cache/after.tsv --keys-output .cache/after.keys
    uv run python scripts/copilot_risk_snapshot_diff.py diff .cache/before.tsv .cache/after.tsv \
        --before-keys .cache/before.keys --after-keys .cache/after.keys

--expect 는 이번 변경으로 바뀌어도 되는 공고 키 목록 파일입니다. --keys-output
형식(공고번호, 차수 TSV)을 그대로 쓰며, 목록 밖 공고의 차이가 1건 이상이면
종료 코드 1, 없으면 0 입니다. 두 dump 의 입력 키 목록이 다르면 비교할 수
없으므로 종료 코드 2 입니다.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import date, datetime
from datetime import time as day_time
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import select, text, tuple_  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from src.app.models.attachments import (  # noqa: E402
    ATTACHMENT_STATUS_STORED,
    BidAttachmentFile,
)
from src.app.models.bids import BidAnnouncement  # noqa: E402
from src.app.services.copilot import risk_findings, risk_scan  # noqa: E402

SNAPSHOT_COLUMNS: tuple[str, ...] = (
    "bid_ntce_no",
    "bid_ntce_ord",
    "clause",
    "value",
    "unit",
    "baseline",
    "level",
    "quote",
    "rule_version",
    "location",
)
KEY_COLUMNS: tuple[str, ...] = ("bid_ntce_no", "bid_ntce_ord")
SNAPSHOT_KEY_COLUMNS: tuple[str, ...] = (
    "bid_ntce_no",
    "bid_ntce_ord",
    "clause",
    "quote",
    "location",
)
CHANGE_COLUMNS: tuple[str, ...] = ("value", "unit", "baseline", "level")
ANNOUNCEMENT_CHUNK = 400

NoticeKey = tuple[str, str]
SnapshotKey = tuple[str, str, str, str]
Snapshot = dict[SnapshotKey, dict[str, str]]


@contextmanager
def _session_scope(session: Session | None) -> Iterator[Session]:
    """읽기 전용 세션을 엽니다. 넘겨받은 세션은 닫지 않습니다.

    직접 연 MySQL 세션은 트랜잭션을 READ ONLY 로 열고 어떤 경우에도 커밋하지
    않습니다. SQLite 는 SET SESSION 문법이 없으므로 건너뜁니다.
    """
    if session is not None:
        yield session
        return

    from src.app.core.db import SessionLocal

    opened = SessionLocal()
    try:
        if opened.bind is not None and opened.bind.dialect.name == "mysql":
            opened.execute(text("SET SESSION TRANSACTION READ ONLY"))
        yield opened
    finally:
        opened.rollback()
        opened.close()


def collect_notice_keys(
    session: Session, *, as_of: date | None = None, limit: int | None = None
) -> list[NoticeKey]:
    """저장된 첨부가 있는 공고 키를 (공고번호, 차수) 오름차순으로 모읍니다.

    --as-of 는 공고일시가 그날 끝 이전인 공고만 남깁니다. 공고 행이 없어
    날짜를 알 수 없는 키는 버리지 않습니다(첨부만 있고 공고 행이 없는 경우).
    --limit 은 정렬 뒤 앞에서부터 자릅니다.
    """
    statement = (
        select(BidAttachmentFile.bid_ntce_no, BidAttachmentFile.bid_ntce_ord)
        .where(BidAttachmentFile.status == ATTACHMENT_STATUS_STORED)
        .distinct()
        .order_by(BidAttachmentFile.bid_ntce_no.asc(), BidAttachmentFile.bid_ntce_ord.asc())
    )
    keys: list[NoticeKey] = [
        (str(no or ""), str(ord_ or "")) for no, ord_ in session.execute(statement).all()
    ]
    if as_of is not None:
        cutoff = datetime.combine(as_of, day_time.max)
        dates = _announcement_dates(session, keys)
        keys = [key for key in keys if dates.get(key) is None or dates[key] <= cutoff]
    if limit is not None:
        keys = keys[: max(limit, 0)]
    return keys


def _load_announcements(
    session: Session, keys: Sequence[NoticeKey]
) -> dict[NoticeKey, BidAnnouncement]:
    """공고 키별 대표 공고 행을 읽습니다.

    같은 (공고번호, 차수)에 업무구분이 다른 행이 있을 수 있으므로 id 가 가장
    작은 행을 대표로 씁니다. 업무구분·수요기관이 행마다 같다는 전제를 두지
    않으면서도 같은 DB 에서 항상 같은 행을 고르기 위한 규칙입니다.
    """
    announcements: dict[NoticeKey, BidAnnouncement] = {}
    for start in range(0, len(keys), ANNOUNCEMENT_CHUNK):
        chunk = list(keys[start : start + ANNOUNCEMENT_CHUNK])
        rows = (
            session.execute(
                select(BidAnnouncement)
                .where(tuple_(BidAnnouncement.bid_ntce_no, BidAnnouncement.bid_ntce_ord).in_(chunk))
                .order_by(BidAnnouncement.id.asc())
            )
            .scalars()
            .all()
        )
        for row in rows:
            announcements.setdefault((row.bid_ntce_no, row.bid_ntce_ord), row)
    return announcements


def _announcement_dates(
    session: Session, keys: Sequence[NoticeKey]
) -> dict[NoticeKey, datetime | None]:
    dates: dict[NoticeKey, datetime | None] = {}
    for key, row in _load_announcements(session, keys).items():
        dates[key] = row.bid_ntce_dt
    return dates


def _cell_text(value: str) -> str:
    """TSV 한 칸을 깨뜨리는 탭·줄바꿈만 공백으로 바꿉니다."""
    return value.replace("\t", " ").replace("\r", " ").replace("\n", " ")


def scan_notice(
    session: Session, key: NoticeKey, announcement: BidAnnouncement | None
) -> list[dict[str, str]]:
    """공고 하나의 저장 텍스트를 현재 스캐너로 판정해 스냅샷 행으로 만듭니다.

    `analyze_notice` 와 같은 대체 규칙을 씁니다. 업종을 모르면 스캐너에는
    `_SCANNER_FALLBACK_CONTRACT_KIND` 를 넘기고, 결과의 지체상금률 비교 기준은
    `_without_contract_baseline` 으로 떼어 냅니다. DB 에는 쓰지 않습니다.
    """
    units, _file_ids = risk_findings._stored_text_units(session, key[0], key[1])
    contract_kind = risk_findings.contract_kind_for_category(
        announcement.category if announcement is not None else None
    )
    contract_scope = risk_findings.contract_scope_for_institution(
        announcement.dminstt_nm if announcement is not None else None
    )
    scanned = risk_scan.scan_risks(
        units,
        contract_kind=contract_kind or risk_findings._SCANNER_FALLBACK_CONTRACT_KIND,
        contract_scope=contract_scope,
    )
    if contract_kind is None:
        scanned = [risk_findings._without_contract_baseline(finding) for finding in scanned]
    return [
        {
            "bid_ntce_no": key[0],
            "bid_ntce_ord": key[1],
            "clause": finding.clause,
            "value": risk_findings._number_text(finding.value),
            "unit": finding.unit or "",
            "baseline": risk_findings._number_text(finding.baseline),
            "level": finding.level,
            "quote": _cell_text(finding.quote),
            "rule_version": finding.rule_version,
            "location": risk_findings._location_text(finding.location),
        }
        for finding in scanned
    ]


def sort_rows(rows: Sequence[dict[str, str]]) -> list[dict[str, str]]:
    """행을 스냅샷 열 전체 순서로 정렬해 같은 입력이면 바이트가 같게 합니다."""
    return sorted(rows, key=lambda row: tuple(row[column] for column in SNAPSHOT_COLUMNS))


def build_snapshot(session: Session, keys: Sequence[NoticeKey]) -> list[dict[str, str]]:
    """입력 키 목록의 판정을 모아 결정적 순서의 스냅샷 행으로 만듭니다."""
    announcements = _load_announcements(session, keys)
    rows: list[dict[str, str]] = []
    for key in keys:
        rows.extend(scan_notice(session, key, announcements.get(key)))
    return sort_rows(rows)


@contextmanager
def _industry_clauses(choice: str | None) -> Iterator[None]:
    """--industry-clauses 값(on/off)이 있으면 호출 동안 설정 플래그를 고정합니다.

    문자열 "off" 는 참으로 평가되므로 반드시 bool 로 바꿔 넣습니다.
    """
    if choice is None:
        yield
        return
    previous = risk_scan.settings.COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED
    risk_scan.settings.COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED = choice == "on"
    try:
        yield
    finally:
        risk_scan.settings.COPILOT_RISK_INDUSTRY_CLAUSES_ENABLED = previous


def write_snapshot(path: str | Path, rows: Sequence[dict[str, str]]) -> None:
    """스냅샷을 TSV 로 씁니다. 줄바꿈은 LF 로 고정합니다."""
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=list(SNAPSHOT_COLUMNS),
            delimiter="\t",
            lineterminator="\n",
            extrasaction="ignore",
        )
        writer.writeheader()
        writer.writerows(rows)


def write_keys(path: str | Path, keys: Sequence[NoticeKey]) -> None:
    """입력 공고 키 목록을 TSV 로 씁니다. diff 의 --expect 와 같은 형식입니다."""
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        writer.writerow(KEY_COLUMNS)
        writer.writerows(keys)


def read_snapshot(path: str | Path) -> Snapshot:
    """스냅샷 TSV 를 (공고번호, 차수, 조항, 인용, 위치) 키 사전으로 읽습니다.

    업종 조항은 같은 문장이 공고 안 여러 문단에 되풀이될 수 있어 위치까지 키에 넣습니다.
    """
    source = Path(path)
    with source.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        missing = [column for column in SNAPSHOT_COLUMNS if column not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"{source} 에 없는 열: {', '.join(missing)}")
        snapshot: Snapshot = {}
        for row in reader:
            values = {column: row.get(column) or "" for column in SNAPSHOT_COLUMNS}
            key = tuple(values[column] for column in SNAPSHOT_KEY_COLUMNS)
            if key in snapshot:
                raise ValueError(f"{source} 에 중복 키: {' / '.join(key)}")
            snapshot[key] = values
    return snapshot


def read_keys(path: str | Path) -> list[NoticeKey]:
    """키 목록 TSV 를 읽습니다. 머리글 줄과 빈 줄은 건너뜁니다.

    한 칸짜리 줄은 차수를 가리지 않는 키(공고번호, "")로 읽습니다.
    """
    source = Path(path)
    if not source.is_file():
        raise FileNotFoundError(f"키 목록 파일이 없습니다: {source}")
    keys: list[NoticeKey] = []
    for line in source.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parts = line.split("\t")
        if parts[0].strip() == KEY_COLUMNS[0]:
            continue
        notice_no = parts[0].strip()
        notice_ord = parts[1].strip() if len(parts) > 1 else ""
        if notice_no:
            keys.append((notice_no, notice_ord))
    return keys


def default_keys_path(dump_path: str | Path) -> Path:
    """dump 가 --keys-output 없이도 남기는 기본 키 목록 경로입니다."""
    return Path(f"{dump_path}.keys")


def load_expect(path: str | Path) -> set[NoticeKey]:
    return set(read_keys(path))


def diff_snapshots(before: Snapshot, after: Snapshot) -> dict[str, Any]:
    """두 스냅샷의 값 차이와 한쪽에만 있는 키를 모읍니다."""
    value_changed: list[dict[str, Any]] = []
    for key in sorted(set(before) & set(after)):
        changes = {
            column: {"before": before[key][column], "after": after[key][column]}
            for column in CHANGE_COLUMNS
            if before[key][column] != after[key][column]
        }
        if changes:
            value_changed.append({**_snapshot_key_dict(key), "changes": changes})
    only_before = [_snapshot_key_dict(key) for key in sorted(set(before) - set(after))]
    only_after = [_snapshot_key_dict(key) for key in sorted(set(after) - set(before))]
    changed_notices = sorted(
        {(item["bid_ntce_no"], item["bid_ntce_ord"]) for item in value_changed}
        | {(item["bid_ntce_no"], item["bid_ntce_ord"]) for item in only_before}
        | {(item["bid_ntce_no"], item["bid_ntce_ord"]) for item in only_after}
    )
    return {
        "counts": {
            "before_rows": len(before),
            "after_rows": len(after),
            "value_changed": len(value_changed),
            "only_before": len(only_before),
            "only_after": len(only_after),
            "changed_rows": len(value_changed) + len(only_before) + len(only_after),
            "changed_notices": len(changed_notices),
        },
        "changed_notices": [_notice_key_text(key) for key in changed_notices],
        "value_changed": value_changed,
        "only_before": only_before,
        "only_after": only_after,
    }


def _snapshot_key_dict(key: SnapshotKey) -> dict[str, str]:
    return dict(zip(SNAPSHOT_KEY_COLUMNS, key, strict=True))


def _notice_key_text(key: NoticeKey) -> str:
    return f"{key[0]} {key[1]}".strip()


def _item_notice_key(item: dict[str, Any]) -> NoticeKey:
    return (item["bid_ntce_no"], item["bid_ntce_ord"])


def compare_keys(
    before_keys: Sequence[NoticeKey], after_keys: Sequence[NoticeKey]
) -> dict[str, Any]:
    """두 dump 의 입력 키 목록이 같은지 비교합니다."""
    before = set(before_keys)
    after = set(after_keys)
    return {
        "matched": before == after,
        "before_count": len(before),
        "after_count": len(after),
        "only_before": [_notice_key_text(key) for key in sorted(before - after)],
        "only_after": [_notice_key_text(key) for key in sorted(after - before)],
    }


def compare_expect(result: dict[str, Any], expect: set[NoticeKey]) -> dict[str, Any]:
    """차이 항목을 --expect 공고 키 목록과 대조해 의도 밖 변경을 셉니다.

    한 칸짜리 기대 키(공고번호, "")는 그 공고의 모든 차수를 허용합니다.
    """
    items = [
        *result["value_changed"],
        *result["only_before"],
        *result["only_after"],
    ]
    unintended: list[dict[str, Any]] = []
    for item in items:
        key = _item_notice_key(item)
        if key in expect or (key[0], "") in expect:
            continue
        unintended.append(
            {
                "bid_ntce_no": key[0],
                "bid_ntce_ord": key[1],
                "clause": item.get("clause", ""),
                "quote": item.get("quote", ""),
            }
        )
    return {
        "provided": True,
        "expected_keys": len(expect),
        "intended": len(items) - len(unintended),
        "unintended": unintended,
        "unintended_count": len(unintended),
    }


def _show(value: str) -> str:
    return value or "-"


def _print_diff(result: dict[str, Any], expect_report: dict[str, Any]) -> None:
    counts = result["counts"]
    print(f"행 before {counts['before_rows']}건, after {counts['after_rows']}건")
    print(
        f"바뀐 항목 {counts['changed_rows']}건"
        f"(값 변경 {counts['value_changed']}건,"
        f" before 만 {counts['only_before']}건, after 만 {counts['only_after']}건,"
        f" 공고 {counts['changed_notices']}건)"
    )
    for item in result["value_changed"]:
        changes = "  ".join(
            f"{column}: {_show(change['before'])} -> {_show(change['after'])}"
            for column, change in item["changes"].items()
        )
        print(
            f"  [값 변경] {item['bid_ntce_no']} {item['bid_ntce_ord']}"
            f" {item['clause']}  {changes}  | {_show(item['quote'])}"
        )
    for item in result["only_before"]:
        print(
            f"  [before 만] {item['bid_ntce_no']} {item['bid_ntce_ord']}"
            f" {item['clause']}  | {_show(item['quote'])}"
        )
    for item in result["only_after"]:
        print(
            f"  [after 만] {item['bid_ntce_no']} {item['bid_ntce_ord']}"
            f" {item['clause']}  | {_show(item['quote'])}"
        )
    if expect_report["provided"]:
        print(
            f"[expect] 목록 밖 변경 {expect_report['unintended_count']}건"
            f"(허용 {expect_report['intended']}건, 목록 {expect_report['expected_keys']}건)"
        )
        for item in expect_report["unintended"]:
            print(
                f"  목록 밖: {item['bid_ntce_no']} {item['bid_ntce_ord']}"
                f" {item['clause']}  | {_show(item['quote'])}"
            )
        return
    print(
        f"[expect] 목록이 없어 모든 차이 {expect_report['unintended_count']}건을 의도 밖으로 셉니다"
    )


def _resolve_keys(dump_path: str | Path, explicit: str | None) -> list[NoticeKey] | None:
    """diff 의 입력 키 목록을 읽습니다.

    --before-keys/--after-keys 가 없으면 dump 가 남긴 기본 경로
    (`<dump>.keys`)가 양쪽에 있을 때만 읽습니다.
    """
    path = Path(explicit) if explicit else default_keys_path(dump_path)
    if not path.is_file():
        return None
    return read_keys(path)


def _run_dump(args: argparse.Namespace, session: Session | None) -> int:
    keys_output = Path(args.keys_output) if args.keys_output else default_keys_path(args.output)
    with _session_scope(session) as db:
        keys = collect_notice_keys(db, as_of=args.as_of, limit=args.limit)
        with _industry_clauses(args.industry_clauses):
            rows = build_snapshot(db, keys)
    write_snapshot(args.output, rows)
    write_keys(keys_output, keys)
    print(f"공고 {len(keys)}건, 판정 {len(rows)}건을 썼습니다: {args.output}")
    print(f"입력 공고 키 {len(keys)}건: {keys_output}")
    return 0


def _run_diff(args: argparse.Namespace) -> int:
    before_keys: list[NoticeKey] | None = None
    after_keys: list[NoticeKey] | None = None
    try:
        before = read_snapshot(args.before)
        after = read_snapshot(args.after)
        before_keys = _resolve_keys(args.before, args.before_keys)
        after_keys = _resolve_keys(args.after, args.after_keys)
        if (before_keys is None) != (after_keys is None):
            print(
                "한쪽 dump 의 입력 키 목록만 있습니다. 두 dump 모두 키 목록이 필요합니다.",
                file=sys.stderr,
            )
            return 2
        expect = load_expect(args.expect) if args.expect else None
    except (OSError, ValueError) as exc:
        print(f"입력 파일을 읽지 못했습니다: {exc}", file=sys.stderr)
        return 2

    keys_report: dict[str, Any] | None = None
    if before_keys is not None and after_keys is not None:
        keys_report = compare_keys(before_keys, after_keys)
        if not keys_report["matched"]:
            print(
                "두 dump 의 입력 키 목록이 다릅니다:"
                f" before {keys_report['before_count']}건, after {keys_report['after_count']}건",
                file=sys.stderr,
            )
            for text_ in keys_report["only_before"]:
                print(f"  before 만: {text_}", file=sys.stderr)
            for text_ in keys_report["only_after"]:
                print(f"  after 만: {text_}", file=sys.stderr)
            return 2

    result = diff_snapshots(before, after)
    if expect is not None:
        expect_report = compare_expect(result, expect)
    else:
        all_items = [*result["value_changed"], *result["only_before"], *result["only_after"]]
        expect_report = {
            "provided": False,
            "expected_keys": 0,
            "intended": 0,
            "unintended": [
                {
                    "bid_ntce_no": item["bid_ntce_no"],
                    "bid_ntce_ord": item["bid_ntce_ord"],
                    "clause": item["clause"],
                    "quote": item["quote"],
                }
                for item in all_items
            ],
            "unintended_count": len(all_items),
        }
    if args.as_json:
        payload = {
            "before": Path(args.before).as_posix(),
            "after": Path(args.after).as_posix(),
            **result,
            "input_keys": keys_report,
            "expect": expect_report,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _print_diff(result, expect_report)
    return 0 if expect_report["unintended_count"] == 0 else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="독소조항 판정 스냅샷 덤프·비교 도구")
    subparsers = parser.add_subparsers(dest="command", required=True)

    dump_parser = subparsers.add_parser(
        "dump", help="저장된 첨부가 있는 공고의 현재 판정을 TSV 로 씁니다"
    )
    dump_parser.add_argument("--output", required=True, help="스냅샷 출력 경로")
    dump_parser.add_argument(
        "--as-of", type=date.fromisoformat, default=None, help="기준일 YYYY-MM-DD. 없으면 전체"
    )
    dump_parser.add_argument("--limit", type=int, default=None, help="앞에서부터 자를 공고 수")
    dump_parser.add_argument(
        "--industry-clauses",
        choices=("on", "off"),
        default=None,
        help="업종 조항 플래그를 호출 동안 고정합니다",
    )
    dump_parser.add_argument(
        "--keys-output",
        default=None,
        help="입력 공고 키 목록 출력 경로. 없으면 <output>.keys",
    )

    diff_parser = subparsers.add_parser("diff", help="두 TSV 를 공고·조항·인용 키로 비교합니다")
    diff_parser.add_argument("before", help="변경 전 스냅샷 TSV")
    diff_parser.add_argument("after", help="변경 후 스냅샷 TSV")
    diff_parser.add_argument(
        "--expect",
        default=None,
        help="이번 변경으로 바뀌어도 되는 공고 키 목록 파일(키 TSV)",
    )
    diff_parser.add_argument(
        "--before-keys", default=None, help="변경 전 dump 의 입력 키 목록 파일"
    )
    diff_parser.add_argument("--after-keys", default=None, help="변경 후 dump 의 입력 키 목록 파일")
    diff_parser.add_argument("--json", action="store_true", dest="as_json", help="JSON 출력")
    return parser


def main(argv: list[str] | None = None, *, session: Session | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "dump":
        return _run_dump(args, session)
    return _run_diff(args)


if __name__ == "__main__":
    sys.exit(main())
